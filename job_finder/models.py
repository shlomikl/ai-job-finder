"""Core dataclasses and serialization helpers for AI Job Finder."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field as dc_field
from typing import Any

DEFAULT_SCORING_WEIGHTS: dict[str, float] = {
    "skills": 0.40,
    "title": 0.25,
    "seniority": 0.15,
    "keywords": 0.10,
    "location_mode": 0.10,
}


@dataclass
class JobPosting:
    """Normalized job posting from LinkedIn, Goozali, or merged cross-platform."""

    id: str
    title: str
    company: str
    company_url: str = ""
    location: str = ""
    work_mode: str = "Unknown"  # Remote | Hybrid | On-site | Unknown
    seniority: str = ""
    experience_min: int | None = None
    experience_max: int | None = None
    field: str = ""
    secondary_fields: list[str] = dc_field(default_factory=list)
    role: str = ""
    role_slug: str = ""
    tech_stack: list[str] = dc_field(default_factory=list)
    description: str = ""
    snippet: str = ""
    apply_url: str = ""
    job_url: str = ""
    posted_at: str | None = None
    first_seen_at: str | None = None
    job_age_days: int | None = None
    job_age_label: str = "Unknown"
    applicants_count: int | None = None
    applicants_text: str | None = None
    source: str = "goozali"  # "linkedin" | "goozali" | "both"
    sources: list[str] = dc_field(default_factory=list)
    source_ids: dict[str, str] = dc_field(default_factory=dict)
    is_ai: bool = False
    is_managerial: bool = False
    is_startup: bool = False
    funding_stage: str | None = None
    company_size: str | None = None

    def __post_init__(self) -> None:
        if not self.sources:
            if self.source == "both":
                self.sources = ["goozali", "linkedin"]
            elif self.source in {"linkedin", "goozali", "career_page"}:
                self.sources = [self.source]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResumeProfile:
    """Structured representation of the candidate's resume (and optional LinkedIn enrichment)."""

    source_file: str
    candidate_name: str = "Candidate"
    raw_text: str = ""
    skills: list[str] = dc_field(default_factory=list)
    titles: list[str] = dc_field(default_factory=list)
    seniority: str = "Mid"
    years_experience: int | None = None
    domains: list[str] = dc_field(default_factory=list)
    locations: list[str] = dc_field(default_factory=list)
    work_modes: list[str] = dc_field(default_factory=list)
    has_metrics: bool = False
    has_summary: bool = False
    has_links: bool = False
    word_count: int = 0
    linkedin_headline: str = ""

    def to_dict(self, include_raw_text: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if not include_raw_text:
            data["raw_text"] = ""
        return data


@dataclass
class SearchPreferences:
    """Optional user search preferences. Empty defaults = Resume-Only Mode."""

    target_roles: list[str] = dc_field(default_factory=list)
    must_have_skills: list[str] = dc_field(default_factory=list)
    nice_to_have_skills: list[str] = dc_field(default_factory=list)
    exclude_keywords: list[str] = dc_field(default_factory=list)
    exclude_companies: list[str] = dc_field(default_factory=list)
    locations: list[str] = dc_field(default_factory=list)
    work_modes: list[str] = dc_field(default_factory=list)
    seniority_levels: list[str] = dc_field(default_factory=list)
    fields: list[str] = dc_field(default_factory=list)
    ai_only: bool = False
    managerial_only: bool = False
    startup_only: bool = False
    max_job_age_days: int | None = None
    max_applicants: int | None = None
    min_match_score: int = 0
    scoring_weights: dict[str, float] = dc_field(
        default_factory=lambda: dict(DEFAULT_SCORING_WEIGHTS)
    )

    def is_resume_only(self) -> bool:
        """Return True when no active constraints or custom scoring weights are set."""
        has_lists = any(
            [
                self.target_roles,
                self.must_have_skills,
                self.nice_to_have_skills,
                self.exclude_keywords,
                self.exclude_companies,
                self.locations,
                self.work_modes,
                self.seniority_levels,
                self.fields,
            ]
        )
        has_flags = self.ai_only or self.managerial_only or self.startup_only
        has_bounds = (
            self.max_job_age_days is not None
            or self.max_applicants is not None
            or self.min_match_score > 0
        )
        custom_weights = any(
            abs(self.scoring_weights.get(k, v) - v) > 1e-6
            for k, v in DEFAULT_SCORING_WEIGHTS.items()
        )
        return not (has_lists or has_flags or has_bounds or custom_weights)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SearchPreferences":
        if not data:
            return cls()

        def _str_list(key: str) -> list[str]:
            val = data.get(key)
            if val is None:
                return []
            if isinstance(val, str):
                return [item.strip() for item in val.split(",") if item.strip()]
            if isinstance(val, list):
                return [str(item).strip() for item in val if str(item).strip()]
            return []

        def _opt_int(key: str) -> int | None:
            val = data.get(key)
            if val is None or val == "":
                return None
            try:
                num = int(val)
                return num if num >= 0 else None
            except (TypeError, ValueError):
                return None

        raw_weights = data.get("scoring_weights")
        weights = dict(DEFAULT_SCORING_WEIGHTS)
        if isinstance(raw_weights, dict):
            parsed: dict[str, float] = {}
            for k in DEFAULT_SCORING_WEIGHTS:
                if k in raw_weights:
                    try:
                        w = float(raw_weights[k])
                        parsed[k] = max(0.0, w)
                    except (TypeError, ValueError):
                        parsed[k] = DEFAULT_SCORING_WEIGHTS[k]
                else:
                    parsed[k] = DEFAULT_SCORING_WEIGHTS[k]
            total = sum(parsed.values())
            if total > 0:
                weights = {k: round(v / total, 4) for k, v in parsed.items()}

        min_score_raw = data.get("min_match_score", 0)
        try:
            min_score = max(0, min(100, int(min_score_raw or 0)))
        except (TypeError, ValueError):
            min_score = 0

        return cls(
            target_roles=_str_list("target_roles"),
            must_have_skills=_str_list("must_have_skills"),
            nice_to_have_skills=_str_list("nice_to_have_skills"),
            exclude_keywords=_str_list("exclude_keywords"),
            exclude_companies=_str_list("exclude_companies"),
            locations=_str_list("locations"),
            work_modes=_str_list("work_modes"),
            seniority_levels=_str_list("seniority_levels"),
            fields=_str_list("fields"),
            ai_only=bool(data.get("ai_only", False)),
            managerial_only=bool(data.get("managerial_only", False)),
            startup_only=bool(data.get("startup_only", False)),
            max_job_age_days=_opt_int("max_job_age_days"),
            max_applicants=_opt_int("max_applicants"),
            min_match_score=min_score,
            scoring_weights=weights,
        )


@dataclass
class MatchedJob:
    """Job posting enriched with match score, breakdown, skill overlap, and prep links."""

    rank: int
    job: JobPosting
    match_score: int  # 0-100
    score_breakdown: dict[str, float] = dc_field(default_factory=dict)
    matched_skills: list[str] = dc_field(default_factory=list)
    missing_skills: list[str] = dc_field(default_factory=list)
    match_reasons: list[str] = dc_field(default_factory=list)
    prep_en_path: str = ""
    prep_he_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "job": self.job.to_dict(),
            "match_score": self.match_score,
            "score_breakdown": dict(self.score_breakdown),
            "matched_skills": list(self.matched_skills),
            "missing_skills": list(self.missing_skills),
            "match_reasons": list(self.match_reasons),
            "prep_en_path": self.prep_en_path,
            "prep_he_path": self.prep_he_path,
        }


