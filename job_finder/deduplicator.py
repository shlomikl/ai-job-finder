"""Cross-platform and intra-platform job deduplicator with smart field merging."""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime, timezone
from difflib import SequenceMatcher

from job_finder.goozali_client import format_age_label
from job_finder.models import DedupStats, JobPosting

_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAM_EXACT = {
    "ref",
    "source",
    "trk",
    "currentjobid",
    "trackingid",
    "refid",
    "eBP".lower(),
    "midtoken",
    "midsig",
    "lipi",
    "licu",
}

_COMPANY_SUFFIXES = {
    "inc",
    "ltd",
    "corp",
    "corporation",
    "llc",
    "gmbh",
    "technologies",
    "technology",
    "labs",
    "israel",
    "limited",
    "co",
}

_TITLE_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsr\.?\b", re.IGNORECASE), "senior"),
    (re.compile(r"\bjr\.?\b", re.IGNORECASE), "junior"),
    (re.compile(r"\beng\.?\b", re.IGNORECASE), "engineer"),
    (re.compile(r"\bmgr\.?\b", re.IGNORECASE), "manager"),
    (re.compile(r"\bdev\.?\b", re.IGNORECASE), "developer"),
    (re.compile(r"\bswe\b", re.IGNORECASE), "software engineer"),
    (re.compile(r"\bml\b", re.IGNORECASE), "machine learning"),
]

_PAREN_LOCATION_OR_MODE = re.compile(
    r"\(([^)]*(?:tel aviv|herzliya|haifa|jerusalem|israel|hybrid|remote|on-site|onsite|full[- ]?time|part[- ]?time|contract)[^)]*)\)",
    re.IGNORECASE,
)


