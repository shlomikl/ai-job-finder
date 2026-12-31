"""Weighted 0-100% job matching engine with optional SearchPreferences narrowing filters."""

from __future__ import annotations

import re

from job_finder.models import (
    DEFAULT_SCORING_WEIGHTS,
    JobPosting,
    MatchedJob,
    ResumeProfile,
    SearchPreferences,
)
from job_finder.resume_parser import (
    CANONICAL_SKILL_LOOKUP,
    extract_skills_from_text,
    normalize_skill_name,
)

_SENIORITY_LEVELS: dict[str, int] = {
    "intern": 0,
    "junior": 1,
    "entry": 1,
    "mid": 2,
    "mid-level": 2,
    "senior": 3,
    "lead": 4,
    "staff": 4,
    "principal": 5,
    "manager": 4,
    "director": 5,
}

_STOPWORDS = {
    "and", "the", "for", "with", "from", "that", "this", "will", "your", "our", "are",
    "you", "have", "has", "into", "using", "build", "work", "team", "role", "join",
    "years", "experience", "required", "strong", "plus", "high", "scale", "looking",
}


def _norm_weights(weights: dict[str, float]) -> dict[str, float]:
    merged = {k: max(0.0, float(weights.get(k, v))) for k, v in DEFAULT_SCORING_WEIGHTS.items()}
    total = sum(merged.values())
    if total <= 0:
        return dict(DEFAULT_SCORING_WEIGHTS)
    return {k: v / total for k, v in merged.items()}


def _job_skills(job: JobPosting) -> list[str]:
    skills: list[str] = []
    seen: set[str] = set()
    for s in job.tech_stack:
        norm = normalize_skill_name(s)
        if norm and norm.lower() not in seen:
            skills.append(norm)
            seen.add(norm.lower())
    for s in extract_skills_from_text(f"{job.title} {job.description} {job.snippet}"):
        if s.lower() not in seen:
            skills.append(s)
            seen.add(s.lower())
    return skills


def _passes_preferences_filters(
    job: JobPosting,
    job_skills: list[str],
    prefs: SearchPreferences,
) -> bool:
    """Apply optional narrowing filters ONLY when set in SearchPreferences."""
    if prefs.is_resume_only():
        return True

    job_blob = f"{job.title} {job.company} {job.description} {job.snippet} {' '.join(job_skills)}".lower()
    job_skill_set = {s.lower() for s in job_skills}

    if prefs.exclude_companies:
        comp_low = job.company.lower()
        if any(ex.lower() in comp_low for ex in prefs.exclude_companies):
            return False

    if prefs.exclude_keywords:
        if any(kw.lower() in job_blob for kw in prefs.exclude_keywords):
            return False

    if prefs.must_have_skills:
        for req in prefs.must_have_skills:
            req_clean = req.strip()
            if not req_clean:
                continue
            req_low = req_clean.lower()
            if req_low in CANONICAL_SKILL_LOOKUP:
                if CANONICAL_SKILL_LOOKUP[req_low].lower() not in job_skill_set:
                    return False
            else:
                pattern = re.compile(
                    rf"(?<![A-Za-z0-9_+#.]){re.escape(req_clean)}(?![A-Za-z0-9_+#])",
                    re.IGNORECASE,
                )
                if not pattern.search(job_blob):
                    return False

    if prefs.locations:
        loc_blob = f"{job.location} {job.work_mode}".lower()
        if not any(loc.lower() in loc_blob for loc in prefs.locations):
            return False

    if prefs.work_modes:
        allowed_modes = {m.lower() for m in prefs.work_modes}
        if job.work_mode and job.work_mode.lower() != "unknown" and job.work_mode.lower() not in allowed_modes:
            return False

    if prefs.seniority_levels:
        allowed_sen = {s.lower() for s in prefs.seniority_levels}
        if job.seniority and job.seniority.lower() not in allowed_sen:
            return False

    if prefs.fields:
        job_fields = {f.lower() for f in ([job.field] + list(job.secondary_fields)) if f}
        if job_fields and not any(
            any(pf.lower() in jf or jf in pf.lower() for jf in job_fields)
            for pf in prefs.fields
        ):
            return False

    if prefs.ai_only and not job.is_ai:
        return False

    if prefs.managerial_only and not job.is_managerial:
        return False

    if prefs.startup_only and not job.is_startup:
        return False

    if prefs.max_job_age_days is not None and job.job_age_days is not None:
        if job.job_age_days > prefs.max_job_age_days:
            return False

    if prefs.max_applicants is not None and job.applicants_count is not None:
        if job.applicants_count > prefs.max_applicants:
            return False

    return True