@dataclass
class DedupStats:
    """Statistics produced by cross-platform deduplication."""

    raw_total: int = 0
    linkedin_count: int = 0
    goozali_count: int = 0
    career_page_count: int = 0
    unique_total: int = 0
    duplicates_removed: int = 0
    matched_both: int = 0
    linkedin_only: int = 0
    goozali_only: int = 0
    career_page_only: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SkillStat:
    """Aggregated market demand metrics for a single skill."""

    skill: str
    count: int
    pct_of_jobs: float
    matched_by_candidate: bool
    avg_score_with_skill: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResumeImprovement:
    """Prioritized actionable recommendation for the candidate's resume or search."""

    category: str
    priority: str  # "High" | "Medium" | "Low"
    title: str
    description: str
    action_items: list[str] = dc_field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MarketInsights:
    """Comprehensive market intelligence and resume improvement proposals."""

    total_jobs_analyzed: int = 0
    top_skills: list[SkillStat] = dc_field(default_factory=list)
    high_roi_missing_skills: list[SkillStat] = dc_field(default_factory=list)
    work_mode_distribution: dict[str, int] = dc_field(default_factory=dict)
    seniority_distribution: dict[str, int] = dc_field(default_factory=dict)
    location_distribution: dict[str, int] = dc_field(default_factory=dict)
    field_distribution: dict[str, int] = dc_field(default_factory=dict)
    avg_applicants: float | None = None
    median_applicants: float | None = None
    low_competition_count: int = 0
    fresh_jobs_count: int = 0
    top_hiring_companies: list[dict[str, Any]] = dc_field(default_factory=list)
    resume_improvements: list[ResumeImprovement] = dc_field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_jobs_analyzed": self.total_jobs_analyzed,
            "top_skills": [s.to_dict() for s in self.top_skills],
            "high_roi_missing_skills": [s.to_dict() for s in self.high_roi_missing_skills],
            "work_mode_distribution": dict(self.work_mode_distribution),
            "seniority_distribution": dict(self.seniority_distribution),
            "location_distribution": dict(self.location_distribution),
            "field_distribution": dict(self.field_distribution),
            "avg_applicants": self.avg_applicants,
            "median_applicants": self.median_applicants,
            "low_competition_count": self.low_competition_count,
            "fresh_jobs_count": self.fresh_jobs_count,
            "top_hiring_companies": list(self.top_hiring_companies),
            "resume_improvements": [r.to_dict() for r in self.resume_improvements],
        }