def canonicalize_url(url: str | None) -> str:
    """Canonicalize an external apply URL by removing tracking params, www., scheme, and trailing slash."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""

    host = (parsed.netloc or "").lower().strip()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""

    # Ignore internal LinkedIn job viewer URLs as cross-platform apply keys
    if host == "linkedin.com" and parsed.path.startswith("/jobs/view"):
        return ""
    if host == "goozali.com" and parsed.path.startswith("/jobs/"):
        return ""

    path = re.sub(r"/+", "/", parsed.path or "").rstrip("/").lower()

    kept_params: list[tuple[str, str]] = []
    for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False):
        k_low = key.lower()
        if k_low in _TRACKING_PARAM_EXACT or any(k_low.startswith(p) for p in _TRACKING_PARAM_PREFIXES):
            continue
        kept_params.append((k_low, val))
    kept_params.sort()
    query = urllib.parse.urlencode(kept_params)

    return f"{host}{path}" + (f"?{query}" if query else "")


def normalize_company(name: str | None) -> str:
    """Normalize company name by stripping punctuation and common legal/regional suffixes."""
    raw = (name or "").strip().lower()
    if not raw:
        return ""
    # Replace punctuation with spaces
    cleaned = re.sub(r"[^a-z0-9]+", " ", raw)
    tokens = [tok for tok in cleaned.split() if tok and tok not in _COMPANY_SUFFIXES]
    return " ".join(tokens)


def normalize_title(title: str | None) -> str:
    """Normalize job title by stripping parenthetical location/mode tags and expanding abbreviations."""
    raw = (title or "").strip().lower()
    if not raw:
        return ""
    cleaned = _PAREN_LOCATION_OR_MODE.sub(" ", raw)
    for pattern, replacement in _TITLE_REPLACEMENTS:
        cleaned = pattern.sub(replacement, cleaned)
    cleaned = re.sub(r"[^a-z0-9+#]+", " ", cleaned)
    tokens = [tok for tok in cleaned.split() if tok not in {"and", "the", "of", "in", "at", "for"}]
    return " ".join(tokens)


def _title_similarity(t1: str, t2: str) -> float:
    if not t1 or not t2:
        return 0.0
    if t1 == t2:
        return 1.0
    seq_ratio = SequenceMatcher(None, t1, t2).ratio()
    s1 = set(t1.split())
    s2 = set(t2.split())
    jaccard = len(s1 & s2) / len(s1 | s2) if (s1 and s2) else 0.0
    return max(seq_ratio, jaccard)


def _parse_utc_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _pick_earliest_iso(candidates: list[str | None]) -> str | None:
    valid = [c for c in candidates if c]
    if not valid:
        return None
    parsed: list[tuple[datetime, str]] = []
    for item in valid:
        dt = _parse_utc_datetime(item)
        if dt is not None:
            parsed.append((dt, item))
    if parsed:
        parsed.sort(key=lambda pair: pair[0])
        return parsed[0][1]
    return min(valid)


def _age_label_specificity(label: str | None) -> int:
    """Rank specificity of an age label so granular labels beat generic ones on ties."""
    raw = (label or "").strip().lower()
    if not raw or raw == "unknown":
        return 0
    if raw == "today":
        return 1
    if "hour" in raw or "minute" in raw or "just now" in raw:
        return 3
    return 2


def _merge_two_jobs(base: JobPosting, incoming: JobPosting) -> JobPosting:
    """Merge duplicate job postings while keeping the richest signals from each platform."""
    # Prefer Goozali as structural base for tech_stack/work_mode/seniority/field, LinkedIn for applicants
    goozali_job = base if "goozali" in base.sources else (incoming if "goozali" in incoming.sources else None)
    linkedin_job = base if "linkedin" in base.sources else (incoming if "linkedin" in incoming.sources else None)

    combined_sources = sorted(set(base.sources) | set(incoming.sources))
    if "linkedin" in combined_sources and "goozali" in combined_sources:
        merged_source = "both"
    elif "linkedin" in combined_sources:
        merged_source = "linkedin"
    elif "goozali" in combined_sources:
        merged_source = "goozali"
    elif "career_page" in combined_sources:
        merged_source = "career_page"
    else:
        merged_source = combined_sources[0] if combined_sources else base.source

    merged_source_ids = dict(base.source_ids)
    merged_source_ids.update(incoming.source_ids)

    # Merge tech_stack preserving order & uniqueness
    merged_stack: list[str] = []
    seen_skills: set[str] = set()
    primary_stack = (goozali_job.tech_stack if goozali_job else base.tech_stack)
    secondary_stack = incoming.tech_stack if primary_stack is base.tech_stack else base.tech_stack
    for skill in list(primary_stack) + list(secondary_stack):
        if skill.lower() not in seen_skills:
            merged_stack.append(skill)
            seen_skills.add(skill.lower())

    # Prefer LinkedIn applicant metrics when available
    if linkedin_job and (linkedin_job.applicants_count is not None or linkedin_job.applicants_text):
        applicants_count = linkedin_job.applicants_count
        applicants_text = linkedin_job.applicants_text
    elif base.applicants_count is not None or base.applicants_text:
        applicants_count = base.applicants_count
        applicants_text = base.applicants_text
    else:
        applicants_count = incoming.applicants_count
        applicants_text = incoming.applicants_text

    # Keep longest description and snippet
    description = base.description if len(base.description) >= len(incoming.description) else incoming.description
    snippet = base.snippet if len(base.snippet) >= len(incoming.snippet) else incoming.snippet

    # Keep earliest valid posted_at / first_seen_at using parsed UTC datetimes
    posted_at = _pick_earliest_iso([base.posted_at, incoming.posted_at])
    first_seen_at = _pick_earliest_iso([base.first_seen_at, incoming.first_seen_at])

    age_candidates = [
        (j.job_age_days, j.job_age_label)
        for j in (base, incoming)
        if j.job_age_days is not None
    ]
    if age_candidates:
        # Prefer earliest posting (largest age_days); on ties, prefer more specific label (e.g. "5 hours ago" > "Today")
        age_days, age_label = max(
            age_candidates,
            key=lambda pair: (pair[0], _age_label_specificity(pair[1])),
        )
        if not age_label or age_label == "Unknown":
            age_label = format_age_label(age_days)
    else:
        age_days = None
        age_label = (
            base.job_age_label
            if _age_label_specificity(base.job_age_label) >= _age_label_specificity(incoming.job_age_label)
            else incoming.job_age_label
        )

    # Prefer Goozali structured metadata when present
    struct = goozali_job or base
    other = incoming if struct is base else base

    work_mode = struct.work_mode if struct.work_mode != "Unknown" else other.work_mode
    seniority = struct.seniority or other.seniority
    field_name = struct.field or other.field
    secondary_fields = sorted(set(base.secondary_fields) | set(incoming.secondary_fields))
    role = struct.role or other.role
    role_slug = struct.role_slug or other.role_slug
    apply_url = struct.apply_url or other.apply_url
    if not apply_url:
        cp_job = base if "career_page" in base.sources else (incoming if "career_page" in incoming.sources else None)
        if cp_job and cp_job.apply_url:
            apply_url = cp_job.apply_url
    job_url = (linkedin_job.job_url if linkedin_job and linkedin_job.job_url else "") or struct.job_url or other.job_url
    company_url = struct.company_url or other.company_url
    location = struct.location or other.location
    exp_min = struct.experience_min if struct.experience_min is not None else other.experience_min
    exp_max = struct.experience_max if struct.experience_max is not None else other.experience_max

    # Prefer cleaner title without parenthetical location/mode noise
    title = struct.title if len(_PAREN_LOCATION_OR_MODE.findall(struct.title)) <= len(_PAREN_LOCATION_OR_MODE.findall(other.title)) else other.title

    return JobPosting(
        id=struct.id,
        title=title,
        company=struct.company or other.company,
        company_url=company_url,
        location=location,
        work_mode=work_mode,
        seniority=seniority,
        experience_min=exp_min,
        experience_max=exp_max,
        field=field_name,
        secondary_fields=secondary_fields,
        role=role,
        role_slug=role_slug,
        tech_stack=merged_stack,
        description=description,
        snippet=snippet,
        apply_url=apply_url,
        job_url=job_url,
        posted_at=posted_at,
        first_seen_at=first_seen_at,
        job_age_days=age_days,
        job_age_label=age_label,
        applicants_count=applicants_count,
        applicants_text=applicants_text,
        source=merged_source,
        sources=combined_sources,
        source_ids=merged_source_ids,
        is_ai=base.is_ai or incoming.is_ai,
        is_managerial=base.is_managerial or incoming.is_managerial,
        is_startup=base.is_startup or incoming.is_startup,
        funding_stage=struct.funding_stage or other.funding_stage,
        company_size=struct.company_size or other.company_size,
    )


def deduplicate_jobs(
    jobs: list[JobPosting],
    fuzzy_threshold: float = 0.84,
) -> tuple[list[JobPosting], DedupStats]:
    """Deduplicate jobs across and within platforms and return (unique_jobs, DedupStats)."""
    raw_total = len(jobs)
    linkedin_count = sum(1 for j in jobs if "linkedin" in j.sources)
    goozali_count = sum(1 for j in jobs if "goozali" in j.sources)
    career_page_count = sum(1 for j in jobs if "career_page" in j.sources)

    unique: list[JobPosting] = []
    # Precomputed keys aligned by index into `unique`
    keys: list[tuple[str, str, str]] = []  # (canon_apply_url, norm_company, norm_title)

    for job in jobs:
        c_url = canonicalize_url(job.apply_url)
        n_comp = normalize_company(job.company)
        n_title = normalize_title(job.title)

        match_idx: int | None = None
        for idx, (u_url, u_comp, u_title) in enumerate(keys):
            if c_url and u_url and c_url == u_url:
                match_idx = idx
                break
            if n_comp and u_comp and n_comp == u_comp:
                if n_title and u_title and n_title == u_title:
                    match_idx = idx
                    break
                if _title_similarity(n_title, u_title) >= fuzzy_threshold:
                    match_idx = idx
                    break

        if match_idx is None:
            unique.append(job)
            keys.append((c_url, n_comp, n_title))
        else:
            merged = _merge_two_jobs(unique[match_idx], job)
            unique[match_idx] = merged
            keys[match_idx] = (
                canonicalize_url(merged.apply_url) or keys[match_idx][0],
                normalize_company(merged.company) or keys[match_idx][1],
                normalize_title(merged.title) or keys[match_idx][2],
            )

    matched_both = sum(1 for j in unique if j.source == "both")
    linkedin_only = sum(1 for j in unique if j.source == "linkedin")
    goozali_only = sum(1 for j in unique if j.source == "goozali")
    career_page_only = sum(1 for j in unique if j.source == "career_page")

    stats = DedupStats(
        raw_total=raw_total,
        linkedin_count=linkedin_count,
        goozali_count=goozali_count,
        career_page_count=career_page_count,
        unique_total=len(unique),
        duplicates_removed=raw_total - len(unique),
        matched_both=matched_both,
        linkedin_only=linkedin_only,
        goozali_only=goozali_only,
        career_page_only=career_page_only,
    )
    return unique, stats
