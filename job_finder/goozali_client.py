"""Goozali Jobs API v1 client, device auth flow, quota tracking, and job normalizer."""

from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from job_finder.models import JobPosting, ResumeProfile, SearchPreferences
from job_finder.resume_parser import extract_skills_from_text, normalize_skill_name

DEFAULT_GOOZALI_API_BASE = "https://goozali.com"
DEFAULT_SETTINGS_PATH = Path("config") / "settings.json"
GOOZALI_CREDENTIALS_PATH = Path.home() / ".config" / "goozali" / "credentials.json"
GOOZALI_PENDING_LOGIN_PATH = Path.home() / ".config" / "goozali" / "pending_login.json"

MULTI_VALUE_PARAMS = {
    "field",
    "seniority",
    "location",
    "mode",
    "tech",
    "region",
    "fundingStage",
    "companySize",
    "language",
    "education",
    "freshness",
}

TRACKED_RESPONSE_HEADERS = (
    "X-Goozali-Plan",
    "X-Goozali-Calls-Today",
    "X-Goozali-Daily-Limit",
    "X-Goozali-Days-This-Month",
    "X-Goozali-Days-A-Month",
    "X-RateLimit-Remaining",
)


def _validate_http_url(url: str, label: str = "URL") -> str:
    """Ensure a URL uses http or https with a non-empty network location."""
    cleaned = (url or "").strip()
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsafe or invalid {label}: {cleaned!r} (expected http:// or https:// URL).")
    return cleaned


class GoozaliAPIError(Exception):
    """Structured error raised for Goozali Jobs API v1 non-2xx responses."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        retry_after: int | None = None,
        quota_headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.retry_after = retry_after
        self.quota_headers = dict(quota_headers) if quota_headers else {}
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        parts = [f"Goozali API HTTP {self.status_code} ({self.error_code}): {self.message}"]
        if self.retry_after is not None:
            parts.append(f"retry_after={self.retry_after}s")
        if self.quota_headers:
            quota_str = ", ".join(f"{k}={v}" for k, v in self.quota_headers.items())
            parts.append(f"quota=[{quota_str}]")
        return " | ".join(parts)

    def __str__(self) -> str:
        return self._format_message()


def _resolve_default_settings_path() -> Path:
    """Resolve config/settings.json from CWD or fall back to repo root."""
    if DEFAULT_SETTINGS_PATH.exists():
        return DEFAULT_SETTINGS_PATH
    repo_candidate = Path(__file__).resolve().parent.parent / "config" / "settings.json"
    if repo_candidate.exists():
        return repo_candidate
    return DEFAULT_SETTINGS_PATH


def load_goozali_settings(settings_path: Path | None = None) -> dict[str, Any]:
    """Load Goozali configuration parameters from config/settings.json."""
    path = Path(settings_path) if settings_path is not None else _resolve_default_settings_path()
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_goozali_settings(
    settings: dict[str, Any],
    settings_path: Path | None = None,
) -> Path:
    """Persist Goozali configuration parameters to config/settings.json."""
    path = Path(settings_path) if settings_path is not None else DEFAULT_SETTINGS_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = load_goozali_settings(path)
    merged = {**existing, **settings}
    path.write_text(
        json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return path


def _read_key_from_file(path: Path) -> str | None:
    """Read an API key from JSON, KEY=VALUE dotenv-style, or plain-text file."""
    if not path.exists() or not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    if not raw:
        return None

    # 1. JSON credentials object
    if raw.startswith("{"):
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(payload, dict):
            for key_name in ("apiKey", "api_key", "key", "token"):
                val = str(payload.get(key_name) or "").strip()
                if val:
                    return val
        return None

    # 2. KEY=VALUE lines (e.g. GOOZALI_API_KEY=gzj_...) or 3. plain-text single line
    non_comment_lines = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not non_comment_lines:
        return None

    for line in non_comment_lines:
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip().upper() in {"GOOZALI_API_KEY", "API_KEY", "APIKEY", "TOKEN", "KEY"}:
                cleaned = v.strip().strip('"').strip("'")
                if cleaned:
                    return cleaned

    first = non_comment_lines[0].strip().strip('"').strip("'")
    if "=" in first:
        return None
    return first or None


def resolve_goozali_api_key(
    credentials_path: Path | None = None,
    api_key_file: Path | str | None = None,
    settings_path: Path | None = None,
) -> tuple[str | None, str]:
    """Resolve API key with precedence:
    1. GOOZALI_API_KEY env var
    2. Explicit api_key_file argument
    3. GOOZALI_API_KEY_FILE env var
    4. goozali_api_key_file in settings_path (default config/settings.json)
    5. credentials_path (default ~/.config/goozali/credentials.json)
    """
    env_key = os.environ.get("GOOZALI_API_KEY", "").strip()
    if env_key:
        return env_key, "env:GOOZALI_API_KEY"

    if api_key_file is not None and str(api_key_file).strip():
        key_path = Path(str(api_key_file).strip()).expanduser()
        key = _read_key_from_file(key_path)
        if key:
            return key, f"key_file:{key_path}"
        return None, f"missing_key_file:{key_path}"

    env_key_file = os.environ.get("GOOZALI_API_KEY_FILE", "").strip()
    if env_key_file:
        key_path = Path(env_key_file).expanduser()
        key = _read_key_from_file(key_path)
        if key:
            return key, f"env_file:{key_path}"

    settings = load_goozali_settings(settings_path)
    cfg_key_file = str(settings.get("goozali_api_key_file") or "").strip()
    if cfg_key_file:
        key_path = Path(cfg_key_file).expanduser()
        key = _read_key_from_file(key_path)
        if key:
            return key, f"config_file:{key_path}"

    cred_path = credentials_path or GOOZALI_CREDENTIALS_PATH
    if cred_path.exists():
        key = _read_key_from_file(cred_path)
        if key:
            return key, f"file:{cred_path}"
        return None, "invalid_credentials_file"
    return None, "missing"


def save_goozali_credentials(
    api_key: str,
    extra: dict[str, Any] | None = None,
    credentials_path: Path | None = None,
) -> Path:
    """Save Goozali API credentials to ~/.config/goozali/credentials.json."""
    cred_path = credentials_path or GOOZALI_CREDENTIALS_PATH
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"apiKey": api_key}
    if extra:
        payload.update(extra)
    cred_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    try:
        os.chmod(cred_path, 0o600)
    except OSError:
        pass
    return cred_path


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    cleaned = str(value).strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def format_age_label(days: int | None) -> str:
    """Human-friendly job age label from integer days."""
    if days is None:
        return "Unknown"
    if days <= 0:
        return "Today"
    if days == 1:
        return "1 day ago"
    if days < 14:
        return f"{days} days ago"
    weeks = days // 7
    if weeks == 1:
        return "1 week ago"
    if weeks < 8:
        return f"{weeks} weeks ago"
    months = max(1, days // 30)
    return "1 month ago" if months == 1 else f"{months} months ago"


def compute_age_from_iso(
    posted_at: str | None,
    first_seen_at: str | None = None,
    now: datetime | None = None,
) -> tuple[int | None, str]:
    """Compute (job_age_days, job_age_label) from ISO timestamps."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    dt = _parse_iso_datetime(posted_at) or _parse_iso_datetime(first_seen_at)
    if dt is None:
        return None, "Unknown"

    delta_seconds = (ref_now - dt).total_seconds()
    if delta_seconds < 0:
        return 0, "Today"
    if delta_seconds < 86400:
        hours = int(delta_seconds // 3600)
        if hours < 1:
            return 0, "Just now"
        if hours == 1:
            return 0, "1 hour ago"
        return 0, f"{hours} hours ago"

    days = int(delta_seconds // 86400)
    return days, format_age_label(days)


def _normalize_work_mode(raw_mode: Any) -> str:
    val = str(raw_mode or "").strip().lower()
    if not val:
        return "Unknown"
    if "remote" in val:
        return "Remote"
    if "hybrid" in val:
        return "Hybrid"
    if "on-site" in val or "onsite" in val or "office" in val:
        return "On-site"
    return "Unknown"


def normalize_goozali_job(
    raw: dict[str, Any],
    now: datetime | None = None,
) -> JobPosting:
    """Convert a raw Goozali API v1 job dict into a normalized JobPosting."""
    job_id = str(raw.get("id") or raw.get("jobId") or raw.get("_id") or "")
    title = str(raw.get("title") or "").strip()
    raw_company = raw.get("company")
    company_url_from_obj = ""
    if isinstance(raw_company, dict):
        company = str(raw_company.get("name") or raw_company.get("companyName") or "").strip()
        company_url_from_obj = str(raw_company.get("url") or raw_company.get("companyUrl") or "").strip()
    else:
        company = str(raw_company or raw.get("companyName") or "").strip()
    company_url = str(raw.get("companyUrl") or raw.get("company_url") or company_url_from_obj or "").strip()
    location = str(raw.get("location") or raw.get("city") or "").strip()
    work_mode = _normalize_work_mode(raw.get("mode") or raw.get("workMode") or raw.get("work_mode"))
    seniority = str(raw.get("seniority") or "").strip()

    def _opt_int(val: Any) -> int | None:
        if val is None or val == "":
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    exp_min = _opt_int(raw.get("experienceMin") if "experienceMin" in raw else raw.get("experience_min"))
    exp_max = _opt_int(raw.get("experienceMax") if "experienceMax" in raw else raw.get("experience_max"))

    field_name = str(raw.get("field") or raw.get("primaryField") or "").strip()
    secondary_raw = raw.get("secondaryFields") or raw.get("secondary_fields") or []
    secondary_fields = [str(f).strip() for f in secondary_raw if str(f).strip()] if isinstance(secondary_raw, list) else []

    role = str(raw.get("role") or "").strip()
    role_slug = str(raw.get("roleSlug") or raw.get("role_slug") or "").strip()

    description = str(raw.get("description") or "").strip()
    snippet = str(raw.get("snippet") or "").strip()
    if not snippet and description:
        snippet = description[:220].strip() + ("..." if len(description) > 220 else "")
    if not description and snippet:
        description = snippet

    raw_stack = raw.get("techStack") or raw.get("tech_stack") or raw.get("skills") or []
    tech_stack: list[str] = []
    seen_skills: set[str] = set()
    if isinstance(raw_stack, list):
        for item in raw_stack:
            norm = normalize_skill_name(str(item))
            if norm and norm.lower() not in seen_skills:
                tech_stack.append(norm)
                seen_skills.add(norm.lower())

    for extracted in extract_skills_from_text(f"{title} {description} {snippet}"):
        if extracted.lower() not in seen_skills:
            tech_stack.append(extracted)
            seen_skills.add(extracted.lower())

    apply_url = str(raw.get("applyUrl") or raw.get("apply_url") or raw.get("url") or "").strip()
    job_url = str(raw.get("jobUrl") or raw.get("job_url") or "").strip()
    if not job_url and job_id:
        job_url = f"https://goozali.com/jobs/{urllib.parse.quote(job_id)}"

    posted_at = raw.get("postedAt") or raw.get("posted_at") or None
    first_seen_at = raw.get("firstSeenAt") or raw.get("first_seen_at") or None
    age_days, age_label = compute_age_from_iso(
        str(posted_at) if posted_at else None,
        str(first_seen_at) if first_seen_at else None,
        now=now,
    )

    is_ai = bool(raw.get("isAi") if "isAi" in raw else raw.get("is_ai", False))
    if not is_ai:
        ai_blob = f"{title} {field_name} {' '.join(tech_stack)}".lower()
        is_ai = any(tok in ai_blob for tok in ("llm", "rag", "ai / ml", "ai platform", "genai", "machine learning"))

    is_managerial = bool(
        raw.get("isManagerial") if "isManagerial" in raw else raw.get("is_managerial", False)
    )
    if not is_managerial:
        low_title = title.lower()
        is_managerial = any(tok in low_title for tok in ("manager", "head of", "director", "vp ", "team lead"))

    funding_stage_raw = raw.get("fundingStage") if "fundingStage" in raw else raw.get("funding_stage")
    funding_stage = str(funding_stage_raw).strip() if funding_stage_raw else None

    company_size_raw = raw.get("companySize") if "companySize" in raw else raw.get("company_size")
    company_size = str(company_size_raw).strip() if company_size_raw else None

    if "isStartup" in raw:
        is_startup = bool(raw.get("isStartup"))
    elif "is_startup" in raw:
        is_startup = bool(raw.get("is_startup"))
    elif "startup" in raw:
        is_startup = bool(raw.get("startup"))
    else:
        is_startup = bool(
            funding_stage
            and any(
                tok in funding_stage.lower()
                for tok in ("pre-seed", "seed", "series a", "series b", "series c", "early")
            )
        )

    fallback_digest = hashlib.sha256(f"{company}|{title}|{apply_url}".encode("utf-8")).hexdigest()[:10]
    return JobPosting(
        id=job_id or f"gz-{fallback_digest}",
        title=title,
        company=company,
        company_url=company_url,
        location=location,
        work_mode=work_mode,
        seniority=seniority,
        experience_min=exp_min,
        experience_max=exp_max,
        field=field_name,
        secondary_fields=secondary_fields,
        role=role,
        role_slug=role_slug,
        tech_stack=tech_stack,
        description=description,
        snippet=snippet,
        apply_url=apply_url,
        job_url=job_url,
        posted_at=str(posted_at) if posted_at else None,
        first_seen_at=str(first_seen_at) if first_seen_at else None,
        job_age_days=age_days,
        job_age_label=age_label,
        applicants_count=None,
        applicants_text=None,
        source="goozali",
        sources=["goozali"],
        source_ids={"goozali": job_id} if job_id else {},
        is_ai=is_ai,
        is_managerial=is_managerial,
        is_startup=is_startup,
        funding_stage=funding_stage,
        company_size=company_size,
    )


def load_goozali_jobs_file(
    path: str | Path,
    now: datetime | None = None,
) -> list[JobPosting]:
    """Load Goozali jobs from a local JSON file (supports {'jobs': [...]} or raw [...])."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Goozali jobs file not found: {file_path}")

    payload = json.loads(file_path.read_text(encoding="utf-8"))
    ref_now = now
    if isinstance(payload, dict):
        if ref_now is None and payload.get("asOf"):
            ref_now = _parse_iso_datetime(str(payload["asOf"]))
        raw_jobs = payload.get("jobs", [])
    elif isinstance(payload, list):
        raw_jobs = payload
    else:
        raise ValueError(f"Unexpected Goozali JSON structure in '{file_path}'.")

    return [
        normalize_goozali_job(item, now=ref_now)
        for item in raw_jobs
        if isinstance(item, dict)
    ]


def encode_goozali_query(params: dict[str, Any] | None) -> str:
    """Encode query parameters according to Goozali Jobs API v1 rules.

    - Multi-value params are repeated via urlencode(..., doseq=True).
    - roleSlugs is comma-separated.
    - Never sends `sort` alongside `search`.
    """
    if not params:
        return ""

    cleaned: dict[str, Any] = {}
    has_search = bool(str(params.get("search") or "").strip())

    for key, val in params.items():
        if val is None or val == "" or val == []:
            continue
        if key == "sort" and has_search:
            # Goozali API v1 rule: never send sort alongside search
            continue
        if key == "roleSlugs":
            if isinstance(val, (list, tuple, set)):
                joined = ",".join(str(v).strip() for v in val if str(v).strip())
                if joined:
                    cleaned[key] = joined
            else:
                cleaned[key] = str(val).strip()
        elif key in MULTI_VALUE_PARAMS:
            if isinstance(val, (list, tuple, set)):
                items = [str(v).strip() for v in val if str(v).strip()]
                if items:
                    cleaned[key] = items
            else:
                cleaned[key] = [str(val).strip()]
        elif isinstance(val, bool):
            cleaned[key] = "true" if val else "false"
        else:
            cleaned[key] = str(val).strip()

    return urllib.parse.urlencode(cleaned, doseq=True)


class GoozaliClient:
    """HTTP client for Goozali Jobs API v1 using Python stdlib urllib."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: int = 20,
        credentials_path: Path | None = None,
        api_key_file: Path | str | None = None,
        settings_path: Path | None = None,
    ) -> None:
        settings = load_goozali_settings(settings_path)
        env_base = os.environ.get("GOOZALI_API_BASE", "").strip()
        cfg_base = str(settings.get("goozali_api_base") or "").strip()
        raw_base = (base_url or env_base or cfg_base or DEFAULT_GOOZALI_API_BASE).rstrip("/")
        self.base_url = _validate_http_url(raw_base, label="Goozali base_url").rstrip("/")
        self.timeout = timeout
        self.credentials_path = credentials_path or GOOZALI_CREDENTIALS_PATH
        self.settings_path = settings_path

        if api_key is not None:
            self.api_key: str | None = api_key.strip() or None
            self.key_source = "explicit" if self.api_key else "missing"
        else:
            self.api_key, self.key_source = resolve_goozali_api_key(
                credentials_path=self.credentials_path,
                api_key_file=api_key_file,
                settings_path=settings_path,
            )

        self.last_headers: dict[str, str] = {}

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        require_auth: bool = True,
    ) -> dict[str, Any]:
        if require_auth and not self.api_key:
            raise GoozaliAPIError(
                401,
                "missing_api_key",
                "No Goozali API key configured. Run `python -m job_finder goozali login` or set GOOZALI_API_KEY.",
            )

        url = f"{self.base_url}{path}"
        query = encode_goozali_query(params)
        if query:
            url = f"{url}?{query}"

        headers = {
            "Accept": "application/json",
            "User-Agent": "ai-job-finder/1.0",
        }
        if require_auth and self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        data_bytes: bytes | None = None
        if body is not None:
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method.upper())

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                self._capture_headers(resp.headers)
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            try:
                self._capture_headers(exc.headers)
                raw_err = ""
                try:
                    raw_err = exc.read().decode("utf-8", errors="replace")
                except OSError:
                    pass
                err_code, err_msg = self._parse_error_payload(exc.code, raw_err)
                retry_after: int | None = None
                if exc.headers and exc.headers.get("Retry-After"):
                    try:
                        retry_after = int(exc.headers.get("Retry-After", "0"))
                    except ValueError:
                        retry_after = None
                raise GoozaliAPIError(
                    exc.code,
                    err_code,
                    err_msg,
                    retry_after=retry_after,
                    quota_headers=dict(self.last_headers),
                ) from exc
            finally:
                exc.close()
        except urllib.error.URLError as exc:
            raise GoozaliAPIError(503, "network_error", f"Network error reaching Goozali API: {exc.reason}") from exc

    def _capture_headers(self, headers: Any) -> None:
        if not headers:
            return
        captured: dict[str, str] = {}
        for name in TRACKED_RESPONSE_HEADERS:
            val = headers.get(name)
            if val is not None:
                captured[name] = str(val)
        if captured:
            self.last_headers = captured

    @staticmethod
    def _parse_error_payload(status: int, raw: str) -> tuple[str, str]:
        default_codes = {
            400: "bad_request",
            401: "unauthorized",
            402: "plus_required",
            404: "not_found",
            413: "payload_too_large",
            429: "rate_limited",
            500: "server_error",
            503: "service_unavailable",
        }
        code = default_codes.get(status, f"http_{status}")
        msg = raw.strip() or f"HTTP {status}"
        if raw.strip():
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    code = str(parsed.get("error") or parsed.get("code") or code)
                    msg = str(parsed.get("message") or parsed.get("detail") or msg)
            except json.JSONDecodeError:
                pass
        return code, msg

    # --- Device Login Flow ---

    def login_start(self, name: str | None = None) -> dict[str, Any]:
        """Start Goozali device authentication flow."""
        body: dict[str, Any] = {}
        if name:
            body["name"] = name
        result = self._request("POST", "/api/v1/auth/device/start", body=body, require_auth=False)
        try:
            GOOZALI_PENDING_LOGIN_PATH.parent.mkdir(parents=True, exist_ok=True)
            GOOZALI_PENDING_LOGIN_PATH.write_text(
                json.dumps(result, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            try:
                os.chmod(GOOZALI_PENDING_LOGIN_PATH, 0o600)
            except OSError:
                pass
        except OSError:
            pass
        return result

    def login_finish(
        self,
        poll_data: dict[str, Any] | None = None,
        *,
        print_key: bool = False,
        timeout_seconds: int = 300,
    ) -> dict[str, Any]:
        """Poll Goozali device flow until approved and save credentials (unless print_key=True)."""
        data = poll_data
        if data is None and GOOZALI_PENDING_LOGIN_PATH.exists():
            data = json.loads(GOOZALI_PENDING_LOGIN_PATH.read_text(encoding="utf-8"))
        if not data:
            raise GoozaliAPIError(
                400,
                "missing_device_code",
                "No pending login session found. Run `python -m job_finder goozali login --start` first.",
            )

        device_code = data.get("deviceCode") or data.get("device_code")
        if not device_code:
            raise GoozaliAPIError(400, "missing_device_code", "Device start response missing deviceCode.")

        interval = max(2, int(data.get("interval") or 5))
        expires_in = int(data.get("expiresIn") or data.get("expires_in") or timeout_seconds)
        deadline = time.monotonic() + min(timeout_seconds, expires_in)

        while time.monotonic() < deadline:
            resp = self._request(
                "POST",
                "/api/v1/auth/device/poll",
                body={"deviceCode": device_code},
                require_auth=False,
            )
            status = str(resp.get("status") or "").lower()
            api_key = str(resp.get("apiKey") or resp.get("api_key") or "").strip()
            if api_key or status in {"approved", "complete", "completed", "authorized"}:
                if not api_key:
                    raise GoozaliAPIError(500, "missing_api_key", "Login approved but no apiKey returned.")
                self.api_key = api_key
                saved_path: str | None = None
                if not print_key:
                    saved = save_goozali_credentials(
                        api_key,
                        extra={"plan": resp.get("plan"), "savedAt": datetime.now(timezone.utc).isoformat()},
                        credentials_path=self.credentials_path,
                    )
                    saved_path = str(saved)
                if GOOZALI_PENDING_LOGIN_PATH.exists():
                    try:
                        GOOZALI_PENDING_LOGIN_PATH.unlink()
                    except OSError:
                        pass
                return {"status": "approved", "apiKey": api_key, "savedPath": saved_path, "raw": resp}
            if status in {"expired", "denied", "cancelled"}:
                raise GoozaliAPIError(401, f"login_{status}", f"Goozali device login {status}.")
            time.sleep(interval)

        raise GoozaliAPIError(408, "login_timeout", "Timed out waiting for Goozali device login approval.")

    def login_interactive(
        self,
        *,
        name: str | None = None,
        open_browser: bool = True,
        print_key: bool = False,
    ) -> dict[str, Any]:
        """Run interactive device login: start, optionally open browser, poll until approved."""
        start_data = self.login_start(name=name)
        verify_url = (
            start_data.get("verificationUriComplete")
            or start_data.get("verification_uri_complete")
            or start_data.get("verificationUri")
            or start_data.get("verification_uri")
            or ""
        )
        user_code = start_data.get("userCode") or start_data.get("user_code") or ""
        print(f"Goozali Login URL: {verify_url}")
        if user_code:
            print(f"Verification Code: {user_code}")
        if open_browser and verify_url:
            try:
                safe_verify_url = _validate_http_url(str(verify_url), label="Goozali verification URL")
            except ValueError as exc:
                raise GoozaliAPIError(400, "unsafe_verification_url", str(exc)) from exc
            webbrowser.open(safe_verify_url)
        return self.login_finish(start_data, print_key=print_key)

    # --- Jobs & Usage Endpoints ---

    def get_usage(self) -> dict[str, Any]:
        """Return Goozali API tier and quota usage (`GET /api/v1/usage`)."""
        return self._request("GET", "/api/v1/usage")

    def get_today_jobs(
        self,
        params: dict[str, Any] | None = None,
        page: int = 1,
    ) -> dict[str, Any]:
        """Fetch today's jobs (`GET /api/v1/jobs/today`, Basic + Plus)."""
        merged = dict(params or {})
        merged["page"] = max(1, int(page))
        return self._request("GET", "/api/v1/jobs/today", params=merged)

    def get_all_jobs(
        self,
        params: dict[str, Any] | None = None,
        page: int = 1,
    ) -> dict[str, Any]:
        """Fetch full filtered job catalog (`GET /api/v1/jobs`, Plus only)."""
        merged = dict(params or {})
        merged["page"] = max(1, int(page))
        return self._request("GET", "/api/v1/jobs", params=merged)

    def get_job_detail(self, job_id: str) -> dict[str, Any]:
        """Fetch single job detail (`GET /api/v1/jobs/{job_id}`)."""
        safe_id = urllib.parse.quote(job_id, safe="")
        return self._request("GET", f"/api/v1/jobs/{safe_id}")

    def build_params_from_context(
        self,
        preferences: SearchPreferences | None = None,
        resume: ResumeProfile | None = None,
    ) -> dict[str, Any]:
        """Translate explicit SearchPreferences into Goozali API query params.

        In Resume-Only Mode, leaves query filters unset so `/api/v1/jobs/today` is not
        over-filtered by guessed domain labels.
        """
        _ = resume  # Reserved for future explicit hint support
        params: dict[str, Any] = {}
        if preferences and not preferences.is_resume_only():
            if preferences.fields:
                params["field"] = list(preferences.fields)
            if preferences.seniority_levels:
                params["seniority"] = list(preferences.seniority_levels)
            if preferences.locations:
                params["location"] = list(preferences.locations)
            if preferences.work_modes:
                params["mode"] = list(preferences.work_modes)
            if preferences.must_have_skills:
                params["tech"] = list(preferences.must_have_skills[:6])
            if preferences.ai_only:
                params["isAi"] = True
            if preferences.managerial_only:
                params["isManagerial"] = True
            if preferences.startup_only:
                params["startup"] = "1"
            if preferences.target_roles:
                params["search"] = preferences.target_roles[0]
        return params

    def fetch_jobs(
        self,
        preferences: SearchPreferences | None = None,
        resume: ResumeProfile | None = None,
        max_pages: int = 2,
    ) -> tuple[list[JobPosting], dict[str, Any]]:
        """Fetch jobs from Goozali, falling back automatically from /jobs to /jobs/today on HTTP 402."""
        params = self.build_params_from_context(preferences, resume)
        use_today_only = False
        jobs: list[JobPosting] = []
        meta: dict[str, Any] = {
            "endpoint": "/api/v1/jobs",
            "fallback_402": False,
            "pages_fetched": 0,
            "attribution": "Jobs data: Goozali",
        }

        for page in range(1, max(1, max_pages) + 1):
            try:
                if use_today_only:
                    payload = self.get_today_jobs(params=params, page=page)
                else:
                    payload = self.get_all_jobs(params=params, page=page)
            except GoozaliAPIError as exc:
                if exc.status_code == 402 and not use_today_only:
                    use_today_only = True
                    meta["endpoint"] = "/api/v1/jobs/today"
                    meta["fallback_402"] = True
                    payload = self.get_today_jobs(params=params, page=page)
                elif exc.status_code == 429 and page > 1 and jobs:
                    meta["rate_limit_warning"] = (
                        f"Goozali rate limit reached on page {page}; returning {len(jobs)} already-fetched jobs ({exc})."
                    )
                    break
                else:
                    raise

            meta["pages_fetched"] += 1
            ref_now = _parse_iso_datetime(str(payload.get("asOf"))) if payload.get("asOf") else None
            raw_jobs = payload.get("jobs") or []
            for item in raw_jobs:
                if isinstance(item, dict):
                    jobs.append(normalize_goozali_job(item, now=ref_now))

            if not payload.get("hasMore"):
                break

        meta["headers"] = dict(self.last_headers)
        meta["total_fetched"] = len(jobs)
        return jobs, meta