def _score_skills(
    resume_skills: set[str],
    job_skills: list[str],
    prefs: SearchPreferences,
) -> tuple[float, list[str], list[str]]:
    if not job_skills:
        return 0.65, [], []

    matched = [s for s in job_skills if s.lower() in resume_skills]
    missing = [s for s in job_skills if s.lower() not in resume_skills]
    base_ratio = len(matched) / len(job_skills)

    # Small bonus if nice_to_have_skills appear in the job
    bonus = 0.0
    if prefs.nice_to_have_skills:
        nth = {normalize_skill_name(s).lower() for s in prefs.nice_to_have_skills}
        hits = sum(1 for s in job_skills if s.lower() in nth)
        bonus = min(0.10, (hits / max(1, len(nth))) * 0.12)

    return min(1.0, base_ratio + bonus), matched, missing


def _tokenize_title(text: str) -> set[str]:
    tokens = re.findall(r"[a-z0-9+#]+", text.lower())
    ignored = {"the", "and", "of", "in", "for", "a", "an", "sr", "jr", "hybrid", "remote"}
    return {t for t in tokens if len(t) >= 2 and t not in ignored}


def _score_title(job: JobPosting, resume: ResumeProfile, prefs: SearchPreferences) -> float:
    job_tokens = _tokenize_title(f"{job.title} {job.role} {job.field}")
    if not job_tokens:
        return 0.5

    ref_titles = list(prefs.target_roles) if prefs.target_roles else []
    ref_titles.extend(resume.titles)
    if resume.linkedin_headline:
        ref_titles.append(resume.linkedin_headline)
    if not ref_titles:
        ref_titles = list(resume.domains)

    best = 0.0
    for ref in ref_titles:
        ref_tokens = _tokenize_title(ref)
        if not ref_tokens:
            continue
        overlap = len(job_tokens & ref_tokens)
        union = len(job_tokens | ref_tokens)
        # Blend recall over reference title with Jaccard
        recall = overlap / len(ref_tokens)
        jaccard = overlap / union if union else 0.0
        score = 0.65 * recall + 0.35 * jaccard
        if score > best:
            best = score

    # Boost if job field aligns with candidate domains
    if job.field and any(job.field.lower() in d.lower() or d.lower() in job.field.lower() for d in resume.domains):
        best = min(1.0, best + 0.12)

    return min(1.0, max(0.15, best))


def _score_seniority(job: JobPosting, resume: ResumeProfile, prefs: SearchPreferences) -> float:
    cand_level = _SENIORITY_LEVELS.get((resume.seniority or "Mid").lower(), 2)
    job_sen_key = (job.seniority or "").lower()
    if job_sen_key not in _SENIORITY_LEVELS:
        # Infer from experience_min if available
        if job.experience_min is not None and resume.years_experience is not None:
            if resume.years_experience >= job.experience_min:
                return 0.92
            diff = job.experience_min - resume.years_experience
            return max(0.35, 0.90 - 0.18 * diff)
        return 0.75

    job_level = _SENIORITY_LEVELS[job_sen_key]
    diff = abs(cand_level - job_level)
    if diff == 0:
        score = 1.0
    elif diff == 1:
        score = 0.80
    elif diff == 2:
        score = 0.45
    else:
        score = 0.20

    if prefs.seniority_levels and job.seniority.lower() in {s.lower() for s in prefs.seniority_levels}:
        score = min(1.0, score + 0.10)
    return score


def _score_keywords(job: JobPosting, resume: ResumeProfile) -> float:
    resume_words = {
        w for w in re.findall(r"[a-z]{3,}", resume.raw_text.lower()) if w not in _STOPWORDS
    }
    job_words = {
        w
        for w in re.findall(r"[a-z]{3,}", f"{job.title} {job.description} {job.snippet}".lower())
        if w not in _STOPWORDS
    }
    if not resume_words or not job_words:
        return 0.5
    overlap = len(resume_words & job_words)
    # Normalize against smaller sensible denominator so focused descriptions score fairly
    denom = max(12, min(len(job_words), 45))
    return min(1.0, overlap / denom * 1.45)


