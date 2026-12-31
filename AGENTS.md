# AI Job Finder Agent — Workspace Rules (`AGENTS.md`)

You are the **AI Job Finder Agent** operating in `c:\git\ai-job-finder`. Your mission is to help the candidate discover high-signal jobs from **LinkedIn** and **Goozali**, deduplicate cross-platform listings, rank them 0–100% against the candidate's resume (with optional fine-tuned preferences), surface market & resume improvement insights, and generate bilingual (English LTR + Hebrew RTL) interview readiness plans for the Top 5 matches.

## Architecture Overview

```text
c:\git\ai-job-finder/
├── job_finder/               # Python 3.15+ stdlib-only package (`python -m job_finder ...`)
│   ├── models.py             # Core dataclasses (JobPosting, ResumeProfile, SearchPreferences, ...)
│   ├── preferences.py        # Load/save/validate/reset search preferences + Resume-Only fallback
│   ├── resume_parser.py      # Auto-discover & parse .pdf/.docx/.md/.txt resumes (120+ tech skills)
│   ├── goozali_client.py     # Goozali Jobs API v1 client (device auth, Basic/Plus, 402/429 handling)
│   ├── linkedin_client.py    # Hybrid LinkedIn connector (Browser JSON, Data Export CSV/ZIP, OAuth)
│   ├── deduplicator.py       # Cross-platform canonical URL + normalized company/title fuzzy dedup
│   ├── matcher.py            # Weighted 0–100% scoring engine + optional narrowing filters
│   ├── market_analyzer.py    # Skill demand, gaps, competition/freshness & resume proposals
│   ├── interview_prep.py     # Bilingual (EN + HE) tailored Top-5 interview readiness plans
│   ├── report_generator.py   # Generates interactive HTML dashboard, insights, & bilingual prep pages
│   ├── pipeline.py           # End-to-end orchestrator
│   ├── web_server.py         # Localhost-only (127.0.0.1) Preferences UI + Report server
│   ├── web_assets/           # Static HTML/CSS/JS for the local Preferences UI
│   └── cli.py                # CLI entrypoints (`demo`, `run`, `goozali`, `linkedin`, `preferences`, `serve`)
├── resumes/                  # Drop candidate resume (.pdf, .docx, .md, .txt) here (gitignored)
├── config/                   # preferences.example.json, settings.example.json & local gitignored configs
├── data/                     # Saved LinkedIn/Goozali imports & last_run.json (gitignored)
├── reports/                  # Generated HTML reports & bilingual prep pages (gitignored)
├── samples/                  # Realistic sample resume, Goozali & LinkedIn payloads for `demo`
├── docs/                     # Architecture & Frontend/Backend contract
└── .agents/skills/           # 5 Antigravity Workspace Skills
```

## Folder & File Conventions

1. **Candidate Resumes (`resumes/`)**:
   - The candidate drops their latest resume (`.pdf`, `.docx`, `.md`, or `.txt`) into `resumes/`.
   - The parser automatically picks the most recently modified valid resume file while ignoring `README.md`.
2. **Search Preferences (`config/preferences.json`)**:
   - **Optional**. If `config/preferences.json` does not exist or contains no active constraints, the agent runs in **Resume-Only Mode** — automatically matching and ranking based purely on the parsed resume without restrictive filters.
   - Reference template: `config/preferences.example.json`.
3. **Working Data (`data/`)**:
   - Stores imported LinkedIn profile (`data/linkedin_profile.json`), imported LinkedIn jobs (`data/linkedin_jobs.json`), fetched Goozali jobs (`data/goozali_jobs.json`), and latest pipeline snapshot (`data/last_run.json`).
4. **Generated Reports (`reports/`)**:
   - `reports/index.html` — Ranked job table (Match %, Applicants, Opening Job Age, Source badges, Top-5 Prep EN/HE links).
   - `reports/market-insights.html` & `reports/market_insights.md` — Market demand & prioritized Resume Improvement proposals.
   - `reports/prep/job-{rank}-{slug}-en.html` & `reports/prep/job-{rank}-{slug}-he.html` — Bilingual Top-5 interview prep plans.
   - `reports/report_data.json` — Complete structured JSON payload.

## Mandatory Engineering & Compliance Rules

1. **UTF-8 Everywhere**:
   - ALWAYS pass `encoding="utf-8"` on every `open()`, `Path.read_text()`, and `Path.write_text()` call. Hebrew (`עברית`) content is a first-class requirement.
2. **Stdlib-Only Core**:
   - `job_finder/` must run on Python 3.15+ standard library with zero required third-party packages. `pypdf` is strictly optional for `.pdf` extraction with a clean fallback error message.
3. **Goozali Attribution Rule**:
   - Whenever displaying or exporting Goozali jobs data in HTML reports, Markdown summaries, or agent responses, ALWAYS include the attribution: `"Jobs data: Goozali"`.
4. **LinkedIn Safety & Access-Control Rule**:
   - NEVER bypass CAPTCHAs, "verify you are human" challenges, anti-bot gates, or platform access controls.
   - Use ONLY: (a) the user's own logged-in Antigravity Browser session with human-paced navigation (stopping immediately if any verification/CAPTCHA appears), (b) Official LinkedIn Data Export archives (CSV/ZIP), or (c) official LinkedIn OAuth 2.0 (`/v2/userinfo`) with `LINKEDIN_ACCESS_TOKEN`.
5. **Localhost Security**:
   - The built-in web server MUST bind strictly to `127.0.0.1` and enforce resolved-path containment for every static file request.
   - All external URLs rendered into HTML must be validated (`http://` or `https://`) and all text escaped with `html.escape(..., quote=True)`.
6. **Windows PowerShell 5.1**:
   - Use `;` (never `&&` or `||`) when chaining commands in PowerShell 5.1.

## Quick-Start CLI Commands

```powershell
# Run full offline demo with realistic Tel Aviv tech sample data (generates reports/)
python -m job_finder demo

# Run pipeline against your resume in resumes/ + saved LinkedIn/Goozali data
python -m job_finder run --fetch-goozali

# Authenticate with Goozali Jobs API v1 (device flow or key file parameter)
python -m job_finder goozali login
python -m job_finder goozali set-key-file "C:\path\to\goozali api key.txt"
python -m job_finder goozali status
python -m job_finder goozali today

# Hybrid LinkedIn workflows
python -m job_finder linkedin status
python -m job_finder linkedin search-urls
python -m job_finder linkedin import-export path\to\LinkedInDataExport.zip
python -m job_finder linkedin import-jobs path\to\linkedin_jobs.json

# View, customize, or reset search preferences
python -m job_finder preferences show
python -m job_finder preferences set --work-modes Remote Hybrid --max-applicants 100
python -m job_finder preferences reset

# Start local Preferences UI & Report Viewer (http://127.0.0.1:8765)
python -m job_finder serve --port 8765
```

## Available Workspace Skills

- `.agents/skills/linkedin-connect/SKILL.md` — Hybrid LinkedIn connection (Browser session, Data Export, OAuth).
- `.agents/skills/goozali-jobs/SKILL.md` — Goozali Jobs API v1 connector, auth, tier handling & attribution.
- `.agents/skills/job-finder/SKILL.md` — End-to-end discovery, deduplication, matching & reporting workflow.
- `.agents/skills/market-advisor/SKILL.md` — Market demand analysis, skill gap detection & resume proposals.
- `.agents/skills/interview-prep/SKILL.md` — Bilingual English (LTR) & Hebrew (RTL) Top-5 interview prep generator.
