# Backend–Frontend Contract (`docs/FRONTEND_CONTRACT.md`)

This document defines the stable data schemas, output file paths, HTTP API endpoints, and security/bilingual rules shared between the Python backend (`job_finder/`) and the frontend layer (`job_finder/report_generator.py` + `job_finder/web_assets/*`).

> **Note for Frontend Engineer:** `job_finder/report_generator.py` and `job_finder/web_assets/preferences.html` currently ship with a clean, functional baseline so the pipeline runs end-to-end immediately. You may upgrade `job_finder/report_generator.py` and `job_finder/web_assets/*` (plus emit static CSS/JS under `reports/assets/*`) while keeping the exact function signatures, filenames, JSON schemas, and security invariants below.

---

## 1. Entrypoints & Output Filenames

`job_finder/pipeline.py` calls:
```python
generate_reports(report: PipelineReport, output_dir: str | Path = "reports") -> dict[str, str]
```

Expected generated files inside `output_dir` (default `reports/`):
- `reports/index.html` — Main interactive ranked job table (`Match %`, `Applicants`, `Opening Job Age`, `Source`, matched/missing skills, Top-5 `EN` & `HE` prep links, `"Jobs data: Goozali"` attribution).
- `reports/market-insights.html` — Market demand visualization, high-ROI missing skills, competition/freshness trends, and prioritized Resume Improvement proposals.
- `reports/prep/job-{rank}-{slug}-en.html` — English (`<html lang="en" dir="ltr">`) interview prep page for each Top-5 plan.
- `reports/prep/job-{rank}-{slug}-he.html` — Hebrew (`<html lang="he" dir="rtl">`) interview prep page for each Top-5 plan.
- `reports/assets/*` — Optional static CSS/JS assets copied/written by `report_generator.py` (automatically served by `web_server.py` at `/assets/<file>` and `/reports/assets/<file>`).
- `reports/report_data.json` — Complete serialized `PipelineReport.to_dict()` payload (UTF-8, `ensure_ascii=False`).
- `reports/market_insights.md` — Markdown summary of market insights & resume proposals (UTF-8).

---

## 2. Core Data Schemas (`job_finder/models.py`)

### `PipelineReport`
```json
{
  "generated_at": "2026-12-23 09:50 UTC",
  "mode": "resume_only | fine_tuned",
  "is_demo": true,
  "resume": { "ResumeProfile" },
  "preferences": { "SearchPreferences" },
  "dedup_stats": { "DedupStats" },
  "matched_jobs": [ { "MatchedJob" } ],
  "filtered_out_count": 0,
  "market_insights": { "MarketInsights" },
  "prep_plans": [ { "InterviewPrepPlan" } ],
  "attribution": "Jobs data: Goozali",
  "warnings": [],
  "report_paths": { "index_html": "...", "market_insights_html": "...", "prep_1_en": "...", "prep_1_he": "..." }
}
```

### `MatchedJob`
- `rank: int` (1-based)
- `job: JobPosting`
- `match_score: int` (`0..100`)
- `score_breakdown: dict[str, float]` (`skills`, `title`, `seniority`, `keywords`, `location_mode`, each `0.0..100.0`)
- `matched_skills: list[str]`
- `missing_skills: list[str]`
- `match_reasons: list[str]`
- `prep_en_path: str` (relative to `reports/`, e.g. `"prep/job-1-wiz-senior-backend-engineer-en.html"` or `""`)
- `prep_he_path: str` (relative to `reports/`, e.g. `"prep/job-1-wiz-senior-backend-engineer-he.html"` or `""`)

### `JobPosting`
- `id: str`, `title: str`, `company: str`, `company_url: str`
- `location: str`, `work_mode: "Remote" | "Hybrid" | "On-site" | "Unknown"`
- `seniority: str`, `experience_min: int | None`, `experience_max: int | None`
- `field: str`, `secondary_fields: list[str]`, `role: str`, `role_slug: str`
- `tech_stack: list[str]`, `description: str`, `snippet: str`
- `apply_url: str`, `job_url: str`
- `posted_at: str | None`, `first_seen_at: str | None`
- `job_age_days: int | None`, `job_age_label: str`
- `applicants_count: int | None`, `applicants_text: str | None`
- `source: "linkedin" | "goozali" | "both"`, `sources: list[str]`, `source_ids: dict[str, str]`
- `is_ai: bool`, `is_managerial: bool`

### `DedupStats`
- `raw_total: int`, `linkedin_count: int`, `goozali_count: int`, `unique_total: int`, `duplicates_removed: int`, `matched_both: int`, `linkedin_only: int`, `goozali_only: int`

