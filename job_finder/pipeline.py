"""End-to-end AI Job Finder pipeline orchestrator."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from job_finder.career_scraper import (
    DEFAULT_CAREER_JOBS_PATH,
    load_career_page_jobs_file,
)
from job_finder.deduplicator import deduplicate_jobs
from job_finder.goozali_client import (
    GoozaliAPIError,
    GoozaliClient,
    load_goozali_jobs_file,
)
from job_finder.interview_prep import generate_top_prep_plans
from job_finder.linkedin_client import (
    DEFAULT_LINKEDIN_JOBS_PATH,
    DEFAULT_LINKEDIN_PROFILE_PATH,
    load_linkedin_jobs_file,
)
from job_finder.market_analyzer import analyze_market
from job_finder.matcher import match_jobs
from job_finder.models import JobPosting, PipelineReport, ResumeProfile
from job_finder.preferences import load_preferences
from job_finder.report_generator import generate_reports
from job_finder.resume_parser import (
    discover_latest_resume,
    normalize_skill_name,
    parse_resume_file,
)

SAMPLES_DIR = Path("samples")
DEFAULT_GOOZALI_JOBS_PATH = Path("data") / "goozali_jobs.json"
DEFAULT_LAST_RUN_PATH = Path("data") / "last_run.json"


def _enrich_resume_with_linkedin(
    resume: ResumeProfile,
    profile_path: Path,
) -> None:
    """Merge LinkedIn headline, skills, and titles into ResumeProfile without overwriting source_file."""
    if not profile_path.exists():
        return
    try:
        payload = json.loads(profile_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(payload, dict):
        return

    headline = str(payload.get("headline") or "").strip()
    if headline:
        resume.linkedin_headline = headline

    existing_skills = {s.lower() for s in resume.skills}
    for raw_skill in payload.get("skills") or []:
        norm = normalize_skill_name(str(raw_skill))
        if norm and norm.lower() not in existing_skills:
            resume.skills.append(norm)
            existing_skills.add(norm.lower())

    existing_titles = {t.lower() for t in resume.titles}
    for raw_title in payload.get("titles") or []:
        title = str(raw_title).strip()
        if title and title.lower() not in existing_titles:
            resume.titles.append(title)
            existing_titles.add(title.lower())


def run_pipeline(
    *,
    resume_path: str | Path | None = None,
    resume_override: ResumeProfile | None = None,
    preferences_path: str | Path | None = None,
    preferences_override: SearchPreferences | None = None,
    fetch_goozali: bool = False,
    goozali_file: str | Path | None = None,
    linkedin_file: str | Path | None = None,
    career_jobs_file: str | Path | None = None,
    linkedin_profile_file: str | Path | None = None,
    output_dir: str | Path = "reports",
    use_samples: bool = False,
    top_n_prep: int = 5,
) -> PipelineReport:
    """Execute full discovery -> deduplication -> matching -> insights -> bilingual prep -> HTML report."""
    warnings: list[str] = []

    # 1. Resolve resume (manual override never scans resumes/ folder)
    if resume_override is not None:
        resume = resume_override
    else:
        resolved_resume: Path | None
        if resume_path is not None:
            resolved_resume = Path(resume_path)
        elif use_samples:
            resolved_resume = SAMPLES_DIR / "sample_resume.md"
        else:
            resolved_resume = discover_latest_resume("resumes")

        if resolved_resume is None or not resolved_resume.exists():
            raise FileNotFoundError(
                "No resume found in `resumes/`. Drop a .docx, .md, .txt, or .pdf resume into `resumes/` "
                "or run `python -m job_finder demo` to test with sample data."
            )

        resume = parse_resume_file(resolved_resume)

        # Optional LinkedIn profile enrichment (skipped in pure sample mode unless explicitly provided)
        li_profile_path = (
            Path(linkedin_profile_file)
            if linkedin_profile_file is not None
            else (None if use_samples else DEFAULT_LINKEDIN_PROFILE_PATH)
        )
        if li_profile_path is not None and li_profile_path.exists():
            _enrich_resume_with_linkedin(resume, li_profile_path)

    # 2. Load preferences (explicit override or Resume-Only fallback when absent/empty)
    preferences = preferences_override if preferences_override is not None else load_preferences(preferences_path)
    mode = "resume_only" if preferences.is_resume_only() else "fine_tuned"

    # 3. Collect Goozali & LinkedIn jobs
    raw_jobs: list[JobPosting] = []
    ref_now = datetime(2026, 12, 23, 9, 30, 0, tzinfo=timezone.utc) if use_samples else datetime.now(timezone.utc)

    # Goozali source
    if use_samples and goozali_file is None and not fetch_goozali:
        sample_gz = SAMPLES_DIR / "sample_goozali_jobs.json"
        if sample_gz.exists():
            raw_jobs.extend(load_goozali_jobs_file(sample_gz, now=ref_now))
    else:
        fetched_goozali_ok = False
        if fetch_goozali:
            try:
                client = GoozaliClient()
                gz_jobs, gz_meta = client.fetch_jobs(preferences=preferences, resume=resume)
                raw_jobs.extend(gz_jobs)
                fetched_goozali_ok = True
                if gz_meta.get("fallback_402"):
                    warnings.append("Goozali Basic plan detected (HTTP 402 on /jobs): fell back to /api/v1/jobs/today.")
                if gz_meta.get("rate_limit_warning"):
                    warnings.append(str(gz_meta["rate_limit_warning"]))
                if not use_samples:
                    DEFAULT_GOOZALI_JOBS_PATH.parent.mkdir(parents=True, exist_ok=True)
                    DEFAULT_GOOZALI_JOBS_PATH.write_text(
                        json.dumps(
                            {
                                "attribution": "Jobs data: Goozali",
                                "fetched_at": datetime.now(timezone.utc).isoformat(),
                                "meta": gz_meta,
                                "jobs": [j.to_dict() for j in gz_jobs],
                            },
                            indent=2,
                            ensure_ascii=False,
                        )
                        + "\n",
                        encoding="utf-8",
                    )
            except GoozaliAPIError as exc:
                warnings.append(f"Goozali live fetch failed: {exc}")

        gz_path = Path(goozali_file) if goozali_file is not None else DEFAULT_GOOZALI_JOBS_PATH
        if gz_path.exists() and (goozali_file is not None or not fetched_goozali_ok):
            if fetch_goozali and not fetched_goozali_ok:
                warnings.append(f"Falling back to cached Goozali jobs from {gz_path}.")
            raw_jobs.extend(load_goozali_jobs_file(gz_path, now=ref_now))

    # LinkedIn source
    if use_samples and linkedin_file is None:
        sample_li = SAMPLES_DIR / "sample_linkedin_jobs.json"
        if sample_li.exists():
            raw_jobs.extend(load_linkedin_jobs_file(sample_li, now=ref_now))
    else:
        li_path = Path(linkedin_file) if linkedin_file is not None else DEFAULT_LINKEDIN_JOBS_PATH
        if li_path.exists():
            raw_jobs.extend(load_linkedin_jobs_file(li_path, now=ref_now))

    # Company career pages source (enriched Israeli High-Tech companies)
    if not use_samples or career_jobs_file is not None:
        cp_path = Path(career_jobs_file) if career_jobs_file is not None else DEFAULT_CAREER_JOBS_PATH
        if cp_path.exists():
            raw_jobs.extend(load_career_page_jobs_file(cp_path, now=ref_now))

    if not raw_jobs:
        warnings.append(
            "No job postings loaded. Provide --fetch-goozali, --goozali-file, --linkedin-file, "
            "or run `python -m job_finder demo`."
        )

    # 4. Deduplicate across platforms
    unique_jobs, dedup_stats = deduplicate_jobs(raw_jobs)

    # 5. Score and rank 0-100%
    matched_jobs, filtered_out = match_jobs(unique_jobs, resume, preferences)

    # 6. Market insights & Resume Advisor
    market_insights = analyze_market(matched_jobs, resume, preferences)

    # 7. Bilingual EN + HE Interview Prep for Top 5
    prep_plans = generate_top_prep_plans(matched_jobs, resume, top_n=top_n_prep)

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    report = PipelineReport(
        generated_at=generated_at,
        mode=mode,
        is_demo=use_samples,
        resume=resume,
        preferences=preferences,
        dedup_stats=dedup_stats,
        matched_jobs=matched_jobs,
        filtered_out_count=filtered_out,
        market_insights=market_insights,
        prep_plans=prep_plans,
        attribution="Jobs data: Goozali",
        warnings=warnings,
    )

    # 8. Generate HTML, Markdown, and JSON reports
    generate_reports(report, output_dir=output_dir)

    # 9. Persist last run summary snapshot
    DEFAULT_LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Keep a trimmed resume raw_text excerpt inside report_data.json for Gemini on-demand prep
    data_json_file = Path(output_dir) / "report_data.json"
    if data_json_file.exists() and resume.raw_text:
        try:
            rd = json.loads(data_json_file.read_text(encoding="utf-8"))
            if isinstance(rd.get("resume"), dict):
                rd["resume"]["raw_text"] = resume.raw_text[:8000]
                data_json_file.write_text(
                    json.dumps(rd, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
        except (OSError, json.JSONDecodeError):
            pass

    DEFAULT_LAST_RUN_PATH.write_text(
        json.dumps(
            {
                "generated_at": report.generated_at,
                "mode": report.mode,
                "is_demo": report.is_demo,
                "resume_file": report.resume.source_file,
                "candidate_name": report.resume.candidate_name,
                "matched_count": len(report.matched_jobs),
                "filtered_out_count": report.filtered_out_count,
                "dedup_stats": report.dedup_stats.to_dict(),
                "prep_count": len(report.prep_plans),
                "output_dir": str(output_dir),
                "report_paths": report.report_paths,
                "warnings": report.warnings,
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    return report
