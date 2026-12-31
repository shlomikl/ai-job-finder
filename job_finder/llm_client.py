"""Unified multi-LLM client supporting Google Gemini, Anthropic Claude, OpenAI GPT, and OpenAI-compatible APIs."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

_SECURITY_LOG = logging.getLogger("job_finder.security")
_METADATA_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",
        "metadata",
        "instance-data",
        "169.254.169.254",
        "fd00:ec2::254",
    }
)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")

from job_finder.gemini_client import (
    API_KEY_MODELS as GEMINI_API_KEY_MODELS,
    BROWSER_OAUTH_MODELS as GEMINI_BROWSER_OAUTH_MODELS,
    DEFAULT_SETTINGS_PATH,
    GeminiAPIError,
    _call_gemini_llm_json,
    _extract_json_object,
    _load_settings,
    _mask_key,
    _sanitize_section,
    _str_list,
    analyze_resume_with_gemini,
    generate_interview_prep_with_gemini,
    get_gemini_status,
    save_gemini_settings,
)
from job_finder.interview_prep import make_ascii_slug
from job_finder.models import (
    InterviewPrepPlan,
    MatchedJob,
    ResumeProfile,
)
from job_finder.resume_parser import normalize_skill_name, parse_resume_text

# Alias so existing callers catching GeminiAPIError also catch multi-LLM errors
LLMAPIError = GeminiAPIError

SUPPORTED_PROVIDERS = ("gemini", "claude", "openai", "openai_compatible")
PROVIDER_LABELS: dict[str, str] = {
    "gemini": "Google Gemini",
    "claude": "Anthropic Claude",
    "openai": "OpenAI GPT",
    "openai_compatible": "OpenAI-Compatible (Ollama / OpenRouter / Custom)",
}

CLAUDE_MODELS = (
    "claude-sonnet-4-20250514",
    "claude-opus-4-20250514",
    "claude-3-7-sonnet-latest",
    "claude-3-5-sonnet-latest",
    "claude-3-5-haiku-latest",
)
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-20250514"
DEFAULT_CLAUDE_API_BASE = "https://api.anthropic.com"

OPENAI_MODELS = (
    "gpt-4o",
    "gpt-4o-mini",
    "gpt-4.1",
    "gpt-4.1-mini",
    "o3-mini",
)
DEFAULT_OPENAI_MODEL = "gpt-4o"
DEFAULT_OPENAI_API_BASE = "https://api.openai.com/v1"

OPENAI_COMPATIBLE_MODELS = (
    "llama3.1",
    "qwen2.5",
    "mistral",
    "gpt-4o-mini",
)
DEFAULT_OPENAI_COMPATIBLE_MODEL = "llama3.1"

_TLS_CONTEXT = ssl.create_default_context()
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/\-]+$")


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_local: bool) -> bool:
    # Always block link-local (cloud metadata), multicast, unspecified, reserved
    if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified or ip_obj.is_reserved:
        return True
    if not allow_local:
        if ip_obj.is_loopback or ip_obj.is_private:
            return True
        if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_NET:
            return True
    return False


def _validate_base_url(url: str, *, label: str = "base_url", allow_local: bool | None = None) -> str:
    cleaned = (url or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Invalid {label}: {url!r} (must be http:// or https://).")
    if parsed.username or parsed.password:
        raise ValueError(f"Invalid {label}: embedded credentials in URL are not allowed.")

    if allow_local is None:
        raw_env = (os.environ.get("JOB_FINDER_ALLOW_LOCAL_LLM_URLS") or "").strip().lower()
        eff_allow_local = raw_env not in {"0", "false", "no", "off"}
    else:
        eff_allow_local = bool(allow_local)

    hostname = parsed.hostname.strip().lower().rstrip(".")
    if hostname in _METADATA_HOSTNAMES:
        _SECURITY_LOG.warning("event=ssrf_blocked label=%s reason=metadata_host host=%s", label, hostname)
        raise ValueError(f"Blocked {label}: cloud metadata host is not allowed.")

    if not eff_allow_local:
        if scheme != "https":
            raise ValueError(f"Invalid {label}: HTTPS is required when local LLM URLs are disabled.")
        if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".local"):
            _SECURITY_LOG.warning("event=ssrf_blocked label=%s reason=localhost host=%s", label, hostname)
            raise ValueError(f"Blocked {label}: local/private LLM URLs are disabled by SSRF policy.")

    try:
        ip_literal = ipaddress.ip_address(hostname)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        if _is_forbidden_ip(ip_literal, allow_local=eff_allow_local):
            _SECURITY_LOG.warning("event=ssrf_blocked label=%s reason=restricted_ip ip=%s", label, ip_literal)
            raise ValueError(f"Blocked {label}: target IP address is restricted by SSRF policy.")
        return cleaned

    # Best-effort DNS check (never break offline mocked tests on DNS lookup failure)
    try:
        addr_infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except OSError:
        addr_infos = []
    for info in addr_infos:
        try:
            resolved_ip = ipaddress.ip_address(info[4][0])
        except (IndexError, ValueError):
            continue
        if _is_forbidden_ip(resolved_ip, allow_local=eff_allow_local):
            _SECURITY_LOG.warning(
                "event=ssrf_blocked label=%s reason=dns_restricted_ip host=%s ip=%s",
                label,
                hostname,
                resolved_ip,
            )
            raise ValueError(f"Blocked {label}: hostname resolves to a restricted IP address.")

    return cleaned


def _read_plain_key_file(raw_path: str, env_names: tuple[str, ...]) -> str | None:
    p = Path(raw_path).expanduser()
    if not p.exists() or not p.is_file():
        return None
    try:
        content = p.read_text(encoding="utf-8-sig").strip()
    except OSError:
        return None
    if not content:
        return None
    if content.startswith("{"):
        try:
            obj = json.loads(content)
            if isinstance(obj, dict):
                for key in (*env_names, "api_key", "apiKey", "key"):
                    val = str(obj.get(key) or "").strip()
                    if val:
                        return val
        except json.JSONDecodeError:
            pass
    for line in content.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if "=" in s:
            k, v = s.split("=", 1)
            if k.strip().upper() in {n.upper() for n in (*env_names, "API_KEY")}:
                cleaned = v.strip().strip('"').strip("'")
                if cleaned:
                    return cleaned
        else:
            return s.strip('"').strip("'")
    return None


def resolve_claude_api_key(settings_path: Path = DEFAULT_SETTINGS_PATH) -> tuple[str | None, str]:
    for env_name in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val, f"env:{env_name}"
    env_file = (os.environ.get("ANTHROPIC_API_KEY_FILE") or "").strip()
    if env_file:
        val = _read_plain_key_file(env_file, ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"))
        if val:
            return val, "env:ANTHROPIC_API_KEY_FILE"
    settings = _load_settings(settings_path)
    cfg_file = str(settings.get("anthropic_api_key_file") or settings.get("claude_api_key_file") or "").strip()
    if cfg_file:
        val = _read_plain_key_file(cfg_file, ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"))
        if val:
            return val, "settings:anthropic_api_key_file"
    cfg_key = str(settings.get("anthropic_api_key") or settings.get("claude_api_key") or "").strip()
    if cfg_key:
        return cfg_key, "settings:anthropic_api_key"
    return None, "missing"


def resolve_openai_api_key(settings_path: Path = DEFAULT_SETTINGS_PATH) -> tuple[str | None, str]:
    env_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
    if env_key:
        return env_key, "env:OPENAI_API_KEY"
    env_file = (os.environ.get("OPENAI_API_KEY_FILE") or "").strip()
    if env_file:
        val = _read_plain_key_file(env_file, ("OPENAI_API_KEY",))
        if val:
            return val, "env:OPENAI_API_KEY_FILE"
    settings = _load_settings(settings_path)
    cfg_file = str(settings.get("openai_api_key_file") or "").strip()
    if cfg_file:
        val = _read_plain_key_file(cfg_file, ("OPENAI_API_KEY",))
        if val:
            return val, "settings:openai_api_key_file"
    cfg_key = str(settings.get("openai_api_key") or "").strip()
    if cfg_key:
        return cfg_key, "settings:openai_api_key"
    return None, "missing"


def resolve_openai_compatible_api_key(settings_path: Path = DEFAULT_SETTINGS_PATH) -> tuple[str | None, str]:
    env_key = (os.environ.get("LLM_CUSTOM_API_KEY") or "").strip()
    if env_key:
        return env_key, "env:LLM_CUSTOM_API_KEY"
    settings = _load_settings(settings_path)
    cfg_file = str(settings.get("openai_compatible_api_key_file") or "").strip()
    if cfg_file:
        val = _read_plain_key_file(cfg_file, ("LLM_CUSTOM_API_KEY", "OPENAI_API_KEY"))
        if val:
            return val, "settings:openai_compatible_api_key_file"
    cfg_key = str(settings.get("openai_compatible_api_key") or "").strip()
    if cfg_key:
        return cfg_key, "settings:openai_compatible_api_key"
    return None, "optional"


def resolve_claude_base_url(settings_path: Path = DEFAULT_SETTINGS_PATH) -> str:
    env_url = (os.environ.get("ANTHROPIC_BASE_URL") or "").strip()
    if env_url:
        return _validate_base_url(env_url, label="ANTHROPIC_BASE_URL")
    settings = _load_settings(settings_path)
    cfg_url = str(settings.get("anthropic_base_url") or settings.get("claude_base_url") or "").strip()
    if cfg_url:
        return _validate_base_url(cfg_url, label="anthropic_base_url")
    return DEFAULT_CLAUDE_API_BASE


def resolve_openai_base_url(settings_path: Path = DEFAULT_SETTINGS_PATH) -> str:
    env_url = (os.environ.get("OPENAI_BASE_URL") or "").strip()
    if env_url:
        return _validate_base_url(env_url, label="OPENAI_BASE_URL")
    settings = _load_settings(settings_path)
    cfg_url = str(settings.get("openai_base_url") or "").strip()
    if cfg_url:
        return _validate_base_url(cfg_url, label="openai_base_url")
    return DEFAULT_OPENAI_API_BASE


def resolve_openai_compatible_base_url(settings_path: Path = DEFAULT_SETTINGS_PATH) -> str:
    env_url = (os.environ.get("LLM_CUSTOM_BASE_URL") or "").strip()
    if env_url:
        return _validate_base_url(env_url, label="LLM_CUSTOM_BASE_URL")
    settings = _load_settings(settings_path)
    cfg_url = str(settings.get("openai_compatible_base_url") or "").strip()
    if cfg_url:
        return _validate_base_url(cfg_url, label="openai_compatible_base_url")
    return ""


def resolve_active_provider(settings_path: Path = DEFAULT_SETTINGS_PATH) -> str:
    """Resolve active LLM provider: LLM_PROVIDER env -> settings.json llm_provider -> 'gemini'."""
    env_prov = (os.environ.get("LLM_PROVIDER") or "").strip().lower()
    if env_prov in SUPPORTED_PROVIDERS:
        return env_prov
    settings = _load_settings(settings_path)
    cfg_prov = str(settings.get("llm_provider") or "").strip().lower()
    if cfg_prov in SUPPORTED_PROVIDERS:
        return cfg_prov
    return "gemini"


def _resolve_provider_model(provider: str, settings: dict[str, Any]) -> str:
    if provider == "claude":
        return (
            (os.environ.get("ANTHROPIC_MODEL") or os.environ.get("CLAUDE_MODEL") or "").strip()
            or str(settings.get("claude_model") or "").strip()
            or DEFAULT_CLAUDE_MODEL
        )
    if provider == "openai":
        return (
            (os.environ.get("OPENAI_MODEL") or "").strip()
            or str(settings.get("openai_model") or "").strip()
            or DEFAULT_OPENAI_MODEL
        )
    if provider == "openai_compatible":
        return (
            (os.environ.get("LLM_CUSTOM_MODEL") or "").strip()
            or str(settings.get("openai_compatible_model") or "").strip()
            or DEFAULT_OPENAI_COMPATIBLE_MODEL
        )
    return str(settings.get("gemini_model") or "").strip()


def get_llm_status(
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    *,
    oauth_creds_path: Path | None = None,
) -> dict[str, Any]:
    """Return safe status summary across all supported LLM providers (never exposes raw keys)."""
    settings = _load_settings(settings_path)
    active = resolve_active_provider(settings_path)

    gemini_status = get_gemini_status(settings_path, oauth_creds_path=oauth_creds_path)
    claude_key, claude_src = resolve_claude_api_key(settings_path)
    openai_key, openai_src = resolve_openai_api_key(settings_path)
    compat_key, compat_src = resolve_openai_compatible_api_key(settings_path)

    claude_base = resolve_claude_base_url(settings_path)
    openai_base = resolve_openai_base_url(settings_path)
    compat_base = resolve_openai_compatible_base_url(settings_path)

    claude_model = _resolve_provider_model("claude", settings)
    openai_model = _resolve_provider_model("openai", settings)
    compat_model = _resolve_provider_model("openai_compatible", settings)

    providers: dict[str, dict[str, Any]] = {
        "gemini": {
            "id": "gemini",
            "label": PROVIDER_LABELS["gemini"],
            **gemini_status,
            "models": list(GEMINI_BROWSER_OAUTH_MODELS) + list(GEMINI_API_KEY_MODELS),
            "key_source": gemini_status.get("source", "missing"),
            "base_url": "",
        },
        "claude": {
            "id": "claude",
            "label": PROVIDER_LABELS["claude"],
            "configured": bool(claude_key),
            "model": claude_model,
            "models": list(CLAUDE_MODELS),
            "masked_key": _mask_key(claude_key),
            "key_source": claude_src,
            "base_url": claude_base,
        },
        "openai": {
            "id": "openai",
            "label": PROVIDER_LABELS["openai"],
            "configured": bool(openai_key),
            "model": openai_model,
            "models": list(OPENAI_MODELS),
            "masked_key": _mask_key(openai_key),
            "key_source": openai_src,
            "base_url": openai_base,
        },
        "openai_compatible": {
            "id": "openai_compatible",
            "label": PROVIDER_LABELS["openai_compatible"],
            "configured": bool(compat_base),
            "model": compat_model,
            "models": list(OPENAI_COMPATIBLE_MODELS),
            "masked_key": _mask_key(compat_key),
            "key_source": compat_src,
            "base_url": compat_base,
        },
    }

    cur = providers[active]
    return {
        "active_provider": active,
        "active_label": PROVIDER_LABELS[active],
        "configured": bool(cur["configured"]),
        "model": str(cur["model"]),
        "masked_key": str(cur.get("masked_key") or ""),
        "key_source": str(cur.get("key_source") or "missing"),
        "base_url": str(cur.get("base_url") or ""),
        "supported_providers": list(SUPPORTED_PROVIDERS),
        "providers": providers,
    }


def save_llm_settings(
    *,
    provider: str | None = None,
    api_key: str | None = None,
    api_key_file: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    auth_mode: str | None = None,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    allow_local_urls: bool | None = None,
) -> Path:
    """Persist multi-LLM configuration into settings.json while preserving unrelated keys."""
    target_provider = (provider or resolve_active_provider(settings_path)).strip().lower()
    if target_provider not in SUPPORTED_PROVIDERS:
        raise ValueError(f"Unsupported LLM provider {provider!r}. Expected one of {SUPPORTED_PROVIDERS}.")

    if target_provider == "gemini" and (api_key is not None or auth_mode is not None or model is not None):
        save_gemini_settings(
            api_key=api_key,
            model=model,
            auth_mode=auth_mode,
            settings_path=settings_path,
        )

    settings = _load_settings(settings_path)
    if provider is not None:
        settings["llm_provider"] = target_provider

    cleaned_model = (model or "").strip() if model is not None else None
    if cleaned_model:
        if not _MODEL_NAME_RE.fullmatch(cleaned_model):
            raise ValueError(f"Invalid model name: {cleaned_model!r}")

    cleaned_base_url = (
        _validate_base_url(base_url, label="base_url", allow_local=allow_local_urls)
        if (base_url is not None and base_url.strip())
        else None
    )
    cleaned_key = api_key.strip() if api_key is not None else ""
    cleaned_key_file = api_key_file.strip() if api_key_file is not None else ""

    if target_provider == "claude":
        if cleaned_key:
            settings["anthropic_api_key"] = cleaned_key
        if cleaned_key_file:
            settings["anthropic_api_key_file"] = cleaned_key_file
        if cleaned_model:
            settings["claude_model"] = cleaned_model
        if cleaned_base_url:
            settings["anthropic_base_url"] = cleaned_base_url
    elif target_provider == "openai":
        if cleaned_key:
            settings["openai_api_key"] = cleaned_key
        if cleaned_key_file:
            settings["openai_api_key_file"] = cleaned_key_file
        if cleaned_model:
            settings["openai_model"] = cleaned_model
        if cleaned_base_url:
            settings["openai_base_url"] = cleaned_base_url
    elif target_provider == "openai_compatible":
        if cleaned_key:
            settings["openai_compatible_api_key"] = cleaned_key
        if cleaned_key_file:
            settings["openai_compatible_api_key_file"] = cleaned_key_file
        if cleaned_model:
            settings["openai_compatible_model"] = cleaned_model
        if base_url is not None:
            settings["openai_compatible_base_url"] = cleaned_base_url or ""
    elif target_provider == "gemini" and cleaned_key_file:
        settings["gemini_api_key_file"] = cleaned_key_file

    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    if os.name != "nt":
        try:
            os.chmod(settings_path, 0o600)
        except OSError:
            pass
    return settings_path


def _parse_http_error_message(raw_body: str, status_code: int) -> str:
    msg = raw_body.strip() or f"HTTP {status_code}"
    if raw_body.strip().startswith("{"):
        try:
            obj = json.loads(raw_body)
            err = obj.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if isinstance(err, str) and err.strip():
                return err.strip()
            if obj.get("message"):
                return str(obj["message"])
        except json.JSONDecodeError:
            pass
    return msg[:500]


def _call_claude_json(
    prompt: str,
    *,
    api_key: str,
    model: str = DEFAULT_CLAUDE_MODEL,
    system_instruction: str = "",
    base_url: str = DEFAULT_CLAUDE_API_BASE,
    timeout: int = 90,
) -> dict[str, Any]:
    """Call Anthropic Claude Messages API (`/v1/messages`) and parse a JSON object response."""
    clean_base = _validate_base_url(base_url, label="ANTHROPIC_BASE_URL")
    url = f"{clean_base}/v1/messages"
    body: dict[str, Any] = {
        "model": model or DEFAULT_CLAUDE_MODEL,
        "max_tokens": 4096,
        "temperature": 0.2,
        "messages": [{"role": "user", "content": prompt}],
    }
    sys_prompt = (system_instruction or "").strip()
    if sys_prompt:
        body["system"] = sys_prompt

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "User-Agent": "ai-job-finder/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        exc.close()
        detail = _parse_http_error_message(err_body, exc.code)
        raise LLMAPIError(f"Claude API HTTP {exc.code}: {detail}", code="CLAUDE_API_ERROR", status_code=exc.code) from exc
    except urllib.error.URLError as exc:
        raise LLMAPIError(f"Network error contacting Claude API: {exc.reason}", code="NETWORK_ERROR") from exc

    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMAPIError(f"Invalid JSON envelope from Claude API: {exc}", code="INVALID_RESPONSE") from exc

    blocks = envelope.get("content") or []
    texts = [
        str(b.get("text") or "")
        for b in blocks
        if isinstance(b, dict) and b.get("type") == "text"
    ]
    return _extract_json_object("\n".join(texts))


def _call_openai_json(
    prompt: str,
    *,
    api_key: str | None,
    model: str = DEFAULT_OPENAI_MODEL,
    system_instruction: str = "",
    base_url: str = DEFAULT_OPENAI_API_BASE,
    timeout: int = 90,
    require_key: bool = True,
) -> dict[str, Any]:
    """Call OpenAI or OpenAI-compatible Chat Completions API and parse a JSON object response."""
    if require_key and not api_key:
        raise LLMAPIError(
            "OpenAI API key is not configured. Set OPENAI_API_KEY or configure it in the UI.",
            code="MISSING_LLM_KEY",
            status_code=400,
        )
    clean_base = _validate_base_url(base_url, label="OPENAI_BASE_URL")
    url = clean_base if clean_base.endswith("/chat/completions") else f"{clean_base}/chat/completions"

    messages: list[dict[str, str]] = []
    if system_instruction and system_instruction.strip():
        messages.append({"role": "system", "content": system_instruction.strip()})
    messages.append({"role": "user", "content": prompt})

    effective_model = model or DEFAULT_OPENAI_MODEL
    body: dict[str, Any] = {
        "model": effective_model,
        "messages": messages,
        "response_format": {"type": "json_object"},
    }
    # Reasoning models (o1 / o3) reject custom temperature values
    if not effective_model.lower().startswith(("o1", "o3")):
        body["temperature"] = 0.2

    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "ai-job-finder/1.0",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        exc.close()
        detail = _parse_http_error_message(err_body, exc.code)
        raise LLMAPIError(f"OpenAI API HTTP {exc.code}: {detail}", code="OPENAI_API_ERROR", status_code=exc.code) from exc
    except urllib.error.URLError as exc:
        raise LLMAPIError(f"Network error contacting OpenAI API: {exc.reason}", code="NETWORK_ERROR") from exc

    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMAPIError(f"Invalid JSON envelope from OpenAI API: {exc}", code="INVALID_RESPONSE") from exc

    choices = envelope.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise LLMAPIError("OpenAI API returned no choices.", code="INVALID_RESPONSE")
    content = (choices[0].get("message") or {}).get("content")
    return _extract_json_object(str(content or ""))


def call_llm_json(
    prompt: str,
    *,
    provider: str | None = None,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    system_instruction: str = "",
    timeout: int = 90,
) -> dict[str, Any]:
    """Dispatch JSON generation to the selected/active LLM provider."""
    active = (provider or resolve_active_provider(settings_path)).strip().lower()
    if active not in SUPPORTED_PROVIDERS:
        raise LLMAPIError(f"Unsupported LLM provider: {active!r}", code="INVALID_PROVIDER", status_code=400)

    if active == "gemini":
        return _call_gemini_llm_json(
            prompt,
            settings_path=settings_path,
            system_instruction=system_instruction,
            timeout=timeout,
        )

    settings = _load_settings(settings_path)
    model = _resolve_provider_model(active, settings)

    if active == "claude":
        api_key, _src = resolve_claude_api_key(settings_path)
        if not api_key:
            raise LLMAPIError(
                "Anthropic Claude API key is missing. Set ANTHROPIC_API_KEY or save it under Claude in the UI.",
                code="MISSING_LLM_KEY",
                status_code=400,
            )
        return _call_claude_json(
            prompt,
            api_key=api_key,
            model=model,
            system_instruction=system_instruction,
            base_url=resolve_claude_base_url(settings_path),
            timeout=timeout,
        )

    if active == "openai":
        api_key, _src = resolve_openai_api_key(settings_path)
        if not api_key:
            raise LLMAPIError(
                "OpenAI API key is missing. Set OPENAI_API_KEY or save it under OpenAI GPT in the UI.",
                code="MISSING_LLM_KEY",
                status_code=400,
            )
        return _call_openai_json(
            prompt,
            api_key=api_key,
            model=model,
            system_instruction=system_instruction,
            base_url=resolve_openai_base_url(settings_path),
            timeout=timeout,
            require_key=True,
        )

    # openai_compatible
    base_url = resolve_openai_compatible_base_url(settings_path)
    if not base_url:
        raise LLMAPIError(
            "OpenAI-compatible base URL is missing. Configure LLM_CUSTOM_BASE_URL or enter a base URL in the UI.",
            code="MISSING_LLM_KEY",
            status_code=400,
        )
    api_key, _src = resolve_openai_compatible_api_key(settings_path)
    return _call_openai_json(
        prompt,
        api_key=api_key,
        model=model,
        system_instruction=system_instruction,
        base_url=base_url,
        timeout=timeout,
        require_key=False,
    )


def analyze_resume_with_llm(
    raw_text: str,
    *,
    source_file: str = "uploaded_resume",
    provider: str | None = None,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
) -> tuple[ResumeProfile, str]:
    """Analyze resume text with any configured LLM provider and merge into a ResumeProfile."""
    active = (provider or resolve_active_provider(settings_path)).strip().lower()
    if active == "gemini":
        return analyze_resume_with_gemini(raw_text, source_file=source_file, settings_path=settings_path)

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

    ai = call_llm_json(
        prompt,
        provider=active,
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
    try:
        years_exp = int(years_val) if years_val is not None else baseline.years_experience
        if years_exp is not None and (years_exp < 0 or years_exp > 60):
            years_exp = baseline.years_experience
    except (TypeError, ValueError):
        years_exp = baseline.years_experience

    profile = ResumeProfile(
        source_file=source_file,
        candidate_name=str(ai.get("candidate_name") or "").strip() or baseline.candidate_name,
        raw_text=raw_text[:8000],
        skills=merged_skills,
        titles=merged_titles,
        seniority=str(ai.get("seniority") or "").strip() or baseline.seniority,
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
    return profile, str(ai.get("summary") or "").strip()


def generate_interview_prep_with_llm(
    matched: MatchedJob,
    resume: ResumeProfile,
    *,
    provider: str | None = None,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
) -> InterviewPrepPlan:
    """Generate a tailored bilingual EN + HE interview prep plan via any configured LLM provider."""
    active = (provider or resolve_active_provider(settings_path)).strip().lower()
    if active == "gemini":
        return generate_interview_prep_with_gemini(matched, resume, settings_path=settings_path)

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

    ai = call_llm_json(
        prompt,
        provider=active,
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
