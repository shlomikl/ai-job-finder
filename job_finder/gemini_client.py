"""Google Gemini LLM client supporting official Browser OAuth (via Gemini CLI) & optional API key."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from job_finder.interview_prep import make_ascii_slug
from job_finder.models import (
    InterviewPrepPlan,
    MatchedJob,
    PrepSectionContent,
    ResumeProfile,
)
from job_finder.resume_parser import normalize_skill_name, parse_resume_text

DEFAULT_SETTINGS_PATH = Path("config") / "settings.json"
DEFAULT_GEMINI_CLI_DIR = Path.home() / ".gemini"
DEFAULT_GEMINI_OAUTH_CREDS_PATH = DEFAULT_GEMINI_CLI_DIR / "oauth_creds.json"
DEFAULT_GEMINI_CLI_SETTINGS_PATH = DEFAULT_GEMINI_CLI_DIR / "settings.json"

BROWSER_OAUTH_MODELS = (
    "gemini-4-hydrogen-medium",
    "gemini-4-hydrogen-low",
    "gemini-4-hydrogen-high",
    "gemini-4-carbon-medium",
    "gemini-4-neon-medium",
)
API_KEY_MODELS = (
    "gemini-2.5-flash",
    "gemini-2.5-pro",
    "gemini-2.0-flash",
)
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen-medium"
SUPPORTED_GEMINI_MODELS = BROWSER_OAUTH_MODELS + API_KEY_MODELS
VALID_AUTH_MODES = ("auto", "browser_oauth", "api_key")
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
_TLS_CONTEXT = ssl.create_default_context()

_AUTH_URL_RE = re.compile(r"https://accounts\.google\.com/[^\s\"'<>]+")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
_LOGIN_LOCK = threading.Lock()
_LOGIN_STATE: dict[str, Any] = {
    "in_progress": False,
    "auth_url": "",
    "message": "",
    "error": "",
    "started_at": 0.0,
}
_LOGIN_PROC: subprocess.Popen[bytes] | None = None
_OAUTH_CACHE_LOCK = threading.Lock()
_OAUTH_STATUS_CACHE: dict[str, Any] = {"ts": 0.0, "logged_in": False, "email": ""}
_OAUTH_CACHE_TTL_SEC = 5.0
_MAX_AGY_PROMPT_CHARS = 24000


class GeminiAPIError(RuntimeError):
    """Structured error raised on missing credentials, API/CLI errors, or invalid JSON output."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "GEMINI_ERROR",
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _load_settings(settings_path: Path = DEFAULT_SETTINGS_PATH) -> dict[str, Any]:
    if not settings_path.exists():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _read_key_file(raw_path: str) -> str | None:
    p = Path(raw_path).expanduser()
    if not p.exists() or not p.is_file():
        return None
    try:
        content = p.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not content:
        return None
    if content.startswith("{"):
        try:
            obj = json.loads(content)
            for k in ("gemini_api_key", "GEMINI_API_KEY", "api_key", "key"):
                if obj.get(k):
                    return str(obj[k]).strip()
        except json.JSONDecodeError:
            pass
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip().upper() in {"GEMINI_API_KEY", "GOOGLE_API_KEY", "API_KEY"} and v.strip():
                return v.strip().strip('"').strip("'")
        else:
            return line.strip('"').strip("'")
    return None


def _resolve_agy_model(model: str) -> str:
    m = (model or "").strip()
    if m in BROWSER_OAUTH_MODELS or m.startswith(("gemini-4-", "gemini-helium-", "gemini-pro-")):
        return m
    if m == "gemini-2.5-pro":
        return "gemini-4-carbon-medium"
    return "gemini-4-hydrogen-medium"


def _resolve_rest_api_model(model: str) -> str:
    m = (model or "").strip()
    if m in API_KEY_MODELS or m.startswith(("gemini-2.", "gemini-1.")):
        return m
    return "gemini-2.5-flash"


def find_agy_cli() -> str | None:
    """Locate the official Google Antigravity CLI (`agy.exe` / `agy`)."""
    names = ("agy.exe", "agy") if os.name == "nt" else ("agy",)
    for name in names:
        found = shutil.which(name)
        if found and not (os.name == "nt" and found.lower().endswith(".ps1")):
            return found
    bin_name = "agy.exe" if os.name == "nt" else "agy"
    candidates: list[Path] = []
    if os.name == "nt":
        userprofile = os.environ.get("USERPROFILE", "")
        if userprofile:
            candidates.append(Path(userprofile) / ".gemini" / "bin" / bin_name)
    try:
        candidates.append(Path.home() / ".gemini" / "bin" / bin_name)
    except RuntimeError:
        pass
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return None


def _invalidate_oauth_status_cache() -> None:
    with _OAUTH_CACHE_LOCK:
        _OAUTH_STATUS_CACHE["ts"] = 0.0
        _OAUTH_STATUS_CACHE["logged_in"] = False
        _OAUTH_STATUS_CACHE["email"] = ""


