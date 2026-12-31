"""Hybrid LinkedIn connector: OAuth /v2/userinfo, Official Data Export CSV/ZIP, and Browser jobs JSON."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from job_finder.models import JobPosting, ResumeProfile, SearchPreferences
from job_finder.resume_parser import extract_skills_from_text, normalize_skill_name

DEFAULT_LINKEDIN_PROFILE_PATH = Path("data") / "linkedin_profile.json"
DEFAULT_LINKEDIN_JOBS_PATH = Path("data") / "linkedin_jobs.json"
MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024  # 20 MiB guard against zip bombs


def parse_applicants(text_or_int: Any) -> tuple[int | None, str | None]:
    """Parse LinkedIn applicant counts such as 'Over 200 applicants' or 'Be among the first 25 applicants'."""
    if text_or_int is None:
        return None, None
    if isinstance(text_or_int, bool):
        return None, None
    if isinstance(text_or_int, int):
        if text_or_int < 0:
            return None, None
        label = "1 applicant" if text_or_int == 1 else f"{text_or_int} applicants"
        return text_or_int, label

    raw = str(text_or_int).strip()
    if not raw:
        return None, None

    match = re.search(r"(\d[\d,]*)", raw)
    if not match:
        return None, raw

    count = int(match.group(1).replace(",", ""))
    return count, raw


def parse_relative_age(
    text_or_iso: Any,
    now: datetime | None = None,
) -> tuple[int | None, str, str | None]:
    """Parse LinkedIn relative dates or ISO timestamps into (job_age_days, job_age_label, posted_at_iso)."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    if text_or_iso is None:
        return None, "Unknown", None

    raw = str(text_or_iso).strip()
    if not raw:
        return None, "Unknown", None

    low = raw.lower()
    # Strip leading "Reposted " prefix for parsing while keeping clean display label
    cleaned = re.sub(r"^reposted\s+", "", low).strip()

    if cleaned in {"just now", "moments ago", "now"}:
        return 0, "Just now", ref_now.isoformat()

    if cleaned in {"today", "less than a day ago"}:
        return 0, "Today", ref_now.isoformat()

    if cleaned == "yesterday":
        dt = ref_now - timedelta(days=1)
        return 1, "1 day ago", dt.isoformat()

    rel_match = re.search(
        r"(\d+)\s*(minute|min|hour|hr|day|week|wk|month|mo)s?\s*ago",
        cleaned,
    )
    if rel_match:
        qty = int(rel_match.group(1))
        unit = rel_match.group(2)
        if unit in {"minute", "min"}:
            dt = ref_now - timedelta(minutes=qty)
            label = "Just now" if qty < 5 else f"{qty} minutes ago"
            return 0, label, dt.isoformat()
        if unit in {"hour", "hr"}:
            dt = ref_now - timedelta(hours=qty)
            label = "1 hour ago" if qty == 1 else f"{qty} hours ago"
            return 0, label, dt.isoformat()
        if unit == "day":
            dt = ref_now - timedelta(days=qty)
            label = "1 day ago" if qty == 1 else f"{qty} days ago"
            return qty, label, dt.isoformat()
        if unit in {"week", "wk"}:
            days = qty * 7
            dt = ref_now - timedelta(days=days)
            if days >= 60:
                months = max(1, days // 30)
                label = "1 month ago" if months == 1 else f"{months} months ago"
            else:
                label = "1 week ago" if qty == 1 else f"{qty} weeks ago"
            return days, label, dt.isoformat()
        if unit in {"month", "mo"}:
            days = qty * 30
            dt = ref_now - timedelta(days=days)
            label = "1 month ago" if qty == 1 else f"{qty} months ago"
            return days, label, dt.isoformat()

    # Try ISO date / datetime
    iso_candidate = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        delta_sec = max(0.0, (ref_now - dt).total_seconds())
        days = int(delta_sec // 86400)
        if days == 0:
            hours = int(delta_sec // 3600)
            label = "Today" if hours == 0 else (f"{hours} hour ago" if hours == 1 else f"{hours} hours ago")
        elif days == 1:
            label = "1 day ago"
        elif days < 14:
            label = f"{days} days ago"
        elif days < 60:
            weeks = days // 7
            label = "1 week ago" if weeks == 1 else f"{weeks} weeks ago"
        else:
            months = max(1, days // 30)
            label = "1 month ago" if months == 1 else f"{months} months ago"
        return days, label, dt.isoformat()
    except ValueError:
        return None, raw, None


def _infer_work_mode(raw: dict[str, Any]) -> str:
    mode_text = str(raw.get("work_mode") or raw.get("workMode") or "").strip().lower()
    if not mode_text:
        mode_text = f"{raw.get('title', '')} {raw.get('location', '')}".lower()
    if "remote" in mode_text:
        return "Remote"
    if "hybrid" in mode_text:
        return "Hybrid"
    if "on-site" in mode_text or "onsite" in mode_text:
        return "On-site"
    return "Unknown"


def _infer_seniority(title: str, explicit: str = "") -> str:
    if explicit.strip():
        return explicit.strip()
    low = title.lower()
    if "principal" in low or "distinguished" in low:
        return "Principal"
    if "staff" in low:
        return "Staff"
    if "lead" in low or "manager" in low or "head of" in low:
        return "Lead"
    if "senior" in low or re.search(r"\bsr\.?\b", low):
        return "Senior"
    if "junior" in low or re.search(r"\bjr\.?\b", low) or "intern" in low:
        return "Junior"
    return "Mid"


def _infer_field(title: str, tech_stack: list[str], explicit: str = "") -> str:
    if explicit.strip():
        return explicit.strip()
    blob = f"{title} {' '.join(tech_stack)}".lower()
    if any(k in blob for k in ("ai ", "llm", "genai", "rag", "ml ", "machine learning")):
        return "AI / ML"
    if any(k in blob for k in ("data ", "streaming", "etl", "snowflake", "airflow", "spark")):
        return "Data"
    if any(k in blob for k in ("full-stack", "fullstack", "frontend", "front-end")):
        return "Full-Stack"
    if any(k in blob for k in ("devops", "sre", "site reliability", "platform")):
        return "Platform"
    if "backend" in blob or "back-end" in blob:
        return "Backend"
    return "Engineering"


def normalize_linkedin_job(
    raw: dict[str, Any],
    now: datetime | None = None,
) -> JobPosting:
    """Normalize a raw LinkedIn job JSON item into a JobPosting."""
    job_id = str(raw.get("id") or raw.get("job_id") or "").strip()
    title = str(raw.get("title") or "").strip()
    company = str(raw.get("company") or raw.get("company_name") or "").strip()
    company_url = str(raw.get("company_url") or raw.get("companyUrl") or "").strip()
    location = str(raw.get("location") or "").strip()
    work_mode = _infer_work_mode(raw)

    description = str(raw.get("description") or "").strip()
    snippet = str(raw.get("snippet") or "").strip()
    if not snippet and description:
        snippet = description[:220].strip() + ("..." if len(description) > 220 else "")

    raw_skills = raw.get("tech_stack") or raw.get("skills") or []
    tech_stack: list[str] = []
    seen: set[str] = set()
    if isinstance(raw_skills, list):
        for s in raw_skills:
            norm = normalize_skill_name(str(s))
            if norm and norm.lower() not in seen:
                tech_stack.append(norm)
                seen.add(norm.lower())
    for extracted in extract_skills_from_text(f"{title} {description}"):
        if extracted.lower() not in seen:
            tech_stack.append(extracted)
            seen.add(extracted.lower())

    applicants_raw = raw.get("applicants_text")
    if applicants_raw is None:
        applicants_raw = raw.get("applicants_count") if "applicants_count" in raw else raw.get("applicants")
    applicants_count, applicants_text = parse_applicants(applicants_raw)

    posted_raw = raw.get("posted_text") or raw.get("posted_at") or raw.get("postedAt")
    age_days, age_label, posted_iso = parse_relative_age(posted_raw, now=now)

    apply_url = str(raw.get("apply_url") or raw.get("applyUrl") or "").strip()
    job_url = str(raw.get("job_url") or raw.get("jobUrl") or raw.get("url") or "").strip()
    if not job_url and job_id and job_id.isdigit():
        job_url = f"https://www.linkedin.com/jobs/view/{job_id}"

    seniority = _infer_seniority(title, str(raw.get("seniority") or ""))
    field_name = _infer_field(title, tech_stack, str(raw.get("field") or ""))

    low_blob = f"{title} {description}".lower()
    is_ai = bool(raw.get("is_ai", False)) or any(
        k in low_blob for k in ("llm", "genai", "rag", "ai platform", "ai systems", "machine learning")
    )
    is_managerial = bool(raw.get("is_managerial", False)) or any(
        k in title.lower() for k in ("team lead", "engineering manager", "manager", "head of", "director")
    )

    if not job_id:
        digest = hashlib.sha256(f"{company}|{title}|{job_url}".encode("utf-8")).hexdigest()[:10]
        job_id = f"li-{digest}"

    return JobPosting(
        id=job_id,
        title=title,
        company=company,
        company_url=company_url,
        location=location,
        work_mode=work_mode,
        seniority=seniority,
        field=field_name,
        tech_stack=tech_stack,
        description=description,
        snippet=snippet,
        apply_url=apply_url,
        job_url=job_url,
        posted_at=posted_iso,
        first_seen_at=posted_iso,
        job_age_days=age_days,
        job_age_label=age_label,
        applicants_count=applicants_count,
        applicants_text=applicants_text,
        source="linkedin",
        sources=["linkedin"],
        source_ids={"linkedin": job_id},
        is_ai=is_ai,
        is_managerial=is_managerial,
    )


def fetch_oauth_profile(token: str | None = None, timeout: int = 15) -> dict[str, Any]:
    """Fetch official LinkedIn OpenID Connect userinfo (`GET /v2/userinfo`)."""
    access_token = (token or os.environ.get("LINKEDIN_ACCESS_TOKEN", "")).strip()
    if not access_token:
        raise RuntimeError(
            "LINKEDIN_ACCESS_TOKEN is not set. Provide an official LinkedIn OAuth 2.0 token "
            "or use `import-export` / Antigravity Browser mode."
        )

    req = urllib.request.Request(
        "https://api.linkedin.com/v2/userinfo",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "ai-job-finder/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LinkedIn /v2/userinfo HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Network error reaching LinkedIn OAuth API: {exc.reason}") from exc


def _read_csv_rows(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def _extract_export_csvs(export_path: Path) -> dict[str, list[dict[str, str]]]:
    targets = {"profile.csv", "skills.csv", "positions.csv", "education.csv"}
    collected: dict[str, list[dict[str, str]]] = {}

    if export_path.is_file() and export_path.suffix.lower() == ".zip":
        with zipfile.ZipFile(export_path, "r") as zf:
            for member in zf.namelist():
                base = Path(member).name.lower()
                if base in targets:
                    info = zf.getinfo(member)
                    if info.file_size > MAX_ZIP_ENTRY_BYTES:
                        raise ValueError(
                            f"Refusing to read oversized LinkedIn export entry '{member}' "
                            f"({info.file_size} bytes > {MAX_ZIP_ENTRY_BYTES} bytes)."
                        )
                    raw = zf.read(info).decode("utf-8", errors="replace")
                    collected[base] = _read_csv_rows(raw)
        return collected

    if export_path.is_dir():
        for file_path in export_path.rglob("*.csv"):
            base = file_path.name.lower()
            if base in targets:
                raw = file_path.read_text(encoding="utf-8", errors="replace")
                collected[base] = _read_csv_rows(raw)
        return collected

    raise ValueError(
        f"Expected a LinkedIn Data Export directory, .zip archive, or .json file; got: {export_path}"
    )


def import_linkedin_export(
    export_path: str | Path,
    output_path: str | Path = DEFAULT_LINKEDIN_PROFILE_PATH,
) -> dict[str, Any]:
    """Import an Official LinkedIn Data Export (.zip or folder of CSVs) or profile JSON."""
    src = Path(export_path)
    if not src.exists():
        raise FileNotFoundError(f"LinkedIn export path not found: {src}")

    if src.is_file() and src.suffix.lower() == ".json":
        profile = json.loads(src.read_text(encoding="utf-8"))
        if not isinstance(profile, dict):
            raise ValueError("LinkedIn profile JSON must be an object.")
    else:
        csvs = _extract_export_csvs(src)
        if not csvs:
            raise ValueError(
                f"No LinkedIn export CSVs (Profile.csv, Skills.csv, Positions.csv, Education.csv) found in {src}"
            )

        first_name = ""
        last_name = ""
        headline = ""
        summary = ""
        location = ""
        if csvs.get("profile.csv"):
            p = csvs["profile.csv"][0]
            first_name = p.get("First Name", "")
            last_name = p.get("Last Name", "")
            headline = p.get("Headline", "")
            summary = p.get("Summary", "")
            location = p.get("Geo Location", "") or p.get("Location", "")

        skills: list[str] = []
        seen_skills: set[str] = set()
        for row in csvs.get("skills.csv", []):
            name = row.get("Name") or row.get("Skill") or ""
            norm = normalize_skill_name(name)
            if norm and norm.lower() not in seen_skills:
                skills.append(norm)
                seen_skills.add(norm.lower())

        positions: list[dict[str, str]] = []
        titles: list[str] = []
        for row in csvs.get("positions.csv", []):
            title = row.get("Title", "")
            company = row.get("Company Name", "")
            if title:
                titles.append(title)
            positions.append(
                {
                    "title": title,
                    "company": company,
                    "location": row.get("Location", ""),
                    "started_on": row.get("Started On", ""),
                    "finished_on": row.get("Finished On", ""),
                    "description": row.get("Description", ""),
                }
            )

        education = [
            {
                "school": row.get("School Name", ""),
                "degree": row.get("Degree Name", ""),
                "start_date": row.get("Start Date", ""),
                "end_date": row.get("End Date", ""),
            }
            for row in csvs.get("education.csv", [])
        ]

        profile = {
            "source": "linkedin_data_export",
            "imported_at": datetime.now(timezone.utc).isoformat(),
            "name": f"{first_name} {last_name}".strip(),
            "headline": headline,
            "summary": summary,
            "location": location,
            "skills": skills,
            "titles": titles,
            "positions": positions,
            "education": education,
        }

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return profile


def load_linkedin_jobs_file(
    json_path: str | Path,
    now: datetime | None = None,
) -> list[JobPosting]:
    """Load LinkedIn jobs from a JSON file (supports raw [...] or {'jobs': [...]})."""
    src = Path(json_path)
    if not src.exists():
        raise FileNotFoundError(f"LinkedIn jobs file not found: {src}")

    payload = json.loads(src.read_text(encoding="utf-8"))
    if isinstance(payload, dict):
        raw_jobs = payload.get("jobs", [])
    elif isinstance(payload, list):
        raw_jobs = payload
    else:
        raise ValueError(f"Unexpected LinkedIn jobs JSON structure in '{src}'.")

    return [
        normalize_linkedin_job(item, now=now)
        for item in raw_jobs
        if isinstance(item, dict)
    ]


def import_linkedin_jobs(
    json_path: str | Path,
    output_path: str | Path = DEFAULT_LINKEDIN_JOBS_PATH,
    now: datetime | None = None,
) -> list[JobPosting]:
    """Read, normalize, and persist LinkedIn jobs JSON to data/linkedin_jobs.json."""
    jobs = load_linkedin_jobs_file(json_path, now=now)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "count": len(jobs),
        "jobs": [job.to_dict() for job in jobs],
    }
    out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return jobs


def build_linkedin_search_urls(
    resume: ResumeProfile | None,
    preferences: SearchPreferences | None = None,
) -> list[dict[str, str]]:
    """Build clean LinkedIn job search URLs for the user's Antigravity Browser workflow."""
    roles: list[str] = []
    if preferences and preferences.target_roles:
        roles.extend(preferences.target_roles[:4])
    if not roles and resume and resume.titles:
        roles.extend(resume.titles[:3])
    if not roles:
        roles = ["Senior Backend Engineer", "AI Platform Engineer", "Data Platform Engineer"]

    locations: list[str] = []
    if preferences and preferences.locations:
        locations.extend(preferences.locations[:2])
    elif resume and resume.locations:
        locations.extend(resume.locations[:2])
    else:
        locations = ["Tel Aviv, Israel"]

    urls: list[dict[str, str]] = []
    for role in roles[:4]:
        loc = locations[0]
        params: dict[str, str] = {
            "keywords": role,
            "location": loc,
            "sortBy": "DD",  # Most recent
        }
        if preferences and preferences.max_job_age_days is not None:
            seconds = max(86400, preferences.max_job_age_days * 86400)
            params["f_TPR"] = f"r{seconds}"
        query = urllib.parse.urlencode(params)
        urls.append(
            {
                "role": role,
                "location": loc,
                "url": f"https://www.linkedin.com/jobs/search/?{query}",
            }
        )
    return urls


def get_linkedin_status(
    profile_path: str | Path = DEFAULT_LINKEDIN_PROFILE_PATH,
    jobs_path: str | Path = DEFAULT_LINKEDIN_JOBS_PATH,
) -> dict[str, Any]:
    """Report current LinkedIn OAuth, saved profile, and saved jobs status."""
    p_path = Path(profile_path)
    j_path = Path(jobs_path)
    oauth_configured = bool(os.environ.get("LINKEDIN_ACCESS_TOKEN", "").strip())

    profile_exists = p_path.exists()
    profile_summary: dict[str, Any] = {}
    if profile_exists:
        try:
            pdata = json.loads(p_path.read_text(encoding="utf-8"))
            profile_summary = {
                "name": pdata.get("name", ""),
                "headline": pdata.get("headline", ""),
                "skills_count": len(pdata.get("skills", [])),
            }
        except (OSError, json.JSONDecodeError):
            profile_summary = {"error": "unreadable"}

    jobs_exists = j_path.exists()
    jobs_count = 0
    if jobs_exists:
        try:
            jdata = json.loads(j_path.read_text(encoding="utf-8"))
            if isinstance(jdata, dict):
                jobs_count = len(jdata.get("jobs", []))
            elif isinstance(jdata, list):
                jobs_count = len(jdata)
        except (OSError, json.JSONDecodeError):
            jobs_count = 0

    return {
        "oauth_token_set": oauth_configured,
        "profile_exists": profile_exists,
        "profile_path": str(p_path),
        "profile_summary": profile_summary,
        "jobs_exists": jobs_exists,
        "jobs_path": str(j_path),
        "jobs_count": jobs_count,
    }