### `MarketInsights`
- `total_jobs_analyzed: int`
- `top_skills: list[SkillStat]` (`skill`, `count`, `pct_of_jobs`, `matched_by_candidate`, `avg_score_with_skill`)
- `high_roi_missing_skills: list[SkillStat]`
- `work_mode_distribution: dict[str, int]`
- `seniority_distribution: dict[str, int]`
- `location_distribution: dict[str, int]`
- `field_distribution: dict[str, int]`
- `avg_applicants: float | None`, `median_applicants: float | None`
- `low_competition_count: int`, `fresh_jobs_count: int`
- `top_hiring_companies: list[{"company": str, "openings": int}]`
- `resume_improvements: list[ResumeImprovement]` (`category`, `priority` `"High"|"Medium"|"Low"`, `title`, `description`, `action_items: list[str]`)

### `InterviewPrepPlan` & `PrepSectionContent`
- `InterviewPrepPlan`: `rank`, `slug`, `job_id`, `job_title`, `company`, `match_score`, `source`, `en_filename`, `he_filename`, `en: PrepSectionContent`, `he: PrepSectionContent`
- `PrepSectionContent`:
  - `language`: `"en"` | `"he"`, `direction`: `"ltr"` | `"rtl"`
  - `executive_summary: str`, `match_pitch: str`
  - `strengths: list[str]`
  - `gap_plan: list[{"skill", "topic", "study_action", "talking_point"}]`
  - `technical_questions: list[{"topic", "question", "hint"}]`
  - `behavioral_questions: list[{"competency", "question", "star_tip"}]`
  - `questions_for_interviewer: list[str]`
  - `readiness_checklist: list[{"id", "day", "category", "task"}]`

### `SearchPreferences`
- Lists: `target_roles`, `must_have_skills`, `nice_to_have_skills`, `exclude_keywords`, `exclude_companies`, `locations`, `work_modes`, `seniority_levels`, `fields`
- Booleans: `ai_only`, `managerial_only`, `startup_only`
- Bounds: `max_job_age_days: int | None`, `max_applicants: int | None`, `min_match_score: int` (`0..100`)
- Weights: `scoring_weights: {"skills": 0.40, "title": 0.25, "seniority": 0.15, "keywords": 0.10, "location_mode": 0.10}`

---

## 3. Local Web Server Endpoints (`job_finder/web_server.py`)

Server binds **strictly to `127.0.0.1`** (default port `8765`).

| Method & Route | Purpose |
|---|---|
| `GET /` | Serves `reports/index.html` (or setup fallback HTML if no report exists yet) |
| `GET /preferences` | Serves `job_finder/web_assets/preferences.html` |
| `GET /web_assets/<file>` | Serves files strictly contained inside `job_finder/web_assets/` |
| `GET /reports/<path>` | Serves files strictly contained inside `reports_dir` |
| `GET /index.html`, `/market-insights.html`, `/prep/<file>`, `/assets/<file>` | Convenience routes into `reports_dir` with path containment |
| `GET /api/status` | JSON: `resume`, `preferences`, `goozali`, `linkedin`, `last_run`, `reports_ready` |
| `GET /api/preferences` | JSON: `{ "preferences": SearchPreferences, "is_resume_only": bool, "preferences_path": str }` |
| `POST /api/preferences` | Validates & saves preferences JSON; returns `{ "preferences", "is_resume_only", "warnings" }` (or `400` on invalid data) |
| `DELETE /api/preferences` | Resets to Resume-Only Mode; returns `{ "preferences", "is_resume_only": true, "message" }` |
| `POST /api/run` | Runs `run_pipeline(...)` (body supports `use_samples`, `fetch_goozali`, `fallback_to_samples`); returns summary + `urls` |

---

## 4. Security, UTF-8 & Bilingual Rules (MANDATORY)

1. **HTML Escaping**: Escape every untrusted/external field (job title, company, description, skills, URLs, candidate name) with `html.escape(..., quote=True)`. Never interpolate raw strings into `innerHTML`.
2. **URL Validation**: Only emit external links whose scheme is `http://` or `https://` (`safe_external_url`). Add `target="_blank" rel="noopener noreferrer"`.
3. **UTF-8 Everywhere**: Always write HTML/JSON/CSS/JS/Markdown files with `encoding="utf-8"` and `<meta charset="utf-8" />`.
4. **Bilingual RTL/LTR**:
   - English prep pages MUST use `<html lang="en" dir="ltr">`.
   - Hebrew prep pages MUST use `<html lang="he" dir="rtl">` and CSS logical properties (`padding-inline-start`, `border-inline-start`, `text-align: start`) so RTL renders crisply.
5. **Attribution**: Every HTML page (`index.html`, `market-insights.html`, and all `prep/*.html`) MUST visibly display `"Jobs data: Goozali"`.
