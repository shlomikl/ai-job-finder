# RolePulse (`rolepulse.app`)

A production-ready, security-hardened job discovery, cross-platform deduplication, matching, market intelligence, and bilingual (English + Hebrew) interview preparation platform powered by **Goozali Jobs API v1**, **Company Career Pages**, and **Hybrid LinkedIn** integration.

> **Official Website:** `https://rolepulse.app` &middot; **Attribution:** `Jobs data: Goozali` &middot; **Security Guide:** [SECURITY.md](SECURITY.md)

---

## Key Capabilities

1. **Multi-User Secure Login, Social SSO & Per-User Isolation (PostgreSQL — zero SQLite)**:
   - Sign in or register via **Email + Password**, **Google**, **LinkedIn**, or **Facebook** (OAuth 2.0 / OIDC with PKCE `S256`, CSRF state cookie binding, and Meta `appsecret_proof`).
   - `scrypt` password hashing, SHA-256 hashed server-side sessions (`__Host-rolepulse_session`, `HttpOnly; SameSite=Lax; Secure`), login & registration rate limiting (`429` + `Retry-After`), CSP/HSTS/COOP/CORP headers, and SSRF protection.
   - Each user gets isolated preferences, LLM settings, uploaded resumes, generated reports, and **Applied** job tracking stored in **PostgreSQL** (`users`, `oauth_identities`, `sessions`, `user_preferences`, `user_settings`, `applied_jobs`).
   - Supports `psycopg` (v3), `psycopg2`, or `pg8000` (installed via optional `.[postgres]` or `.[all]` extra). Pass `--no-auth` for quick single-user local sessions without a database.
2. **Multi-LLM Support (Gemini, Claude, OpenAI GPT & Custom)**:
   - **Google Gemini** (Google Browser OAuth via Antigravity CLI — no API key needed — or optional API key).
   - **Anthropic Claude** (`ANTHROPIC_API_KEY`, e.g. `claude-sonnet-4-20250514`, `claude-opus-4-20250514`, `claude-3-5-haiku-latest`).
   - **OpenAI GPT** (`OPENAI_API_KEY`, e.g. `gpt-4o`, `gpt-4o-mini`, `gpt-4.1`, `o3-mini`).
   - **OpenAI-Compatible** endpoints (Ollama, OpenRouter, vLLM, or custom proxies via `LLM_CUSTOM_BASE_URL`).
   - Switch providers live in the web UI or via `python -m job_finder llm set --provider ...`.
3. **Hourly Job Refresh & Live Sync Bar**:
   - Built-in background scheduler runs **every hour** (`--refresh-interval 3600`) when the server is running.
   - **Quota-aware for Goozali**: automatically enforces a 2-hour cooldown & daily quota guard on Goozali Basic (20 calls/day), and hourly fetches on Plus.
   - Re-scrapes enriched Israeli High-Tech **Company Career Pages** (Greenhouse, Comeet, Ashby, Lever, SmartRecruiters, Workday, JSON-LD, HTML links) and merges your latest imported **LinkedIn** snapshot.
   - Shows live sync status, next hourly run time, **Refresh Jobs Now** button, and a non-disruptive reload prompt in the dashboard whenever new jobs arrive.
   - Also supports standalone CLI refreshes (`python -m job_finder refresh`) and optional **Windows Task Scheduler** (`scripts/install_hourly_task.ps1`).
4. **Zero-Config Resume Parsing (`resumes/` or Manual Upload)**:
   - Supports `.pdf` (optional `pypdf`), `.docx`, `.md`, and `.txt`.
   - Extracts 120+ normalized tech/data/AI skills, seniority, years of experience, domains, and ATS structure signals — enriched with your chosen LLM.
5. **Cross-Platform Deduplication & 0–100% Match Scoring**:
   - Merges duplicate postings across LinkedIn, Goozali, and Company Career Pages, preserving applicant counts, job age, work mode, and tech stack.
   - Interactive UI filters (Search, Source, Work Mode, Location, Seniority, Field, AI-only, Managerial-only, Excluded keywords, Min Match %, Max Age, and server-synced **Applied** status tracking).
6. **Market Insights & Bilingual (EN/HE) Interview Prep**:
   - Prioritized resume improvement proposals & skill gap charts (`reports/market-insights.html`).
   - Tailored **English (LTR)** and **Hebrew (RTL — עברית)** interview readiness plans generated for the Top 5 matches or on demand for any job.

---

## Requirements

