#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

APP_NAME="rolepulse"
REGION="fra"
DOMAIN="rolepulse.app"
DB_NAME="rolepulse-db"
SKIP_DB=0
ADD_DOMAIN=0
ENV_FILE=".env"

usage() {
  cat <<'EOF'
RolePulse — Fly.io Deployment Helper

Usage: ./scripts/deploy_fly.sh [options]

Options:
  --app NAME         Fly.io app name (default: rolepulse)
  --region REGION    Primary Fly.io region (default: fra)
  --domain DOMAIN    Custom domain for TLS cert (default: rolepulse.app)
  --db-name NAME     Fly Postgres cluster name (default: rolepulse-db)
  --skip-db          Skip creating/attaching Fly Postgres
  --add-domain       Request TLS cert and print DNS records for --domain
  --env-file PATH    Import allowlisted secret keys from .env (default: .env)
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --app) APP_NAME="$2"; shift 2 ;;
    --region) REGION="$2"; shift 2 ;;
    --domain) DOMAIN="$2"; shift 2 ;;
    --db-name) DB_NAME="$2"; shift 2 ;;
    --skip-db) SKIP_DB=1; shift ;;
    --add-domain) ADD_DOMAIN=1; shift ;;
    --env-file) ENV_FILE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

FLY_BIN=""
for candidate in fly flyctl; do
  if command -v "$candidate" >/dev/null 2>&1; then
    FLY_BIN="$candidate"
    break
  fi
done

if [[ -z "$FLY_BIN" ]]; then
  echo "Error: flyctl is not installed. Install it with:" >&2
  echo "  curl -L https://fly.io/install.sh | sh" >&2
  echo "Then run: fly auth login" >&2
  exit 1
fi

# 1. Create app if missing
if ! "$FLY_BIN" status --app "$APP_NAME" >/dev/null 2>&1; then
  echo "Creating Fly.io app '$APP_NAME'..."
  "$FLY_BIN" apps create "$APP_NAME"
else
  echo "Fly.io app '$APP_NAME' already exists."
fi

# 2. Provision and attach PostgreSQL unless skipped
if [[ "$SKIP_DB" -eq 0 ]]; then
  if ! "$FLY_BIN" status --app "$DB_NAME" >/dev/null 2>&1; then
    echo "Creating Fly Postgres cluster '$DB_NAME' in region '$REGION'..."
    "$FLY_BIN" postgres create --name "$DB_NAME" --region "$REGION" \
      --initial-cluster-size 1 --vm-size shared-cpu-1x --volume-size 1
    "$FLY_BIN" machine list --app "$DB_NAME" --quiet 2>/dev/null | while read -r mid; do
      [[ -n "$mid" ]] && "$FLY_BIN" machine update "$mid" --app "$DB_NAME" --env FLY_SCALE_TO_ZERO="" --yes >/dev/null || true
    done
  fi
  echo "Attaching Postgres '$DB_NAME' to '$APP_NAME'..."
  "$FLY_BIN" postgres attach "$DB_NAME" --app "$APP_NAME" || true
fi

# 3. Ensure persistent volume exists
if ! "$FLY_BIN" volumes list --app "$APP_NAME" 2>/dev/null | grep -q "rolepulse_data"; then
  echo "Creating persistent volume 'rolepulse_data' (3GB) in '$REGION'..."
  "$FLY_BIN" volumes create rolepulse_data --app "$APP_NAME" --region "$REGION" --size 3 --yes
else
  echo "Persistent volume 'rolepulse_data' already exists."
fi

# 4. Import allowlisted secret keys from .env (never prints secret values)
ALLOWED_KEYS=" GOOZALI_API_KEY GEMINI_API_KEY ANTHROPIC_API_KEY OPENAI_API_KEY LLM_CUSTOM_API_KEY LLM_CUSTOM_BASE_URL LLM_PROVIDER GOOGLE_OAUTH_CLIENT_ID GOOGLE_OAUTH_CLIENT_SECRET LINKEDIN_OAUTH_CLIENT_ID LINKEDIN_OAUTH_CLIENT_SECRET FACEBOOK_OAUTH_CLIENT_ID FACEBOOK_OAUTH_CLIENT_SECRET LINKEDIN_ACCESS_TOKEN "
if [[ -n "$ENV_FILE" && -f "$ENV_FILE" ]]; then
  SECRET_ARGS=()
  SECRET_NAMES=()
  while IFS= read -r raw_line || [[ -n "$raw_line" ]]; do
    line="${raw_line%$'\r'}"
    [[ -z "$line" || "$line" == \#* || "$line" != *=* ]] && continue
    k="${line%%=*}"
    v="${line#*=}"
    k="$(echo "$k" | xargs)"
    v="${v#\"}"; v="${v%\"}"; v="${v#\'}"; v="${v%\'}"
    if [[ "$ALLOWED_KEYS" == *" $k "* && -n "$v" ]]; then
      SECRET_ARGS+=("$k=$v")
      SECRET_NAMES+=("$k")
    fi
  done < "$ENV_FILE"
  if [[ ${#SECRET_ARGS[@]} -gt 0 ]]; then
    echo "Setting Fly secrets (names only): ${SECRET_NAMES[*]}"
    "$FLY_BIN" secrets set --stage --app "$APP_NAME" "${SECRET_ARGS[@]}"
  fi
fi

# 5. Deploy RolePulse (single machine to match persistent volume)
echo "Deploying '$APP_NAME' to Fly.io..."
"$FLY_BIN" deploy --app "$APP_NAME" --remote-only --ha=false

# 6. Optionally add custom domain certificate & show DNS records
if [[ "$ADD_DOMAIN" -eq 1 && -n "$DOMAIN" ]]; then
  echo "Requesting TLS certificate for '$DOMAIN'..."
  "$FLY_BIN" certs add "$DOMAIN" --app "$APP_NAME"
  echo
  echo "=== Fly.io Public IPs (add A / AAAA records at your DNS registrar) ==="
  "$FLY_BIN" ips list --app "$APP_NAME"
  echo
  echo "=== Certificate Verification Status ==="
  "$FLY_BIN" certs show "$DOMAIN" --app "$APP_NAME"
fi

echo
echo "Done! Check live health: https://$APP_NAME.fly.dev/api/health"
echo "Jobs data: Goozali"