def _probe_agy_login_status(agy_exe: str) -> tuple[bool, str]:
    """Check Antigravity CLI Google OAuth sign-in status via `agy login --status`."""
    try:
        proc = subprocess.run(
            [agy_exe, "login", "--status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, ""
    if proc.returncode != 0:
        return False, ""
    out = (proc.stdout or "").strip()
    m = re.search(r"Signed in as\s+([^\s(]+)", out, re.IGNORECASE)
    if m:
        return True, m.group(1).strip()
    em = _EMAIL_RE.search(out)
    return True, (em.group(0) if em else "")


def find_gemini_cli() -> str | None:
    """Locate the official @google/gemini-cli executable (preferring .cmd/.exe on Windows)."""
    if os.name == "nt":
        for name in ("gemini.cmd", "gemini.exe"):
            found = shutil.which(name)
            if found:
                return found
        candidates: list[Path] = []
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            candidates.append(Path(appdata) / "npm" / "gemini.cmd")
        try:
            candidates.append(Path.home() / "AppData" / "Roaming" / "npm" / "gemini.cmd")
        except RuntimeError:
            pass
        for cand in candidates:
            if cand.is_file():
                return str(cand)
        fallback = shutil.which("gemini")
        if fallback and not fallback.lower().endswith(".ps1"):
            return fallback
        return None
    return shutil.which("gemini")


def find_npx_cli() -> str | None:
    """Locate npx executable (preferring npx.cmd on Windows to bypass PowerShell script policy)."""
    if os.name == "nt":
        found = shutil.which("npx.cmd")
        if found:
            return found
        fallback = shutil.which("npx")
        if fallback and not fallback.lower().endswith(".ps1"):
            return fallback
        return None
    return shutil.which("npx")


def _resolve_gemini_cli_command() -> list[str] | None:
    gemini_exe = find_gemini_cli()
    if gemini_exe:
        return [gemini_exe]
    npx_exe = find_npx_cli()
    if npx_exe:
        return [npx_exe, "-y", "@google/gemini-cli"]
    return None


def _clean_oauth_env() -> dict[str, str]:
    """Build subprocess env that forces Gemini CLI to use Google Browser OAuth instead of API keys."""
    env = dict(os.environ)
    env.pop("GEMINI_API_KEY", None)
    env.pop("GOOGLE_API_KEY", None)
    env["NO_COLOR"] = "1"
    return env


def _decode_jwt_email(id_token: str | None) -> str:
    """Safely extract the `email` claim from a JWT id_token without exposing raw tokens."""
    if not id_token or not isinstance(id_token, str):
        return ""
    parts = id_token.split(".")
    if len(parts) < 2:
        return ""
    payload_b64 = parts[1]
    padding = "=" * (-len(payload_b64) % 4)
    try:
        decoded = base64.urlsafe_b64decode((payload_b64 + padding).encode("ascii"))
        claims = json.loads(decoded.decode("utf-8", errors="replace"))
        if isinstance(claims, dict):
            return str(claims.get("email") or "").strip()
    except (ValueError, json.JSONDecodeError, UnicodeEncodeError):
        return ""
    return ""


def get_browser_oauth_info(oauth_creds_path: Path | None = None) -> dict[str, Any]:
    """Check official Google Browser OAuth session (via Antigravity CLI or explicit creds path)."""
    if oauth_creds_path is not None:
        creds_path = Path(oauth_creds_path)
        if not creds_path.exists() or not creds_path.is_file():
            return {"logged_in": False, "email": "", "provider": "file", "creds_path": str(creds_path)}
        try:
            data = json.loads(creds_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"logged_in": False, "email": "", "provider": "file", "creds_path": str(creds_path)}
        if not isinstance(data, dict):
            return {"logged_in": False, "email": "", "provider": "file", "creds_path": str(creds_path)}
        has_token = bool(
            str(data.get("refresh_token") or "").strip() or str(data.get("access_token") or "").strip()
        )
        email = _decode_jwt_email(data.get("id_token")) if has_token else ""
        return {
            "logged_in": has_token,
            "email": email,
            "provider": "file",
            "creds_path": str(creds_path),
        }

    agy_exe = find_agy_cli()
    if not agy_exe:
        return {"logged_in": False, "email": "", "provider": "none"}

    now = time.time()
    with _OAUTH_CACHE_LOCK:
        if now - float(_OAUTH_STATUS_CACHE["ts"]) < _OAUTH_CACHE_TTL_SEC:
            return {
                "logged_in": bool(_OAUTH_STATUS_CACHE["logged_in"]),
                "email": str(_OAUTH_STATUS_CACHE["email"]),
                "provider": "agy_cli",
            }

    logged_in, email = _probe_agy_login_status(agy_exe)
    with _OAUTH_CACHE_LOCK:
        _OAUTH_STATUS_CACHE["ts"] = time.time()
        _OAUTH_STATUS_CACHE["logged_in"] = logged_in
        _OAUTH_STATUS_CACHE["email"] = email
    return {"logged_in": logged_in, "email": email, "provider": "agy_cli"}


def ensure_gemini_cli_oauth_settings(cli_settings_path: Path | None = None) -> Path:
    """Ensure ~/.gemini/settings.json selects `oauth-personal` while preserving all other settings."""
    target = Path(cli_settings_path) if cli_settings_path is not None else DEFAULT_GEMINI_CLI_SETTINGS_PATH
    existing: dict[str, Any] = {}
    if target.exists() and target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}

    sec = existing.get("security")
    if not isinstance(sec, dict):
        sec = {}
        existing["security"] = sec
    auth = sec.get("auth")
    if not isinstance(auth, dict):
        auth = {}
        sec["auth"] = auth
    auth["selectedType"] = "oauth-personal"

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


def get_browser_login_state(oauth_creds_path: Path | None = None) -> dict[str, Any]:
    """Return safe snapshot of any active or recent Google browser OAuth login attempt."""
    creds_info = get_browser_oauth_info(oauth_creds_path)
    with _LOGIN_LOCK:
        if _LOGIN_STATE["in_progress"] and creds_info["logged_in"]:
            _LOGIN_STATE["in_progress"] = False
            _LOGIN_STATE["auth_url"] = ""
            _LOGIN_STATE["error"] = ""
            _LOGIN_STATE["message"] = "Signed in with Google."
        return {
            "in_progress": bool(_LOGIN_STATE["in_progress"]),
            "auth_url": str(_LOGIN_STATE["auth_url"] or ""),
            "message": str(_LOGIN_STATE["message"] or ""),
            "error": str(_LOGIN_STATE["error"] or ""),
        }


def _extract_safe_google_auth_url(text: str) -> str:
    m = _AUTH_URL_RE.search(text or "")
    if not m:
        return ""
    candidate = m.group(0).rstrip(").,;]")
    parsed = urllib.parse.urlsplit(candidate)
    if parsed.scheme.lower() == "https" and parsed.netloc.lower() == "accounts.google.com":
        return candidate
    return ""


def start_gemini_browser_login(
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    oauth_creds_path: Path | None = None,
    cli_settings_path: Path | None = None,
) -> dict[str, Any]:
    """Launch official Google Antigravity CLI (`agy login`) browser OAuth sign-in in the background."""
    global _LOGIN_PROC
    _ = cli_settings_path  # retained for signature compatibility

    _invalidate_oauth_status_cache()
    oauth_info = get_browser_oauth_info(oauth_creds_path)
    if oauth_info["logged_in"]:
        save_gemini_settings(auth_mode="browser_oauth", settings_path=settings_path)
        with _LOGIN_LOCK:
            _LOGIN_STATE.update(
                {
                    "in_progress": False,
                    "auth_url": "",
                    "message": "Already signed in with Google.",
                    "error": "",
                    "started_at": 0.0,
                }
            )
        return {"login_status": "already_signed_in", "message": "Already signed in with Google."}

    agy_exe = find_agy_cli()
    if not agy_exe:
        raise GeminiAPIError(
            "Antigravity CLI (agy) was not found. Install Google Antigravity or use an API key under Advanced.",
            code="CLI_NOT_INSTALLED",
            status_code=400,
        )

    save_gemini_settings(auth_mode="browser_oauth", settings_path=settings_path)

    with _LOGIN_LOCK:
        if _LOGIN_STATE["in_progress"] and (time.time() - float(_LOGIN_STATE["started_at"] or 0.0) < 180):
            return {
                "login_status": "in_progress",
                "message": _LOGIN_STATE["message"] or "Waiting for Google browser authorization...",
                "login_auth_url": _LOGIN_STATE["auth_url"],
            }
        _LOGIN_STATE.update(
            {
                "in_progress": True,
                "auth_url": "",
                "message": "Opening Google sign-in in your browser... Complete authorization to connect.",
                "error": "",
                "started_at": time.time(),
            }
        )

    try:
        proc = subprocess.Popen(
            [agy_exe, "login"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
    except OSError as exc:
        with _LOGIN_LOCK:
            _LOGIN_STATE.update(
                {
                    "in_progress": False,
                    "auth_url": "",
                    "message": "",
                    "error": f"Failed to launch Antigravity CLI login: {exc}",
                }
            )
        raise GeminiAPIError(
            f"Failed to launch Antigravity CLI login: {exc}",
            code="CLI_LAUNCH_ERROR",
            status_code=500,
        ) from exc

    _LOGIN_PROC = proc

    def _watch_login() -> None:
        collected: list[str] = []
        buf = ""
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(256)
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                buf += text
                collected.append(text)
                if len(collected) > 200:
                    collected = collected[-100:]
                if len(buf) > 4096:
                    buf = buf[-2048:]

                auth_url = _extract_safe_google_auth_url(buf)
                if auth_url:
                    with _LOGIN_LOCK:
                        _LOGIN_STATE["auth_url"] = auth_url
                        _LOGIN_STATE["message"] = (
                            "Browser authorization started. Finish signing in with Google in the opened tab."
                        )

            proc.wait(timeout=10)
        except Exception as exc:  # noqa: BLE001
            with _LOGIN_LOCK:
                if _LOGIN_STATE["in_progress"]:
                    _LOGIN_STATE["error"] = f"Browser login error: {exc}"
        finally:
            _invalidate_oauth_status_cache()
            logged_in = get_browser_oauth_info(oauth_creds_path)["logged_in"]
            raw_tail = "".join(collected).strip()
            with _LOGIN_LOCK:
                if logged_in:
                    _LOGIN_STATE.update(
                        {
                            "in_progress": False,
                            "auth_url": "",
                            "message": "Signed in with Google.",
                            "error": "",
                        }
                    )
                else:
                    snippet = re.sub(r"\s+", " ", raw_tail)[-280:] if raw_tail else ""
                    _LOGIN_STATE["in_progress"] = False
                    if not _LOGIN_STATE["error"]:
                        _LOGIN_STATE["error"] = (
                            f"Google sign-in did not complete. {snippet}".strip()
                            if snippet
                            else "Google sign-in did not complete. Try again or run: python -m job_finder gemini login"
                        )

    thread = threading.Thread(target=_watch_login, name="agy-oauth-login", daemon=True)
    thread.start()
    return {
        "login_status": "started",
        "message": "Opening Google sign-in in your browser... Complete authorization to connect.",
    }


def logout_gemini_browser_oauth(
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    oauth_creds_path: Path | None = None,
) -> dict[str, Any]:
    """Sign out of Google Browser OAuth via official Antigravity CLI (`agy logout`)."""
    global _LOGIN_PROC
    if _LOGIN_PROC is not None and _LOGIN_PROC.poll() is None:
        try:
            _LOGIN_PROC.terminate()
        except OSError:
            pass
    _LOGIN_PROC = None

    removed = False
    if oauth_creds_path is not None:
        creds_target = Path(oauth_creds_path)
        if creds_target.exists():
            try:
                creds_target.unlink()
                removed = True
            except OSError as exc:
                raise GeminiAPIError(f"Failed to remove OAuth credentials: {exc}", code="LOGOUT_ERROR") from exc
    else:
        agy_exe = find_agy_cli()
        if agy_exe:
            try:
                proc = subprocess.run([agy_exe, "logout"], capture_output=True, timeout=15, check=False)
                removed = proc.returncode == 0
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise GeminiAPIError(f"Failed to run agy logout: {exc}", code="LOGOUT_ERROR") from exc

    _invalidate_oauth_status_cache()
    with _LOGIN_LOCK:
        _LOGIN_STATE.update(
            {
                "in_progress": False,
                "auth_url": "",
                "message": "Signed out from Google Browser OAuth.",
                "error": "",
                "started_at": 0.0,
            }
        )

    save_gemini_settings(auth_mode="auto", settings_path=settings_path)
    return {"removed": removed, "message": "Signed out from Google Browser OAuth."}


def resolve_gemini_api_key(settings_path: Path = DEFAULT_SETTINGS_PATH) -> tuple[str | None, str]:
    """Resolve Gemini API key from env vars or local settings.json (never logs raw key)."""
    for env_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val, f"env:{env_name}"

    settings = _load_settings(settings_path)
    inline_key = str(settings.get("gemini_api_key") or "").strip()
    if inline_key:
        return inline_key, "settings:gemini_api_key"

    key_file = str(settings.get("gemini_api_key_file") or "").strip()
    if key_file:
        val = _read_key_file(key_file)
        if val:
            return val, "settings:gemini_api_key_file"

    return None, "missing"


def resolve_gemini_model(settings_path: Path = DEFAULT_SETTINGS_PATH) -> str:
    env_model = (os.environ.get("GEMINI_MODEL") or "").strip()
    if env_model:
        return env_model
    settings = _load_settings(settings_path)
    cfg_model = str(settings.get("gemini_model") or "").strip()
    return cfg_model or DEFAULT_GEMINI_MODEL


def _mask_key(key: str | None) -> str:
    if not key:
        return ""
    k = key.strip()
    if len(k) <= 8:
        return "****"
    return f"{k[:4]}...{k[-4:]}"


def get_gemini_status(
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    *,
    oauth_creds_path: Path | None = None,
) -> dict[str, Any]:
    """Return safe Gemini configuration status (never exposes raw API keys or OAuth tokens)."""
    settings = _load_settings(settings_path)
    preferred = str(settings.get("gemini_auth_mode") or "auto").strip().lower()
    if preferred not in VALID_AUTH_MODES:
        preferred = "auto"

    oauth_info = get_browser_oauth_info(oauth_creds_path)
    agy_path = find_agy_cli()
    oauth_ready = bool(oauth_info["logged_in"] and (agy_path or oauth_creds_path is not None))
    api_key, key_source = resolve_gemini_api_key(settings_path)
    raw_model = resolve_gemini_model(settings_path)

    if preferred == "api_key" and api_key:
        active_mode = "api_key"
        source = key_source
        effective_model = _resolve_rest_api_model(raw_model)
    elif preferred == "browser_oauth" and oauth_ready:
        active_mode = "browser_oauth"
        source = "agy_cli:browser_oauth"
        effective_model = _resolve_agy_model(raw_model)
    elif oauth_ready:
        active_mode = "browser_oauth"
        source = "agy_cli:browser_oauth"
        effective_model = _resolve_agy_model(raw_model)
    elif api_key:
        active_mode = "api_key"
        source = key_source
        effective_model = _resolve_rest_api_model(raw_model)
    else:
        active_mode = "none"
        source = "missing"
        effective_model = _resolve_agy_model(raw_model) if agy_path else _resolve_rest_api_model(raw_model)

    login_state = get_browser_login_state(oauth_creds_path)
    return {
        "configured": active_mode != "none",
        "auth_mode": active_mode,
        "preferred_auth_mode": preferred,
        "source": source,
        "model": effective_model,
        "masked_key": _mask_key(api_key),
        "supported_models": list(SUPPORTED_GEMINI_MODELS),
        "browser_oauth_models": list(BROWSER_OAUTH_MODELS),
        "api_key_models": list(API_KEY_MODELS),
        "cli_installed": bool(agy_path),
        "oauth_logged_in": bool(oauth_info["logged_in"]),
        "oauth_email": oauth_info["email"],
        "login_in_progress": login_state["in_progress"],
        "login_auth_url": login_state["auth_url"],
        "login_message": login_state["message"],
        "login_error": login_state["error"],
    }


def save_gemini_settings(
    *,
    api_key: str | None = None,
    model: str | None = None,
    auth_mode: str | None = None,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
) -> Path:
    """Persist Gemini settings into settings.json while preserving unrelated keys."""
    settings = _load_settings(settings_path)
    if api_key is not None:
        cleaned_key = api_key.strip()
        if cleaned_key:
            settings["gemini_api_key"] = cleaned_key
            if auth_mode is None:
                settings["gemini_auth_mode"] = "api_key"
    if auth_mode is not None:
        cleaned_mode = auth_mode.strip().lower()
        if cleaned_mode not in VALID_AUTH_MODES:
            raise ValueError(f"Invalid Gemini auth_mode: {auth_mode!r}. Expected one of {VALID_AUTH_MODES}.")
        settings["gemini_auth_mode"] = cleaned_mode
    if model is not None:
        cleaned_model = model.strip()
        if cleaned_model:
            if not re.fullmatch(r"[A-Za-z0-9._\-]+", cleaned_model):
                raise ValueError(f"Invalid Gemini model name: {cleaned_model!r}")
            settings["gemini_model"] = cleaned_model

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return settings_path


def _extract_json_object(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        raise GeminiAPIError("Gemini returned an empty response.", code="INVALID_RESPONSE")
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
        raw = re.sub(r"\s*```$", "", raw).strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            raise GeminiAPIError("Gemini did not return valid JSON.", code="INVALID_RESPONSE")
        try:
            parsed = json.loads(m.group(0))
        except json.JSONDecodeError as exc:
            raise GeminiAPIError(f"Failed to parse Gemini JSON output: {exc}", code="INVALID_RESPONSE") from exc
    if not isinstance(parsed, dict):
        raise GeminiAPIError("Gemini JSON output must be an object.", code="INVALID_RESPONSE")
    return parsed


def _call_gemini_cli_json(
    prompt: str,
    *,
    model: str,
    system_instruction: str = "",
    timeout: int = 120,
) -> dict[str, Any]:
    """Call official @google/gemini-cli in headless JSON mode using stdin (avoids Windows arg limits)."""
    cmd_base = _resolve_gemini_cli_command()
    if not cmd_base:
        raise GeminiAPIError(
            "Gemini CLI is not installed. Run: npm.cmd install -g @google/gemini-cli",
            code="CLI_NOT_INSTALLED",
            status_code=400,
        )

    combined = f"{system_instruction}\n\n{prompt}" if system_instruction else prompt
    cmd = [
        *cmd_base,
        "--skip-trust",
        "-m",
        model,
        "--output-format",
        "json",
        "-p",
        "Follow the instructions provided on stdin and return ONLY a valid JSON object.",
    ]
    env = _clean_oauth_env()
    try:
        proc = subprocess.run(
            cmd,
            input=combined.encode("utf-8"),
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GeminiAPIError(f"Gemini CLI timed out after {timeout}s.", code="TIMEOUT") from exc
    except OSError as exc:
        raise GeminiAPIError(f"Failed to execute Gemini CLI: {exc}", code="CLI_ERROR") from exc

    stdout_text = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        detail = (stderr_text or stdout_text or f"exit code {proc.returncode}")[-320:]
        low = detail.lower()
        if any(tok in low for tok in ("auth", "login", "credential", "unauthenticated", "oauth")):
            raise GeminiAPIError(
                f"Gemini Google sign-in expired or missing. Click 'Sign in with Google (Browser Auth)' to reconnect. ({detail})",
                code="MISSING_GEMINI_KEY",
                status_code=400,
            )
        raise GeminiAPIError(f"Gemini CLI error: {detail}", code="CLI_ERROR")

    envelope = _extract_json_object(stdout_text)
    if envelope.get("error"):
        err_val = envelope["error"]
        msg = err_val.get("message") if isinstance(err_val, dict) else str(err_val)
        raise GeminiAPIError(f"Gemini CLI returned an error: {msg}", code="CLI_ERROR")

    response_text = envelope.get("response")
    if isinstance(response_text, dict):
        return response_text
    return _extract_json_object(str(response_text or ""))


def _call_gemini_json(
    prompt: str,
    *,
    api_key: str,
    model: str,
    system_instruction: str = "",
    timeout: int = 60,
) -> dict[str, Any]:
    url = f"{GEMINI_API_BASE}/models/{urllib.parse.quote(model, safe='.-_')}:generateContent?key={urllib.parse.quote(api_key)}"
    payload: dict[str, Any] = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.35,
            "responseMimeType": "application/json",
        },
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            resp_data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        err_detail = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
            err_json = json.loads(err_body)
            err_detail = str((err_json.get("error") or {}).get("message") or err_body[:240])
        except Exception:
            err_detail = exc.reason or f"HTTP {exc.code}"
        raise GeminiAPIError(
            f"Gemini API error ({exc.code}): {err_detail}",
            code=f"HTTP_{exc.code}",
            status_code=int(exc.code),
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise GeminiAPIError(f"Network error calling Gemini API: {exc}", code="NETWORK_ERROR") from exc
    except json.JSONDecodeError as exc:
        raise GeminiAPIError(f"Invalid JSON envelope from Gemini API: {exc}", code="INVALID_RESPONSE") from exc

    candidates = resp_data.get("candidates") or []
    if not candidates or not isinstance(candidates[0], dict):
        block = (resp_data.get("promptFeedback") or {}).get("blockReason")
        reason = f" (blocked: {block})" if block else ""
        raise GeminiAPIError(f"Gemini returned no candidates{reason}.", code="INVALID_RESPONSE")

    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict))
    return _extract_json_object(text)


def _call_agy_cli_json(
    prompt: str,
    *,
    model: str,
    system_instruction: str = "",
    timeout: int = 120,
) -> dict[str, Any]:
    """Call official Google Antigravity CLI (`agy.exe`) in headless JSON mode using an isolated temp cwd."""
    agy_exe = find_agy_cli()
    if not agy_exe:
        raise GeminiAPIError(
            "Antigravity CLI (agy) was not found. Install Google Antigravity or use an API key under Advanced.",
            code="CLI_NOT_INSTALLED",
            status_code=400,
        )

    agy_model = _resolve_agy_model(model)
    prefix = (
        "IMPORTANT: Do NOT call any tools, do NOT read or modify files, and do NOT browse the web. "
        "Answer strictly from the provided text and return ONLY a single valid JSON object with no markdown code fences.\n\n"
    )
    body = f"{system_instruction}\n\n{prompt}" if system_instruction else prompt
    combined = f"{prefix}{body}"
    if len(combined) > _MAX_AGY_PROMPT_CHARS:
        combined = combined[:_MAX_AGY_PROMPT_CHARS]

    scratch_cwd = Path(tempfile.gettempdir()) / "ai-job-finder-agy-cwd"
    scratch_cwd.mkdir(parents=True, exist_ok=True)
    effective_timeout = max(int(timeout), 90)

    try:
        proc = subprocess.run(
            [
                agy_exe,
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--model",
                agy_model,
                "--print-timeout",
                f"{effective_timeout}s",
                "--print",
                combined,
            ],
            capture_output=True,
            timeout=effective_timeout + 15,
            cwd=str(scratch_cwd),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GeminiAPIError(f"Antigravity CLI timed out after {effective_timeout}s.", code="TIMEOUT") from exc
    except OSError as exc:
        raise GeminiAPIError(f"Failed to execute Antigravity CLI: {exc}", code="CLI_ERROR") from exc

    stdout_text = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    stderr_text = (proc.stderr or b"").decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        detail = (stderr_text or stdout_text or f"exit code {proc.returncode}")[-320:]
        low = detail.lower()
        if any(tok in low for tok in ("sign in", "login", "auth", "credential", "unauthenticated", "oauth")):
            _invalidate_oauth_status_cache()
            raise GeminiAPIError(
                f"Google sign-in expired or missing. Click 'Sign in with Google (Browser Auth)' to reconnect. ({detail})",
                code="MISSING_GEMINI_KEY",
                status_code=400,
            )
        raise GeminiAPIError(f"Antigravity CLI error: {detail}", code="CLI_ERROR")

    envelope = _extract_json_object(stdout_text)
    if str(envelope.get("status") or "").upper() == "ERROR" or envelope.get("error"):
        err_val = envelope.get("error")
        msg = err_val.get("message") if isinstance(err_val, dict) else str(err_val or "unknown error")
        low = msg.lower()
        if any(tok in low for tok in ("sign in", "login", "auth", "credential", "unauthenticated", "oauth")):
            _invalidate_oauth_status_cache()
            raise GeminiAPIError(
                f"Google sign-in expired or missing. Click 'Sign in with Google (Browser Auth)' to reconnect. ({msg})",
                code="MISSING_GEMINI_KEY",
                status_code=400,
            )
        raise GeminiAPIError(f"Antigravity CLI returned an error: {msg}", code="CLI_ERROR")

    response_text = envelope.get("response")
    if isinstance(response_text, dict):
        return response_text
    return _extract_json_object(str(response_text or ""))


def _call_gemini_llm_json(
    prompt: str,
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    system_instruction: str = "",
    timeout: int = 90,
) -> dict[str, Any]:
    """Dispatch JSON generation to Browser OAuth (Gemini CLI) or optional API Key REST endpoint."""
    status = get_gemini_status(settings_path)
    mode = status["auth_mode"]
    model = status["model"]

    if mode == "browser_oauth":
        return _call_agy_cli_json(
            prompt,
            model=model,
            system_instruction=system_instruction,
            timeout=max(timeout, 120),
        )

    if mode == "api_key":
        api_key, _src = resolve_gemini_api_key(settings_path)
        if api_key:
            return _call_gemini_json(
                prompt,
                api_key=api_key,
                model=model,
                system_instruction=system_instruction,
                timeout=timeout,
            )

    raise GeminiAPIError(
        "Gemini is not connected. Click 'Sign in with Google (Browser Auth)' above (no API key needed), "
        "or save an optional API key under Advanced.",
        code="MISSING_GEMINI_KEY",
        status_code=400,
    )


def _str_list(val: Any, limit: int = 40) -> list[str]:
    if not isinstance(val, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in val:
        s = str(item or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
            if len(out) >= limit:
                break
    return out


def analyze_resume_with_gemini(
    raw_text: str,
    *,
    source_file: str = "uploaded_resume",
    settings_path: Path = DEFAULT_SETTINGS_PATH,
) -> tuple[ResumeProfile, str]:
    """Analyze resume text with Gemini LLM and merge into an enriched ResumeProfile."""
    system_instruction = (
        "You are an expert technical recruiter and resume parser for Israeli & global high-tech roles. "
        "Extract accurate structured JSON strictly matching the requested schema. Do not invent facts."
    )
    prompt = (
        "Analyze this candidate resume and return ONLY a JSON object with these keys:\n"
        "- candidate_name (string)\n"
        "- seniority (one of: Intern, Junior, Mid, Senior, Staff, Lead, Principal, Manager, Director)\n"
        "- years_experience (integer or null)\n"
        "- titles (array of strings, up to 8 current/past/target job titles)\n"
        "- skills (array of strings, canonical technical/leadership skills, up to 45)\n"
        "- domains (array of strings, e.g. Software Engineering, Backend, AI / ML, Cybersecurity, Data, DevOps / Cloud)\n"
        "- locations (array of strings, preferred/current cities or Remote)\n"
        "- work_modes (array of strings from: Remote, Hybrid, On-site)\n"
        "- has_metrics (boolean)\n"
        "- has_summary (boolean)\n"
        "- has_links (boolean)\n"
        "- summary (string, 2-3 sentence recruiter assessment of the candidate's strengths & best-fit roles)\n\n"
        f"RESUME TEXT:\n{raw_text[:14000]}"
    )

    ai = _call_gemini_llm_json(
        prompt,
        settings_path=settings_path,
        system_instruction=system_instruction,
        timeout=60,
    )

    baseline = parse_resume_text(raw_text, source_file=source_file)

    merged_skills: list[str] = []
    seen_skills: set[str] = set()
    for raw_s in _str_list(ai.get("skills"), limit=50) + baseline.skills:
        norm = normalize_skill_name(raw_s) or raw_s
        if norm and norm.lower() not in seen_skills:
            seen_skills.add(norm.lower())
            merged_skills.append(norm)

    merged_titles: list[str] = []
    seen_titles: set[str] = set()
    for t in _str_list(ai.get("titles"), limit=10) + baseline.titles:
        if t.lower() not in seen_titles:
            seen_titles.add(t.lower())
            merged_titles.append(t)

    merged_domains: list[str] = []
    seen_domains: set[str] = set()
    for d in _str_list(ai.get("domains"), limit=10) + baseline.domains:
        if d.lower() not in seen_domains:
            seen_domains.add(d.lower())
            merged_domains.append(d)

    merged_locations = _str_list(ai.get("locations"), limit=6) or baseline.locations
    valid_modes = {"remote", "hybrid", "on-site"}
    ai_modes = [m for m in _str_list(ai.get("work_modes"), limit=3) if m.lower() in valid_modes]
    merged_modes = ai_modes or baseline.work_modes

    years_val = ai.get("years_experience")
    years_exp: int | None
    try:
        years_exp = int(years_val) if years_val is not None else baseline.years_experience
        if years_exp is not None and (years_exp < 0 or years_exp > 60):
            years_exp = baseline.years_experience
    except (TypeError, ValueError):
        years_exp = baseline.years_experience

    candidate_name = str(ai.get("candidate_name") or "").strip() or baseline.candidate_name
    seniority = str(ai.get("seniority") or "").strip() or baseline.seniority
    ai_summary = str(ai.get("summary") or "").strip()

    profile = ResumeProfile(
        source_file=source_file,
        candidate_name=candidate_name,
        raw_text=raw_text[:8000],
        skills=merged_skills,
        titles=merged_titles,
        seniority=seniority,
        years_experience=years_exp,
        domains=merged_domains,
        locations=merged_locations,
        work_modes=merged_modes,
        has_metrics=bool(ai.get("has_metrics", baseline.has_metrics)) or baseline.has_metrics,
        has_summary=bool(ai.get("has_summary", baseline.has_summary)) or baseline.has_summary,
        has_links=bool(ai.get("has_links", baseline.has_links)) or baseline.has_links,
        word_count=baseline.word_count,
        linkedin_headline=baseline.linkedin_headline,
    )
    return profile, ai_summary


def _sanitize_section(raw: Any, *, language: str, direction: str, rank: int) -> PrepSectionContent:
    sec = raw if isinstance(raw, dict) else {}

    gap_plan: list[dict[str, str]] = []
    for item in (sec.get("gap_plan") or [])[:6]:
        if isinstance(item, dict):
            gap_plan.append(
                {
                    "skill": str(item.get("skill") or "Domain Context").strip(),
                    "reason": str(item.get("reason") or "").strip(),
                    "prep_action": str(item.get("prep_action") or "").strip(),
                }
            )

    tech_qs: list[dict[str, str]] = []
    for item in (sec.get("technical_questions") or [])[:8]:
        if isinstance(item, dict) and item.get("question"):
            tech_qs.append(
                {
                    "topic": str(item.get("topic") or "Architecture").strip(),
                    "question": str(item.get("question") or "").strip(),
                    "focus": str(item.get("focus") or "").strip(),
                }
            )

    beh_qs: list[dict[str, str]] = []
    for item in (sec.get("behavioral_questions") or [])[:5]:
        if isinstance(item, dict) and item.get("question"):
            beh_qs.append(
                {
                    "question": str(item.get("question") or "").strip(),
                    "star_tip": str(item.get("star_tip") or "").strip(),
                }
            )

    checklist: list[dict[str, str]] = []
    for idx, item in enumerate((sec.get("readiness_checklist") or [])[:10], start=1):
        if isinstance(item, dict) and item.get("task"):
            checklist.append(
                {
                    "id": str(item.get("id") or f"r{rank}-{language}-{idx}").strip(),
                    "day": str(item.get("day") or f"Day {(idx + 1) // 2}").strip(),
                    "category": str(item.get("category") or "Prep").strip(),
                    "task": str(item.get("task") or "").strip(),
                }
            )

    return PrepSectionContent(
        language=language,
        direction=direction,
        executive_summary=str(sec.get("executive_summary") or "").strip(),
        match_pitch=str(sec.get("match_pitch") or "").strip(),
        strengths=_str_list(sec.get("strengths"), limit=6),
        gap_plan=gap_plan,
        technical_questions=tech_qs,
        behavioral_questions=beh_qs,
        questions_for_interviewer=_str_list(sec.get("questions_for_interviewer"), limit=6),
        readiness_checklist=checklist,
    )


def generate_interview_prep_with_gemini(
    matched: MatchedJob,
    resume: ResumeProfile,
    *,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
) -> InterviewPrepPlan:
    """Generate a deeply tailored bilingual EN + HE interview prep plan using Gemini LLM."""
    job = matched.job

    system_instruction = (
        "You are a senior Israeli high-tech engineering hiring manager and interview coach. "
        "Generate deeply tailored, practical, company- and role-specific bilingual interview preparation "
        "in both English (`en`) and natural, idiomatic Israeli-tech Hebrew (`he`). Return ONLY valid JSON."
    )
    schema_desc = """
Return a JSON object with exactly two top-level keys: "en" and "he".
Each of "en" and "he" must have these exact keys:
- "executive_summary": string (2-3 crisp sentences tailored to this exact role & candidate)
- "match_pitch": string (60-second spoken self-introduction pitch tailored to this role & company)
- "strengths": array of 4 concise strings connecting candidate resume strengths to job needs
- "gap_plan": array of 2-4 objects {"skill": string, "reason": string, "prep_action": string}
- "technical_questions": array of 5 role-specific objects {"topic": string, "question": string, "focus": string}
- "behavioral_questions": array of 3 objects {"question": string, "star_tip": string}
- "questions_for_interviewer": array of 4 sharp, company-specific questions
- "readiness_checklist": array of 7 actionable objects {"id": string, "day": string, "category": string, "task": string}
"""
    context_payload = {
        "candidate": {
            "name": resume.candidate_name,
            "seniority": resume.seniority,
            "years_experience": resume.years_experience,
            "titles": resume.titles[:8],
            "skills": resume.skills[:40],
            "domains": resume.domains[:8],
            "resume_excerpt": (resume.raw_text or "")[:6000],
        },
        "target_job": {
            "rank": matched.rank,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "work_mode": job.work_mode,
            "seniority": job.seniority,
            "field": job.field,
            "tech_stack": job.tech_stack[:30],
            "description": (job.description or job.snippet or "")[:4000],
            "match_score": matched.match_score,
            "matched_skills": matched.matched_skills[:20],
            "missing_skills": matched.missing_skills[:15],
            "match_reasons": matched.match_reasons[:6],
        },
    }
    prompt = f"{schema_desc}\n\nCONTEXT:\n{json.dumps(context_payload, ensure_ascii=False)}"

    ai = _call_gemini_llm_json(
        prompt,
        settings_path=settings_path,
        system_instruction=system_instruction,
        timeout=90,
    )

    slug = make_ascii_slug(job.company, job.title, max_len=40)
    en_filename = f"prep/job-{matched.rank}-{slug}-en.html"
    he_filename = f"prep/job-{matched.rank}-{slug}-he.html"
    matched.prep_en_path = en_filename
    matched.prep_he_path = he_filename

    return InterviewPrepPlan(
        rank=matched.rank,
        slug=slug,
        job_id=job.id,
        job_title=job.title,
        company=job.company,
        match_score=matched.match_score,
        source=job.source,
        en_filename=en_filename,
        he_filename=he_filename,
        en=_sanitize_section(ai.get("en"), language="en", direction="ltr", rank=matched.rank),
        he=_sanitize_section(ai.get("he"), language="he", direction="rtl", rank=matched.rank),
    )
