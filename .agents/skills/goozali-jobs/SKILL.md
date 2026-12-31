---
name: goozali-jobs
description: Authenticate and fetch Israeli and global tech jobs via Goozali Jobs API v1 (https://goozali.com/api/v1), handling Basic vs Plus tier limits, 402/429 responses, filter encoding, and mandatory "Jobs data: Goozali" attribution.
---

# Skill 2: Goozali Jobs API v1 Connector (`goozali-jobs`)

Use this skill to authenticate with Goozali, inspect quota/tier limits, and fetch structured job listings from **Goozali Jobs API v1** (`https://goozali.com/api/v1`).

## Mandatory Attribution Rule

Whenever Goozali job data is displayed in HTML reports, Markdown summaries, or chat responses, you MUST include:

> `Jobs data: Goozali`

## Authentication & Key Resolution

API keys are resolved in strict precedence order:
1. Environment variable: `GOOZALI_API_KEY` (overrides all files)
2. Explicit `api_key_file` argument (when passed programmatically)
3. Environment variable: `GOOZALI_API_KEY_FILE` (path to a plain-text, `KEY=VALUE`, or JSON key file)
4. Workspace config parameter: `goozali_api_key_file` in `config/settings.json` (gitignored; template in `config/settings.example.json`)
5. Local credentials file: `~/.config/goozali/credentials.json`

Configure a key file path cleanly via CLI (never hardcode raw keys in source code):

```powershell
python -m job_finder goozali set-key-file "C:\path\to\goozali api key.txt"
```

### Interactive Device Login Flow

```powershell
# Interactive login (opens browser, polls until approved, writes ~/.config/goozali/credentials.json)
python -m job_finder goozali login

# Headless / two-step device login
python -m job_finder goozali login --start --no-browser
python -m job_finder goozali login --finish

# Print the issued API key instead of saving to disk
python -m job_finder goozali login --print-key --name "ai-job-finder-dev"
```

## Tier Rules & Rate Limits

| Tier | Daily Calls | Monthly Active Days | Rate Limit | Allowed Endpoints |
|---|---|---|---|---|
| **Basic** | 20 calls/day | 14 days/month | 3 requests/min | `/api/v1/usage`, `/api/v1/jobs/today`, `/api/v1/jobs/{id}` |
| **Plus** | 500 calls/day | Unlimited | 60 requests/min | All Basic + `/api/v1/jobs` with full filtering & pagination |

### Error & Header Handling Built Into `job_finder/goozali_client.py`

- **HTTP `402` (`plus_required`)**: When `fetch_jobs()` queries `/api/v1/jobs` on a Basic plan, the client automatically falls back to `/api/v1/jobs/today` and reports the fallback cleanly.
- **HTTP `429` (Rate limit / daily quota exceeded)**: Raises `GoozaliAPIError` with `retry_after` seconds and surfaces `X-Goozali-Calls-Today`, `X-Goozali-Daily-Limit`, `X-Goozali-Days-This-Month`, `X-Goozali-Days-A-Month`, and `X-RateLimit-Remaining`.
- **Query Encoding**:
  - Multi-value params (`field`, `seniority`, `location`, `mode`, `tech`, `region`, `fundingStage`, `companySize`, `language`, `education`, `freshness`) are repeated via `urlencode(..., doseq=True)`.
  - `roleSlugs` is comma-separated.
  - **NEVER** send `sort` alongside `search`.

## CLI Commands

```powershell
# Check API key source, tier, and remaining quota
python -m job_finder goozali status

# Fetch today's jobs with optional filters
python -m job_finder goozali today --mode Hybrid Remote --seniority Senior --page 1

# Fetch jobs using current resume + preferences and save to data/goozali_jobs.json
python -m job_finder goozali fetch --max-pages 2 --out data/goozali_jobs.json
```
