"""Market intelligence analyzer and prioritized Resume Improvement advisor."""

from __future__ import annotations

from collections import Counter
from statistics import median

from job_finder.models import (
    MarketInsights,
    MatchedJob,
    ResumeImprovement,
    ResumeProfile,
    SearchPreferences,
    SkillStat,
)
from job_finder.resume_parser import normalize_skill_name


def _normalize_city(location: str) -> str:
    raw = (location or "").strip()
    if not raw:
        return "Unspecified"
    city = raw.split(",")[0].strip()
    if city.lower().startswith("tel aviv"):
        return "Tel Aviv"
    return city


def analyze_market(
    matched_jobs: list[MatchedJob],
    resume: ResumeProfile,
    preferences: SearchPreferences | None = None,
) -> MarketInsights:
    """Analyze market skill demand, gaps, competition/age trends, and generate resume proposals."""
    total = len(matched_jobs)
    if total == 0:
        return MarketInsights(
            total_jobs_analyzed=0,
            resume_improvements=[
                ResumeImprovement(
                    category="Search Strategy",
                    priority="High",
                    title="No jobs matched current criteria",
                    description="All openings were filtered out or no job sources were supplied.",
                    action_items=[
                        "Run python -m job_finder preferences reset to test Resume-Only Mode.",
                        "Import LinkedIn jobs or fetch Goozali jobs before re-running.",
                    ],
                )
            ],
        )

    resume_skill_set = {normalize_skill_name(s).lower() for s in resume.skills}

    skill_counts: Counter[str] = Counter()
    skill_score_sums: Counter[str] = Counter()
    work_modes: Counter[str] = Counter()
    seniorities: Counter[str] = Counter()
    locations: Counter[str] = Counter()
    fields: Counter[str] = Counter()
    companies: Counter[str] = Counter()

    applicants_vals: list[int] = []
    low_competition_count = 0
    fresh_jobs_count = 0

    for item in matched_jobs:
        job = item.job
        work_modes[job.work_mode or "Unknown"] += 1
        seniorities[job.seniority or "Unspecified"] += 1
        locations[_normalize_city(job.location)] += 1
        fields[job.field or "Engineering"] += 1
        if job.company:
            companies[job.company] += 1

        if job.applicants_count is not None:
            applicants_vals.append(job.applicants_count)
            if job.applicants_count <= 25:
                low_competition_count += 1

        if job.job_age_days is not None and job.job_age_days <= 3:
            fresh_jobs_count += 1

        seen_in_job: set[str] = set()
        for skill in list(item.matched_skills) + list(item.missing_skills):
            norm = normalize_skill_name(skill)
            if norm and norm.lower() not in seen_in_job:
                skill_counts[norm] += 1
                skill_score_sums[norm] += item.match_score
                seen_in_job.add(norm.lower())

    top_skills: list[SkillStat] = []
    for skill, count in skill_counts.most_common(18):
        top_skills.append(
            SkillStat(
                skill=skill,
                count=count,
                pct_of_jobs=round((count / total) * 100.0, 1),
                matched_by_candidate=skill.lower() in resume_skill_set,
                avg_score_with_skill=round(skill_score_sums[skill] / count, 1),
            )
        )

    # High-ROI missing skills: focus especially on jobs scoring >= 55% (or top half)
    top_slice = [m for m in matched_jobs if m.match_score >= 55] or matched_jobs[: max(5, total // 2)]
    missing_counts: Counter[str] = Counter()
    missing_score_sums: Counter[str] = Counter()
    for m in top_slice:
        for skill in m.missing_skills:
            norm = normalize_skill_name(skill)
            if norm and norm.lower() not in resume_skill_set:
                missing_counts[norm] += 1
                missing_score_sums[norm] += m.match_score

    high_roi_missing: list[SkillStat] = []
    for skill, count in missing_counts.most_common(10):
        high_roi_missing.append(
            SkillStat(
                skill=skill,
                count=count,
                pct_of_jobs=round((count / len(top_slice)) * 100.0, 1),
                matched_by_candidate=False,
                avg_score_with_skill=round(missing_score_sums[skill] / count, 1),
            )
        )

    avg_app = round(sum(applicants_vals) / len(applicants_vals), 1) if applicants_vals else None
    med_app = round(float(median(applicants_vals)), 1) if applicants_vals else None

    top_companies = [
        {"company": comp, "openings": cnt}
        for comp, cnt in companies.most_common(8)
    ]

    improvements = _build_resume_improvements(
        matched_jobs=matched_jobs,
        resume=resume,
        high_roi_missing=high_roi_missing,
        low_competition_count=low_competition_count,
        fresh_jobs_count=fresh_jobs_count,
        preferences=preferences,
    )

    return MarketInsights(
        total_jobs_analyzed=total,
        top_skills=top_skills,
        high_roi_missing_skills=high_roi_missing,
        work_mode_distribution=dict(work_modes.most_common()),
        seniority_distribution=dict(seniorities.most_common()),
        location_distribution=dict(locations.most_common()),
        field_distribution=dict(fields.most_common()),
        avg_applicants=avg_app,
        median_applicants=med_app,
        low_competition_count=low_competition_count,
        fresh_jobs_count=fresh_jobs_count,
        top_hiring_companies=top_companies,
        resume_improvements=improvements,
    )


def _build_resume_improvements(
    *,
    matched_jobs: list[MatchedJob],
    resume: ResumeProfile,
    high_roi_missing: list[SkillStat],
    low_competition_count: int,
    fresh_jobs_count: int,
    preferences: SearchPreferences | None,
) -> list[ResumeImprovement]:
    proposals: list[ResumeImprovement] = []

    # 1. Keyword Gaps (High ROI missing skills)
    if high_roi_missing:
        top_gaps = high_roi_missing[:4]
        gap_names = ", ".join(s.skill for s in top_gaps)
        top_gap = top_gaps[0]
        proposals.append(
            ResumeImprovement(
                category="Keyword Gaps",
                priority="High",
                title=f"Close high-demand skill gaps ({gap_names})",
                description=(
                    f"{top_gap.skill} appears in {top_gap.count} of your top-matching roles ({top_gap.pct_of_jobs}%), "
                    f"alongside {', '.join(s.skill for s in top_gaps[1:]) or 'adjacent platform skills'}. "
                    "Adding truthful hands-on evidence for even 1–2 of these can noticeably lift ATS and recruiter match scores."
                ),
                action_items=[
                    f"If you already have real production or side-project exposure to {gap_names}, surface it explicitly in your Skills section and experience bullets.",
                    f"If {top_gap.skill} is genuinely new to you, build a focused weekend proof-of-work repo (e.g., provisioning an AWS EKS/FastAPI stack with {top_gap.skill}) and link it on GitHub.",
                    "Mirror exact industry terminology from target job descriptions (e.g., 'Infrastructure as Code (Terraform)', 'Distributed Streaming').",
                ],
            )
        )

    # 2. Impact & Metrics
    if not resume.has_metrics:
        proposals.append(
            ResumeImprovement(
                category="Impact & Metrics",
                priority="High",
                title="Add quantified engineering impact to every recent role",
                description=(
                    "No strong numeric metrics (%, latency ms, throughput, cost reduction, scale multipliers) were detected in your resume. "
                    "Recruiters and hiring managers scan for concrete business and technical outcomes."
                ),
                action_items=[
                    "Convert duty-based bullets into 'Action + Architecture + Quantified Outcome' statements.",
                    "Include concrete scale signals: requests/sec, daily events, P99 latency improvements, uptime SLOs, or cloud cost savings (%).",
                ],
            )
        )
    else:
        proposals.append(
            ResumeImprovement(
                category="Impact & Metrics",
                priority="Medium",
                title="Highlight AI/Platform ROI metrics at the top of your latest role",
                description=(
                    "Your resume already includes strong quantified outcomes. Ensure your top 2 bullets under your latest role directly mirror the highest-scoring target jobs (throughput, latency, reliability, and AI evaluation accuracy)."
                ),
                action_items=[
                    "Lead your most recent role with your single strongest architecture + scale bullet.",
                    "Pair every AI/LLM bullet with measurable quality or latency impact (e.g., precision lift, P95 latency, cost/token savings).",
                ],
            )
        )

    # 3. Structure & ATS
    ats_issues: list[str] = []
    if not resume.has_summary:
        ats_issues.append("Add a crisp 3-line Executive Summary naming your target title, years of experience, and core stack.")
    if not resume.has_links:
        ats_issues.append("Add clickable GitHub and LinkedIn profile URLs in the header.")
    if resume.word_count < 220:
        ats_issues.append(f"Resume is brief ({resume.word_count} words); expand technical depth on system architecture and production ownership.")
    elif resume.word_count > 950:
        ats_issues.append(f"Resume is lengthy ({resume.word_count} words); tighten older roles to keep ATS scan and recruiter review focused (400–750 words).")

    if ats_issues:
        proposals.append(
            ResumeImprovement(
                category="Structure & ATS",
                priority="Medium",
                title="Strengthen ATS readability and header positioning",
                description="Small structural upgrades improve both automated keyword parsing and 10-second recruiter skim clarity.",
                action_items=ats_issues,
            )
        )
    else:
        proposals.append(
            ResumeImprovement(
                category="Structure & ATS",
                priority="Low",
                title="Maintain ATS-clean formatting across tailored variants",
                description=(
                    f"Your resume structure is healthy ({resume.word_count} words, summary present, links present, quantified metrics detected). "
                    "Keep a single-column layout and consider two light headline variants: one for AI Platform roles and one for Distributed Backend/Data roles."
                ),
                action_items=[
                    "Keep skills grouped logically (Languages, Backend/APIs, Data/Streaming, AI/ML Platform, Cloud/DevOps).",
                    "Tailor the top 3 headline keywords to match each Top-5 role before applying.",
                ],
            )
        )

    # 4. Positioning & Search Strategy
    top_fast_wins = [
        m
        for m in matched_jobs[:8]
        if (m.job.applicants_count is None or m.job.applicants_count <= 40)
        and (m.job.job_age_days is None or m.job.job_age_days <= 4)
    ]
    fast_win_names = ", ".join(f"{m.job.company} ({m.match_score}%)" for m in top_fast_wins[:3])
    mode_note = (
        "Currently running in Resume-Only Mode — add optional constraints in config/preferences.json or /preferences if you want to focus strictly on Hybrid/Remote or low-applicant openings."
        if (preferences is None or preferences.is_resume_only())
        else "Active preferences are narrowing your pool; periodically test Resume-Only Mode to make sure great adjacent roles aren't excluded."
    )

    strategy_actions = [
        f"Apply first to fresh, lower-competition top matches: {fast_win_names}." if fast_win_names else "Prioritize roles under 4 days old with <= 35 applicants for highest callback rates.",
        f"You have {fresh_jobs_count} fresh openings (<= 3 days) and {low_competition_count} low-competition openings (<= 25 applicants) in this snapshot.",
        mode_note,
    ]
    proposals.append(
        ResumeImprovement(
            category="Positioning & Search Strategy",
            priority="High" if top_fast_wins else "Medium",
            title="Prioritize fresh, low-competition high-match roles first",
            description=(
                "Application timing and applicant density strongly impact recruiter response rates. "
                "Roles posted within the last 72 hours with fewer than 35 applicants consistently yield faster first screens."
            ),
            action_items=strategy_actions,
        )
    )

    return proposals
