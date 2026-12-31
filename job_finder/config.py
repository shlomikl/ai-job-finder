"""Centralized runtime configuration, stdlib .env loader, and structured logging setup."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APP_NAME = "RolePulse"
APP_DEFAULT_DOMAIN = "rolepulse.app"
APP_TAGLINE = "AI Job Matching, Hourly Sync & Bilingual Interview Prep"

DEFAULT_SETTINGS_PATH = Path("config") / "settings.json"
DEFAULT_PREFERENCES_PATH = Path("config") / "preferences.json"
DEFAULT_ENV_PATH = Path(".env")
DEFAULT_DATA_DIR = Path("data")
DEFAULT_REPORTS_DIR = Path("reports")


def load_dotenv(env_path: str | Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load simple KEY=VALUE entries from a .env file without overriding existing env vars."""
    path = Path(env_path)
    loaded: dict[str, str] = {}
    if not path.exists() or not path.is_file():
        return loaded
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return loaded

    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[7:].strip()
        if "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        if key not in os.environ:
            os.environ[key] = val
            loaded[key] = val
    return loaded


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or raw.strip() == "":
        return default
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return default


def _parse_int(raw: Any, default: int, *, min_value: int = 0, max_value: int | None = None) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        num = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    if num < min_value:
        return min_value
    if max_value is not None and num > max_value:
        return max_value
    return num


def _load_settings_json(settings_path: Path) -> dict[str, Any]:
    if not settings_path.exists() or not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


@dataclass
class AppConfig:
    """Validated runtime configuration for CLI, HTTP server, and refresh scheduler."""

    host: str = "127.0.0.1"
    allow_remote_bind: bool = False
    port: int = 8765
    reports_dir: Path = DEFAULT_REPORTS_DIR
    data_dir: Path = DEFAULT_DATA_DIR
    preferences_path: Path = DEFAULT_PREFERENCES_PATH
    settings_path: Path = DEFAULT_SETTINGS_PATH
    refresh_enabled: bool = True
    refresh_interval_seconds: int = 3600
    goozali_min_interval_minutes: int = 0
    career_workers: int = 16
    career_max_per_company: int = 50
    top_prep: int = 5
    log_level: str = "INFO"
    auth_required: bool = True
    allow_registration: bool = True
    session_ttl_hours: int = 168
    cookie_secure: bool = False
    database_url: str = ""
    app_name: str = APP_NAME
    app_domain: str = APP_DEFAULT_DOMAIN
    public_base_url: str = ""
    trust_proxy: bool = False
    allow_local_llm_urls: bool = True
    google_client_id: str = ""
    google_client_secret: str = ""
    linkedin_client_id: str = ""
    linkedin_client_secret: str = ""
    facebook_client_id: str = ""
    facebook_client_secret: str = ""


