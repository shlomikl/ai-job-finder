---
name: job-finder
description: Run the end-to-end AI Job Finder workflow — parse the candidate's resume from resumes/, apply optional config/preferences.json (or Resume-Only fallback), merge and deduplicate LinkedIn + Goozali jobs, rank 0-100%, generate HTML dashboard & bilingual Top-5 prep pages, and serve locally.
---

# Skill 3 & 7: End-to-End Job Finder Orchestrator (`job-finder`)

Use this skill to execute the full matching, reporting, and local serving workflow.

## Step-by-Step Workflow

### 1. Verify Resume Input (`resumes/`)
- Check `resumes/` for the candidate's latest `.docx`, `.md`, `.txt`, or `.pdf` file (ignoring `README.md`).
- If the candidate only has a `.pdf` and `pypdf` is not installed, explain they can either run `pip install pypdf` or export their resume to `.docx` / `.md` / `.txt`.
- If no resume exists yet and the user wants a preview, run `python -m job_finder demo` using `samples/sample_resume.md`.

### 2. Inspect Preferences Mode (`config/preferences.json`)
```powershell
python -m job_finder preferences show
```
- If `config/preferences.json` is absent or empty, the engine automatically operates in **Resume-Only Mode** (no hard filters; pure 0–100% scoring directly against the parsed resume).
- If the user wants narrowing filters (work modes, locations, max applicants, max job age, must-have skills, excluded companies/keywords, or custom weights), update via `python -m job_finder preferences set ...` or via the local UI at `http://127.0.0.1:8765/preferences`.

### 3. Gather Jobs from LinkedIn + Goozali
- **Goozali**: Follow `.agents/skills/goozali-jobs/SKILL.md` (`--fetch-goozali` or `data/goozali_jobs.json`).
- **LinkedIn**: Follow `.agents/skills/linkedin-connect/SKILL.md` (`data/linkedin_jobs.json` + optional `data/linkedin_profile.json`).

### 4. Execute Deduplication, Matching & Report Generation
```powershell
# Full live run (auto-discovers resume in resumes/ and uses saved data/ files)
python -m job_finder run --fetch-goozali

# Offline / saved-file run
python -m job_finder run --goozali-file data\goozali_jobs.json --linkedin-file data\linkedin_jobs.json

# Demo run with realistic Tel Aviv sample data
python -m job_finder demo
```

What the pipeline produces in `reports/`:
- `reports/index.html` — Ranked job table displaying **Match %**, **Applicants**, **Opening Job Age**, **Work Mode**, **Source badges** (`LinkedIn`, `Goozali`, `Both`), matched/missing skills, and direct links to the Top-5 **EN** & **HE** interview prep pages. Includes `"Jobs data: Goozali"` attribution.
- `reports/market-insights.html` & `reports/market_insights.md` — Market trends & prioritized Resume Improvement proposals.
- `reports/prep/job-{rank}-{slug}-en.html` & `reports/prep/job-{rank}-{slug}-he.html` — Bilingual Top-5 interview prep pages.
- `reports/report_data.json` — Structured JSON output.

### 5. Launch Local Report Viewer & Preferences UI
```powershell
python -m job_finder serve --port 8765
```
Provide the user with direct links:
- Report Dashboard: `http://127.0.0.1:8765/`
- Market Insights: `http://127.0.0.1:8765/market-insights.html`
- Preferences Editor: `http://127.0.0.1:8765/preferences`
