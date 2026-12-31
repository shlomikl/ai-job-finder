---
name: linkedin-connect
description: Connect to LinkedIn safely via a hybrid workflow (logged-in Antigravity Browser session for jobs, applicant counts, and opening age; Official LinkedIn Data Export CSV/ZIP import; or optional OAuth 2.0 /v2/userinfo) without ever bypassing CAPTCHAs or anti-bot gates.
---

# Skill 1: Hybrid LinkedIn Connection (`linkedin-connect`)

Use this skill whenever the user wants to gather LinkedIn profile signals or LinkedIn job postings (including **applicant count** and **opening job age**) for the AI Job Finder pipeline.

## Safety & Compliance Boundaries (MANDATORY)

- **NEVER** bypass CAPTCHAs, "verify you are human" screens, security challenges, login walls, or anti-bot gates.
- **NEVER** use headless credential scraping or unauthorized private APIs.
- If LinkedIn prompts for login, 2FA, email verification, or a security challenge in the browser, **STOP immediately** and ask the user to complete it directly in their visible browser window.

## Supported Hybrid Modes

### Mode A: Logged-In Antigravity Browser Session (Jobs + Applicant Count + Job Age)

1. Generate tailored LinkedIn search URLs from the candidate's resume and preferences:
   ```powershell
   python -m job_finder linkedin search-urls
   ```
2. Open the generated `https://www.linkedin.com/jobs/search/?keywords=...&location=...` URLs in the user's already-logged-in browser session at a normal human pace.
3. For each relevant job posting visible in the UI, capture a clean JSON array containing:
   - `id` (LinkedIn job ID if present in URL)
   - `title`, `company`, `company_url`, `location`, `work_mode`
   - `job_url` and external `apply_url` (if shown)
   - `applicants_text` (exact text, e.g., `"47 applicants"`, `"Over 200 applicants"`, `"Be among the first 25 applicants"`)
   - `posted_text` (exact text, e.g., `"2 days ago"`, `"5 hours ago"`, `"Reposted 4 days ago"`, `"Today"`)
   - `description` (job description text)
4. Save the JSON to a file and import/normalize it into `data/linkedin_jobs.json`:
   ```powershell
   python -m job_finder linkedin import-jobs path\to\captured_linkedin_jobs.json
   ```

### Mode B: Official LinkedIn Data Export (Profile Enrichment)

The candidate can request their official data archive from LinkedIn (**Settings & Privacy → Data privacy → Get a copy of your data**). Import either the downloaded `.zip` archive or an extracted folder containing `Profile.csv`, `Skills.csv`, `Positions.csv`, and `Education.csv`:

```powershell
python -m job_finder linkedin import-export path\to\Basic_LinkedInDataExport.zip
```

Or import a custom JSON profile file:

```powershell
python -m job_finder linkedin import-profile path\to\linkedin_profile.json
```

This writes a normalized profile to `data/linkedin_profile.json` that automatically enriches the resume parser during `python -m job_finder run`.

### Mode C: Optional Official LinkedIn OAuth 2.0 (`/v2/userinfo`)

If the user provides an official OAuth 2.0 access token with `openid profile email` scope via environment variable:

```powershell
$env:LINKEDIN_ACCESS_TOKEN = "your_oauth_token"
python -m job_finder linkedin status
```

## Verification & Status Commands

```powershell
# Inspect OAuth token presence, saved profile, and saved jobs count
python -m job_finder linkedin status

# Generate search URLs from resumes/ + config/preferences.json
python -m job_finder linkedin search-urls
```
