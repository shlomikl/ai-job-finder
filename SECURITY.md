# RolePulse (`rolepulse.app`) — Security Architecture & Deployment Guide

## Security Controls Built In

1. **Authentication & Sessions (PostgreSQL Only — Zero SQLite)**
   - Password hashing uses stdlib `hashlib.scrypt` (`N=16384, r=8, p=1`, random 16-byte salt per user) and constant-time `hmac.compare_digest` verification with a precomputed dummy hash to reduce user-enumeration timing signals.
   - Password policy enforces 8–128 characters, rejecting whitespace-only and common weak passwords.
   - Opaque 256-bit session tokens are stored only as SHA-256 hashes in PostgreSQL (`sessions` table). Expired sessions are purged automatically.
   - Cookies use `HttpOnly; SameSite=Lax; Path=/`, and automatically switch to the `__Host-rolepulse_session` prefix with the `Secure` flag when `JOB_FINDER_COOKIE_SECURE=1`.
   - Login, registration, and OAuth callbacks revoke any pre-existing session token before issuing a new one (prevents session fixation).
   - Brute-force & abuse protection: login rate limiting (10 attempts / 5 min per IP+email and per IP) and registration rate limiting (15 attempts / 15 min per IP), returning HTTP `429` with `Retry-After`.

2. **Social OAuth 2.0 / OpenID Connect (Google, LinkedIn, Facebook)**
   - Authorization Code flow with **PKCE (`S256`)** for Google and LinkedIn.
   - Single-use CSRF `state` token bound in constant time (`hmac.compare_digest`) to an `HttpOnly` cookie (`__Host-rolepulse_oauth_state` over HTTPS).
   - Auto-linking an OAuth login to an existing email account requires `email_verified=true` from the provider (prevents account takeover via unverified third-party emails).
   - Facebook Graph API lookups sign every request with HMAC-SHA256 `appsecret_proof`.
   - OAuth client secrets are read strictly from environment variables and never exposed to browsers or saved in `settings.json`.

3. **Web Application & API Hardening**
   - Strict security response headers: `Content-Security-Policy` (`script-src 'self'`, `frame-ancestors 'none'`, `object-src 'none'`, `form-action 'self'`, `base-uri 'self'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`, `Pragma: no-cache`, and `Strict-Transport-Security` over HTTPS.
   - Strict `Host`, `Origin`, `Referer`, and `Sec-Fetch-Site: cross-site` validation (wildcard `*` is ignored for CSRF origins).
   - SSRF protection on LLM `base_url` configuration: blocks cloud metadata endpoints (`169.254.169.254`, `metadata.google.internal`), link-local/multicast/reserved IPs, embedded credentials, and (when `JOB_FINDER_ALLOW_LOCAL_LLM_URLS=0`) plain `http://`, `localhost`, and private/CGNAT IP ranges.
   - Arbitrary file read protection: `api_key_file` is rejected over HTTP APIs (`400 Bad Request`).
   - Multi-user isolation: per-user PostgreSQL JSONB preferences/settings, isolated upload & report directories, host `resumes/` folder never read for authenticated users, host Gemini browser OAuth disabled when `auth_required=True`, and raw server filesystem paths omitted from API responses.
   - Upload validation: 1 MiB body limit for standard APIs (10 MiB only for `/api/resume/analyze`), 8 MiB raw file limit, strict extension allowlist (`.pdf`, `.docx`, `.md`, `.txt`), magic-byte checks (`%PDF-`, `PK\x03\x04`, no null bytes in text), and POSIX `0o600` permissions.
   - Slowloris protection: 30-second per-connection socket timeout and `Server: RolePulse` header (no Python version disclosure).
   - XSS protection: all HTML text escaped with `html.escape(..., quote=True)`, external URLs restricted to `http://`/`https://`, and zero `innerHTML` usage in client JS.

---

## Setting Up Social OAuth Providers (`https://rolepulse.app`)

Register these exact Authorized Redirect URIs in each provider's developer console:

| Provider | Redirect URI | Env Variables |
|---|---|---|
| **Google Cloud Console** | `https://rolepulse.app/auth/oauth/google/callback` | `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` |
| **LinkedIn Developers** (Sign In with LinkedIn using OpenID Connect) | `https://rolepulse.app/auth/oauth/linkedin/callback` | `LINKEDIN_OAUTH_CLIENT_ID`, `LINKEDIN_OAUTH_CLIENT_SECRET` |
| **Meta for Developers** (Facebook Login) | `https://rolepulse.app/auth/oauth/facebook/callback` | `FACEBOOK_OAUTH_CLIENT_ID`, `FACEBOOK_OAUTH_CLIENT_SECRET` |

---

## Production Deployment Checklist

- [ ] Generate a strong `POSTGRES_PASSWORD`: `python -c "import secrets; print(secrets.token_urlsafe(32))"`
- [ ] Point DNS `A`/`AAAA` record for `rolepulse.app` to your server and open only ports `80` and `443` (keep `5432` and `8765` closed publicly).
- [ ] Start with the HTTPS production Compose overlay:
  ```bash
  docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
  ```
- [ ] Confirm `JOB_FINDER_COOKIE_SECURE=1`, `JOB_FINDER_TRUST_PROXY=1`, `JOB_FINDER_ALLOW_LOCAL_LLM_URLS=0`, and `JOB_FINDER_AUTH_REQUIRED=1`.
- [ ] For managed external PostgreSQL, append `?sslmode=require` (or `verify-full`) to `DATABASE_URL`.
- [ ] Rotate OAuth/LLM/Goozali secrets periodically and never commit `.env`, `config/settings.json`, or `resumes/`.
- [ ] Back up the `pgdata` Docker volume regularly.

---

## Reporting a Security Vulnerability

If you discover a security vulnerability, please open a private security advisory on the repository instead of filing a public issue, and include steps to reproduce without attaching real credentials or personal data.