def _score_location_mode(job: JobPosting, resume: ResumeProfile, prefs: SearchPreferences) -> float:
    target_locs = prefs.locations or resume.locations
    target_modes = prefs.work_modes or resume.work_modes

    loc_score = 0.75
    if target_locs:
        job_loc = (job.location or "").lower()
        if job.work_mode == "Remote" or any(loc.lower() in job_loc for loc in target_locs):
            loc_score = 1.0
        elif "israel" in job_loc and any(
            city in " ".join(target_locs).lower() for city in ("tel aviv", "herzliya", "haifa", "israel")
        ):
            loc_score = 0.75
        else:
            loc_score = 0.45

    mode_score = 0.75
    if target_modes:
        if job.work_mode.lower() in {m.lower() for m in target_modes}:
            mode_score = 1.0
        elif job.work_mode == "Unknown":
            mode_score = 0.70
        else:
            mode_score = 0.40

    return 0.55 * loc_score + 0.45 * mode_score


def match_jobs(
    jobs: list[JobPosting],
    resume: ResumeProfile,
    preferences: SearchPreferences | None = None,
) -> tuple[list[MatchedJob], int]:
    """Filter (when preferences are set) and rank jobs 0-100% against the candidate's resume."""
    prefs = preferences or SearchPreferences()
    weights = _norm_weights(prefs.scoring_weights)
    resume_skill_set = {normalize_skill_name(s).lower() for s in resume.skills}

    matched_list: list[MatchedJob] = []
    filtered_out = 0

    for job in jobs:
        job_skills = _job_skills(job)
        if not _passes_preferences_filters(job, job_skills, prefs):
            filtered_out += 1
            continue

        s_skills, matched_skills, missing_skills = _score_skills(resume_skill_set, job_skills, prefs)
        s_title = _score_title(job, resume, prefs)
        s_seniority = _score_seniority(job, resume, prefs)
        s_keywords = _score_keywords(job, resume)
        s_loc_mode = _score_location_mode(job, resume, prefs)

        weighted = (
            s_skills * weights["skills"]
            + s_title * weights["title"]
            + s_seniority * weights["seniority"]
            + s_keywords * weights["keywords"]
            + s_loc_mode * weights["location_mode"]
        )
        score_pct = max(0, min(100, int(round(weighted * 100))))

        if not prefs.is_resume_only() and score_pct < prefs.min_match_score:
            filtered_out += 1
            continue

        reasons: list[str] = []
        if matched_skills:
            reasons.append(
                f"Matched {len(matched_skills)}/{len(job_skills)} skills ({', '.join(matched_skills[:4])})"
            )
        if s_title >= 0.75:
            reasons.append("Strong role & domain alignment")
        if s_seniority >= 0.80 and job.seniority:
            reasons.append(f"Seniority fit ({job.seniority})")
        if job.work_mode in {"Remote", "Hybrid"} and s_loc_mode >= 0.85:
            reasons.append(f"Preferred {job.work_mode} / {job.location or 'location'}")
        if job.applicants_count is not None and job.applicants_count <= 25:
            reasons.append("Low applicant competition")
        if job.job_age_days is not None and job.job_age_days <= 2:
            reasons.append("Fresh opening")

        matched_list.append(
            MatchedJob(
                rank=0,
                job=job,
                match_score=score_pct,
                score_breakdown={
                    "skills": round(s_skills * 100, 1),
                    "title": round(s_title * 100, 1),
                    "seniority": round(s_seniority * 100, 1),
                    "keywords": round(s_keywords * 100, 1),
                    "location_mode": round(s_loc_mode * 100, 1),
                },
                matched_skills=matched_skills,
                missing_skills=missing_skills,
                match_reasons=reasons,
            )
        )

    matched_list.sort(
        key=lambda m: (
            -m.match_score,
            m.job.applicants_count if m.job.applicants_count is not None else 10**9,
            m.job.job_age_days if m.job.job_age_days is not None else 10**9,
            m.job.company.lower(),
        )
    )

    for idx, item in enumerate(matched_list, start=1):
        item.rank = idx

    return matched_list, filtered_out