- **Python 3.11+** (core runs on standard library).
- Optional extras:
  - PDF parsing: `pip install -e ".[pdf]"`
  - PostgreSQL auth/multi-user: `pip install -e ".[postgres]"`
  - Both: `pip install -e ".[all]"`

---

## Quick Start (Easy Execution)

### Option A: Linux / macOS (`start.sh`)

```bash
chmod +x start.sh
cp .env.example .env
# Set DATABASE_URL in .env (or pass --no-auth for single-user local mode)

# Start with PostgreSQL schema init + optional dependencies installed
./start.sh --install-deps --init-db

# Or quick single-user local mode (no database required)
./start.sh --no-auth --refresh-on-start
```

### Option B: Windows One-Click Launcher (`start.ps1` / `start.bat`)

```powershell
# Double-click start.bat or run:
.\start.ps1

# Install optional PDF + PostgreSQL extras and refresh on startup:
.\start.ps1 -InstallPdf -InstallPostgres -RefreshOnStart

# Quick single-user local mode (no database required):
.\start.ps1 -NoAuth
```

Then open `http://127.0.0.1:8765/`.

### Option C: Docker Compose Deployment (PostgreSQL 16 + Production HTTPS)

```bash
cp .env.example .env
# Generate a strong POSTGRES_PASSWORD:
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
# Edit .env with POSTGRES_PASSWORD, OAuth credentials (optional), and Goozali / LLM keys

# Local / staging (binds to 127.0.0.1:8765)
docker compose up -d --build

# Production with automatic Let's Encrypt HTTPS via Caddy (https://rolepulse.app)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

Docker Compose automatically starts a healthy `postgres:16-alpine` service on an isolated internal network (`rolepulse_net`) with persistent volume `pgdata`, initializes all 6 PostgreSQL tables on boot, enforces container hardening (`no-new-privileges`, `cap_drop: [ALL]`), enables multi-user login (`JOB_FINDER_AUTH_REQUIRED=1`), and runs hourly job refreshes. See [SECURITY.md](SECURITY.md) for Google/LinkedIn/Facebook OAuth redirect URIs and the production checklist.

### Option D: Fly.io Cloud Deployment (`fly.toml` → `https://rolepulse.app`)

```powershell
# Windows PowerShell
.\scripts\deploy_fly.ps1 -AddDomain
```

```bash
# Linux / macOS
./scripts/deploy_fly.sh --add-domain
```

Provisions a Fly Postgres database, persistent volume (`rolepulse_data`), automatic HTTPS, hourly refresh scheduler, and optional GitHub Actions auto-deploy via [`.github/workflows/fly-deploy.yml`](.github/workflows/fly-deploy.yml). Full instructions: [deploy/FLY_DEPLOY.md](deploy/FLY_DEPLOY.md).

---

## Configuration (`.env` & `config/settings.json`)

Copy [`.env.example`](.env.example) to `.env` (gitignored) or configure keys in the UI (`http://127.0.0.1:8765/`). Environment variables take precedence over `config/settings.json`.

### Key Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | — | PostgreSQL connection URL (`postgresql://user:pass@host:5432/dbname`) |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | `ai_job_finder` / `aijf` / — | Used by `docker-compose.yml` Postgres 16 container |
| `JOB_FINDER_AUTH_REQUIRED` | `1` | `1` requires login (multi-user); `0` disables auth |
| `JOB_FINDER_ALLOW_REGISTRATION` | `1` | Allow self-service signup on `/login` |
| `JOB_FINDER_SESSION_TTL_HOURS` | `168` | Session cookie lifetime (hours) |
| `JOB_FINDER_COOKIE_SECURE` | `0` | Set `1` behind HTTPS reverse proxy |
| `GOOZALI_API_KEY` / `GOOZALI_API_KEY_FILE` | — | Goozali Jobs API v1 authentication |
| `LLM_PROVIDER` | `gemini` | `gemini` \| `claude` \| `openai` \| `openai_compatible` |
| `GEMINI_MODEL` / `GEMINI_API_KEY` | `gemini-4-hydrogen-medium` | Google Gemini (or use Browser OAuth in UI) |
| `ANTHROPIC_API_KEY` / `ANTHROPIC_MODEL` | `claude-sonnet-4-20250514` | Anthropic Claude |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | `gpt-4o` | OpenAI GPT |
| `LLM_CUSTOM_BASE_URL` / `LLM_CUSTOM_MODEL` | — | Ollama, OpenRouter, vLLM, or custom OpenAI-compatible endpoint |
| `JOB_FINDER_HOST` | `127.0.0.1` | Server bind host (`0.0.0.0` requires `JOB_FINDER_ALLOW_REMOTE_BIND=1`) |
| `JOB_FINDER_PORT` | `8765` | Server port |
| `JOB_FINDER_REFRESH_INTERVAL` | `3600` | Auto-refresh interval in seconds (`0` disables) |
| `JOB_FINDER_GOOZALI_MIN_INTERVAL_MIN` | `0` (auto) | Cooldown between Goozali fetches (`120`m Basic / `60`m Plus) |