@dataclass
class PrepSectionContent:
    """Single-language structured interview preparation content."""

    language: str  # "en" | "he"
    direction: str  # "ltr" | "rtl"
    executive_summary: str
    match_pitch: str
    strengths: list[str] = dc_field(default_factory=list)
    gap_plan: list[dict[str, str]] = dc_field(default_factory=list)
    technical_questions: list[dict[str, str]] = dc_field(default_factory=list)
    behavioral_questions: list[dict[str, str]] = dc_field(default_factory=list)
    questions_for_interviewer: list[str] = dc_field(default_factory=list)
    readiness_checklist: list[dict[str, str]] = dc_field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class InterviewPrepPlan:
    """Bilingual (EN + HE) interview readiness plan for a top matched job."""

    rank: int
    slug: str
    job_id: str
    job_title: str
    company: str
    match_score: int
    source: str
    en_filename: str
    he_filename: str
    en: PrepSectionContent
    he: PrepSectionContent

    def to_dict(self) -> dict[str, Any]:
        return {
            "rank": self.rank,
            "slug": self.slug,
            "job_id": self.job_id,
            "job_title": self.job_title,
            "company": self.company,
            "match_score": self.match_score,
            "source": self.source,
            "en_filename": self.en_filename,
            "he_filename": self.he_filename,
            "en": self.en.to_dict(),
            "he": self.he.to_dict(),
        }


@dataclass
class PipelineReport:
    """Complete output of an end-to-end AI Job Finder pipeline execution."""

    generated_at: str
    mode: str  # "resume_only" | "fine_tuned"
    is_demo: bool
    resume: ResumeProfile
    preferences: SearchPreferences
    dedup_stats: DedupStats
    matched_jobs: list[MatchedJob] = dc_field(default_factory=list)
    filtered_out_count: int = 0
    market_insights: MarketInsights = dc_field(default_factory=MarketInsights)
    prep_plans: list[InterviewPrepPlan] = dc_field(default_factory=list)
    attribution: str = "Jobs data: Goozali"
    warnings: list[str] = dc_field(default_factory=list)
    report_paths: dict[str, str] = dc_field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "mode": self.mode,
            "is_demo": self.is_demo,
            "resume": self.resume.to_dict(include_raw_text=False),
            "preferences": self.preferences.to_dict(),
            "dedup_stats": self.dedup_stats.to_dict(),
            "matched_jobs": [m.to_dict() for m in self.matched_jobs],
            "filtered_out_count": self.filtered_out_count,
            "market_insights": self.market_insights.to_dict(),
            "prep_plans": [p.to_dict() for p in self.prep_plans],
            "attribution": self.attribution,
            "warnings": list(self.warnings),
            "report_paths": dict(self.report_paths),
        }
