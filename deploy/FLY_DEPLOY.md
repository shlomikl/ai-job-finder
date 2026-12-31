# Deploying RolePulse (`https://rolepulse.app`) on Fly.io

This repository includes a ready-to-deploy Fly.io blueprint:
- [`fly.toml`](../fly.toml) — App config, Frankfurt (`fra`) region, PostgreSQL schema init release command, HTTPS enforcement, `/api/health` check, and 3GB persistent volume (`rolepulse_data`).
- [`scripts/deploy_fly.ps1`](../scripts/deploy_fly.ps1) — One-command deploy script for Windows PowerShell.
- [`scripts/deploy_fly.sh`](../scripts/deploy_fly.sh) — One-command deploy script for Linux/macOS.
- [`.github/workflows/fly-deploy.yml`](../.github/workflows/fly-deploy.yml) — Optional GitHub Actions auto-deploy on push to `main`.

> **Attribution:** `Jobs data: Goozali`

---

## 1. Install `flyctl` and Sign In

**Windows (PowerShell):**
```powershell
pwsh -Command "iwr https://fly.io/install.ps1 -useb | iex"
fly auth login
```

**Linux / macOS:**
```bash
curl -L https://fly.io/install.sh | sh
fly auth login
```

---

## 2. One-Command Deployment

From the repository root:

**Windows:**
```powershell
.\scripts\deploy_fly.ps1 -AddDomain
```

**Linux / macOS:**
```bash
chmod +x scripts/deploy_fly.sh
./scripts/deploy_fly.sh --add-domain
```

The script automatically:
1. Creates the Fly app (`rolepulse`) if missing.
2. Provisions & attaches a **Fly Postgres** cluster (`rolepulse-db` in `fra`) and sets the `DATABASE_URL` secret.
3. Creates the 3GB persistent volume (`rolepulse_data`) mounted at `/app/storage`.
4. Imports allowlisted API/OAuth keys from your local `.env` as encrypted Fly secrets (without printing values).
5. Deploys via `fly deploy --remote-only --ha=false` (running `ai-job-finder db init` automatically via `release_command`).
6. Requests a TLS certificate for `rolepulse.app` and prints the DNS records to configure.

> **Cost note:** Running 1 always-on `shared-cpu-1x` (`512MB`) app Machine (to keep the hourly job refresh scheduler active) + 1 small Fly Postgres cluster + a 3GB persistent volume is low-cost (~$5–$10/month depending on Fly.io's current pricing).

---

## 3. Manual Step-by-Step Deployment

```bash
# 1. Create app & Postgres
fly apps create rolepulse
fly postgres create --name rolepulse-db --region fra --initial-cluster-size 1 --vm-size shared-cpu-1x --volume-size 1
fly postgres attach rolepulse-db --app rolepulse

# 2. Create persistent volume for data, reports, config & uploads
fly volumes create rolepulse_data --app rolepulse --region fra --size 3 --yes

# 3. Set secrets (add only the providers you use)
fly secrets set --app rolepulse \
  GOOZALI_API_KEY="your_goozali_key" \
  ANTHROPIC_API_KEY="your_claude_key" \
  OPENAI_API_KEY="your_openai_key" \
  GOOGLE_OAUTH_CLIENT_ID="..." GOOGLE_OAUTH_CLIENT_SECRET="..." \
  LINKEDIN_OAUTH_CLIENT_ID="..." LINKEDIN_OAUTH_CLIENT_SECRET="..." \
  FACEBOOK_OAUTH_CLIENT_ID="..." FACEBOOK_OAUTH_CLIENT_SECRET="..."

# 4. Deploy (runs `ai-job-finder db init` before swapping in the new machine)
fly deploy --remote-only --ha=false
```

---

## 4. Connect Custom Domain `rolepulse.app`

1. Register `rolepulse.app` (Cloudflare, Namecheap, Porkbun, etc.).
2. Add the certificate and fetch your Fly IPv4/IPv6 addresses:
   ```bash
   fly certs add rolepulse.app --app rolepulse
   fly ips list --app rolepulse
   ```
3. At your DNS registrar, create:
   - `A` record for `@` → Fly **IPv4** address
   - `AAAA` record for `@` → Fly **IPv6** address
   - Optional `CNAME` for `www` → `rolepulse.fly.dev`
4. Verify certificate issuance:
   ```bash
   fly certs show rolepulse.app --app rolepulse
   ```

Once issued, visit **https://rolepulse.app/** and verify `https://rolepulse.app/api/health`.

---

## 5. Optional: Auto-Deploy From GitHub Actions

1. Create a deploy token:
   ```bash
   fly tokens create deploy --app rolepulse -x 999999h
   ```
2. Add it as a GitHub repository secret named `FLY_API_TOKEN` under **Settings → Secrets and variables → Actions**.
3. Every push to `main` will run all unit tests and automatically deploy to Fly.io (if `FLY_API_TOKEN` is unset, the workflow runs tests only and skips deploy cleanly).

---

## Useful Operations

```bash
fly logs --app rolepulse
fly status --app rolepulse
fly ssh console --app rolepulse -C "ai-job-finder db status"
fly ssh console --app rolepulse -C "ai-job-finder users list"
fly ssh console --app rolepulse -C "ai-job-finder refresh"
```