---

## Common Commands

```powershell
# PostgreSQL database setup & health check
python -m job_finder db init
python -m job_finder db status

# Multi-user account management (PostgreSQL)
python -m job_finder users create --email you@example.com --name "Your Name"
python -m job_finder users list
python -m job_finder users reset-password --email you@example.com

# Switch LLM provider from CLI
python -m job_finder llm status
python -m job_finder llm set --provider claude --model claude-sonnet-4-20250514
python -m job_finder llm set --provider openai --model gpt-4o
python -m job_finder llm set --provider openai_compatible --base-url http://127.0.0.1:11434/v1 --model llama3.1

# Manually refresh all job sources (quota-aware for Goozali)
python -m job_finder refresh
python -m job_finder refresh --force-goozali
python -m job_finder refresh --skip-careers --json

# Install optional Windows Task Scheduler job (runs hourly even when server is closed)
.\scripts\install_hourly_task.ps1
.\scripts\install_hourly_task.ps1 -Uninstall

# Goozali Jobs API v1
python -m job_finder goozali set-key-file "C:\path\to\goozali api key.txt"
python -m job_finder goozali login
python -m job_finder goozali status

# Hybrid LinkedIn (policy-safe: browser export / data export / OAuth)
python -m job_finder linkedin status
python -m job_finder linkedin search-urls
python -m job_finder linkedin import-export C:\path\to\Basic_LinkedInDataExport.zip
python -m job_finder linkedin import-jobs C:\path\to\linkedin_jobs.json

# Preferences (optional; Resume-Only Mode when absent)
python -m job_finder preferences show
python -m job_finder preferences set --work-modes Hybrid Remote
python -m job_finder preferences reset

# Run full unit test suite
python -m unittest discover -s tests -v
```

---

## API Endpoints

| Method & Route | Purpose |
|---|---|
| `GET /api/health` | Health check (`status`, `version`, `uptime_seconds`, `auth_required`, `database`, `refresh`) |
| `GET /login`, `GET /register` | Sign In / Create Account HTML UI |
| `GET /api/auth/me` | Current authenticated session status |
| `POST /api/auth/register` | Create user account & set `HttpOnly` session cookie |
| `POST /api/auth/login` | Sign in with rate-limited `scrypt` check & set session cookie |
| `POST /api/auth/logout` | Revoke session & clear cookie |
| `GET/POST/PUT/DELETE /api/applied` | Per-user Applied job tracking persisted in PostgreSQL |
| `GET /api/status` | Combined user, resume, preferences, Goozali, LinkedIn, LLM & refresh status |
| `GET /api/refresh/status` | Refresh scheduler state, Goozali quota info & latest report timestamp |
| `POST /api/refresh` | Trigger background job refresh (`{"force_goozali": false, "include_careers": true}`) |
| `GET /api/llm/status` | Multi-LLM provider status (masked keys only) |
| `POST /api/llm/config` | Switch provider or save API key / model / base URL (per user) |
| `POST /api/resume/analyze` | Analyze uploaded resume with active LLM & rebuild matches (per user) |
| `POST /api/prep/generate` | Generate bilingual EN/HE interview prep on demand (per user) |
| `GET/POST/DELETE /api/preferences` | Read, update, or reset search preferences (per user, synced to PostgreSQL) |

---

## Privacy, Security & Attribution

- Personal resumes (`resumes/*`), credentials (`config/settings.json`, `.env`), preferences (`config/preferences.json`), fetched data (`data/`), and generated reports (`reports/`) are gitignored.
- No CAPTCHA solving, credential scraping, or anti-bot bypassing is ever performed.
- Server binds strictly to `127.0.0.1` by default, enforces path containment, Host/Origin checks, `html.escape(..., quote=True)`, and `http(s)://` URL validation.
- **Jobs data: Goozali**