def load_app_config(
    *,
    settings_path: str | Path | None = None,
    env_path: str | Path | None = None,
) -> AppConfig:
    """Load AppConfig from optional .env file, environment variables, and config/settings.json."""
    if env_path is not None:
        load_dotenv(env_path)

    s_path = Path(settings_path or os.environ.get("JOB_FINDER_SETTINGS_PATH") or DEFAULT_SETTINGS_PATH)
    settings = _load_settings_json(s_path)

    allow_remote = _parse_bool(os.environ.get("JOB_FINDER_ALLOW_REMOTE_BIND"), False)
    raw_host = (os.environ.get("JOB_FINDER_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    if raw_host not in {"127.0.0.1", "localhost", "::1"} and not allow_remote:
        raw_host = "127.0.0.1"

    port = _parse_int(os.environ.get("JOB_FINDER_PORT"), 8765, min_value=0, max_value=65535)
    reports_dir = Path(os.environ.get("JOB_FINDER_REPORTS_DIR") or DEFAULT_REPORTS_DIR)
    data_dir = Path(os.environ.get("JOB_FINDER_DATA_DIR") or DEFAULT_DATA_DIR)
    preferences_path = Path(os.environ.get("JOB_FINDER_PREFERENCES_PATH") or DEFAULT_PREFERENCES_PATH)

    refresh_enabled = _parse_bool(os.environ.get("JOB_FINDER_REFRESH_ENABLED"), True)
    settings_interval = settings.get("refresh_interval_seconds")
    default_interval = _parse_int(settings_interval, 3600, min_value=0)
    refresh_interval_seconds = _parse_int(
        os.environ.get("JOB_FINDER_REFRESH_INTERVAL"),
        default_interval,
        min_value=0,
    )
    if not refresh_enabled:
        refresh_interval_seconds = 0

    settings_gz_min = settings.get("goozali_min_interval_minutes")
    default_gz_min = _parse_int(settings_gz_min, 0, min_value=0)
    goozali_min_interval_minutes = _parse_int(
        os.environ.get("JOB_FINDER_GOOZALI_MIN_INTERVAL_MIN"),
        default_gz_min,
        min_value=0,
    )

    career_workers = _parse_int(os.environ.get("JOB_FINDER_CAREER_WORKERS"), 16, min_value=1, max_value=64)
    career_max_per_company = _parse_int(
        os.environ.get("JOB_FINDER_CAREER_MAX_PER_COMPANY"),
        50,
        min_value=1,
        max_value=500,
    )
    top_prep = _parse_int(os.environ.get("JOB_FINDER_TOP_PREP"), 5, min_value=0, max_value=50)
    log_level = (os.environ.get("JOB_FINDER_LOG_LEVEL") or "INFO").strip().upper() or "INFO"
    auth_required = _parse_bool(os.environ.get("JOB_FINDER_AUTH_REQUIRED"), True)
    allow_registration = _parse_bool(os.environ.get("JOB_FINDER_ALLOW_REGISTRATION"), True)
    session_ttl_hours = _parse_int(os.environ.get("JOB_FINDER_SESSION_TTL_HOURS"), 168, min_value=1, max_value=8760)
    cookie_secure = _parse_bool(os.environ.get("JOB_FINDER_COOKIE_SECURE"), False)
    database_url = (
        os.environ.get("DATABASE_URL")
        or os.environ.get("JOB_FINDER_DATABASE_URL")
        or str(settings.get("database_url") or "")
    ).strip()
    app_name = (os.environ.get("APP_NAME") or APP_NAME).strip() or APP_NAME
    app_domain = (os.environ.get("APP_DOMAIN") or APP_DEFAULT_DOMAIN).strip().lower() or APP_DEFAULT_DOMAIN
    public_base_url = (os.environ.get("APP_PUBLIC_URL") or "").strip().rstrip("/")
    trust_proxy = _parse_bool(os.environ.get("JOB_FINDER_TRUST_PROXY"), False)
    allow_local_llm_urls = _parse_bool(
        os.environ.get("JOB_FINDER_ALLOW_LOCAL_LLM_URLS"),
        default=(not auth_required),
    )
    google_client_id = (os.environ.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    google_client_secret = (os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
    linkedin_client_id = (os.environ.get("LINKEDIN_OAUTH_CLIENT_ID") or "").strip()
    linkedin_client_secret = (os.environ.get("LINKEDIN_OAUTH_CLIENT_SECRET") or "").strip()
    facebook_client_id = (os.environ.get("FACEBOOK_OAUTH_CLIENT_ID") or "").strip()
    facebook_client_secret = (os.environ.get("FACEBOOK_OAUTH_CLIENT_SECRET") or "").strip()

    return AppConfig(
        host=raw_host,
        allow_remote_bind=allow_remote,
        port=port,
        reports_dir=reports_dir,
        data_dir=data_dir,
        preferences_path=preferences_path,
        settings_path=s_path,
        refresh_enabled=refresh_enabled,
        refresh_interval_seconds=refresh_interval_seconds,
        goozali_min_interval_minutes=goozali_min_interval_minutes,
        career_workers=career_workers,
        career_max_per_company=career_max_per_company,
        top_prep=top_prep,
        log_level=log_level,
        auth_required=auth_required,
        allow_registration=allow_registration,
        session_ttl_hours=session_ttl_hours,
        cookie_secure=cookie_secure,
        database_url=database_url,
        app_name=app_name,
        app_domain=app_domain,
        public_base_url=public_base_url,
        trust_proxy=trust_proxy,
        allow_local_llm_urls=allow_local_llm_urls,
        google_client_id=google_client_id,
        google_client_secret=google_client_secret,
        linkedin_client_id=linkedin_client_id,
        linkedin_client_secret=linkedin_client_secret,
        facebook_client_id=facebook_client_id,
        facebook_client_secret=facebook_client_secret,
    )


def configure_logging(level: str = "INFO") -> logging.Logger:
    """Configure concise UTF-8 friendly logging for job_finder."""
    logger = logging.getLogger("job_finder")
    numeric = getattr(logging, (level or "INFO").upper(), logging.INFO)
    logger.setLevel(numeric)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
        )
        logger.addHandler(handler)
    return logger
