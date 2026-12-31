"""Stdlib-only OAuth 2.0 / OpenID Connect SSO for Google, LinkedIn, and Facebook.

Implements Authorization Code flow with PKCE (S256), single-use CSRF state tokens
bound to an HttpOnly cookie, strict TLS verification, and Facebook Graph API
``appsecret_proof`` HMAC-SHA256 signing.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

OAUTH_PROVIDERS: tuple[str, ...] = ("google", "linkedin", "facebook")
_TLS_CONTEXT = ssl.create_default_context()
_STATE_TTL_SECONDS = 600.0
_MAX_PENDING_STATES = 2048

_PROVIDER_SPECS: dict[str, dict[str, Any]] = {
    "google": {
        "label": "Google",
        "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "userinfo_url": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
        "pkce": True,
        "env_vars": ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"),
    },
    "linkedin": {
        "label": "LinkedIn",
        "authorize_url": "https://www.linkedin.com/oauth/v2/authorization",
        "token_url": "https://www.linkedin.com/oauth/v2/accessToken",
        "userinfo_url": "https://api.linkedin.com/v2/userinfo",
        "scope": "openid profile email",
        "pkce": True,
        "env_vars": ("LINKEDIN_OAUTH_CLIENT_ID", "LINKEDIN_OAUTH_CLIENT_SECRET"),
    },
    "facebook": {
        "label": "Facebook",
        "authorize_url": "https://www.facebook.com/v21.0/dialog/oauth",
        "token_url": "https://graph.facebook.com/v21.0/oauth/access_token",
        "userinfo_url": "https://graph.facebook.com/v21.0/me",
        "scope": "email,public_profile",
        "pkce": False,
        "env_vars": ("FACEBOOK_OAUTH_CLIENT_ID", "FACEBOOK_OAUTH_CLIENT_SECRET"),
    },
}


class OAuthError(ValueError):
    """Structured OAuth 2.0 / OIDC error."""

    def __init__(self, message: str, *, code: str = "OAUTH_ERROR", status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass
class OAuthConfig:
    """Environment-only OAuth credentials for Google, LinkedIn, and Facebook."""

    google_client_id: str = ""
    google_client_secret: str = ""
    linkedin_client_id: str = ""
    linkedin_client_secret: str = ""
    facebook_client_id: str = ""
    facebook_client_secret: str = ""

    def credentials_for(self, provider: str) -> tuple[str, str]:
        p = (provider or "").strip().lower()
        if p == "google":
            return self.google_client_id.strip(), self.google_client_secret.strip()
        if p == "linkedin":
            return self.linkedin_client_id.strip(), self.linkedin_client_secret.strip()
        if p == "facebook":
            return self.facebook_client_id.strip(), self.facebook_client_secret.strip()
        raise OAuthError(f"Unsupported OAuth provider: {provider!r}", code="INVALID_PROVIDER")

    def is_configured(self, provider: str) -> bool:
        try:
            cid, secret = self.credentials_for(provider)
        except OAuthError:
            return False
        return bool(cid and secret)

    def list_provider_statuses(self) -> list[dict[str, Any]]:
        """Return public provider availability metadata (never exposes secrets)."""
        out: list[dict[str, Any]] = []
        for pid in OAUTH_PROVIDERS:
            spec = _PROVIDER_SPECS[pid]
            out.append(
                {
                    "id": pid,
                    "label": spec["label"],
                    "configured": self.is_configured(pid),
                    "start_url": f"/auth/oauth/{pid}/start",
                    "env_vars": list(spec["env_vars"]),
                }
            )
        return out


class OAuthStateStore:
    """Thread-safe, single-use OAuth state & PKCE verifier store with cookie CSRF binding."""

    def __init__(self, *, ttl_seconds: float = _STATE_TTL_SECONDS, max_entries: int = _MAX_PENDING_STATES) -> None:
        self._ttl = max(30.0, float(ttl_seconds))
        self._max_entries = max(16, int(max_entries))
        self._lock = threading.Lock()
        self._pending: dict[str, dict[str, Any]] = {}

    def _prune(self, now: float) -> None:
        expired = [k for k, v in self._pending.items() if now - v["created_at"] >= self._ttl]
        for k in expired:
            self._pending.pop(k, None)
        if len(self._pending) >= self._max_entries:
            oldest = sorted(self._pending.items(), key=lambda kv: kv[1]["created_at"])
            for k, _ in oldest[: max(1, len(self._pending) - self._max_entries + 1)]:
                self._pending.pop(k, None)

    def create_state(
        self,
        provider: str,
        next_path: str,
        redirect_uri: str,
    ) -> tuple[str, str, str, str]:
        """Generate (state, cookie_binding_token, code_verifier, code_challenge)."""
        p = (provider or "").strip().lower()
        if p not in OAUTH_PROVIDERS:
            raise OAuthError(f"Unsupported OAuth provider: {provider!r}", code="INVALID_PROVIDER")
        state = secrets.token_urlsafe(32)
        binding_token = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        now = time.monotonic()

        with self._lock:
            self._prune(now)
            self._pending[state] = {
                "provider": p,
                "binding_token": binding_token,
                "next_path": next_path or "/",
                "redirect_uri": redirect_uri,
                "code_verifier": code_verifier,
                "created_at": now,
            }
        return state, binding_token, code_verifier, code_challenge

    def consume_state(
        self,
        provider: str,
        state: str | None,
        cookie_binding_token: str | None,
    ) -> dict[str, str]:
        """Atomically verify & consume a pending OAuth state bound to the caller's cookie."""
        p = (provider or "").strip().lower()
        if not state or not cookie_binding_token:
            raise OAuthError("Invalid or expired OAuth state.", code="INVALID_STATE", status_code=400)
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            entry = self._pending.pop(state, None)
        if entry is None:
            raise OAuthError("Invalid or expired OAuth state.", code="INVALID_STATE", status_code=400)
        if entry["provider"] != p:
            raise OAuthError("OAuth state provider mismatch.", code="INVALID_STATE", status_code=400)
        if not hmac.compare_digest(str(entry["binding_token"]), str(cookie_binding_token)):
            raise OAuthError("OAuth state cookie verification failed.", code="INVALID_STATE", status_code=400)
        return {
            "next_path": str(entry["next_path"]),
            "redirect_uri": str(entry["redirect_uri"]),
            "code_verifier": str(entry["code_verifier"]),
        }


def compute_facebook_appsecret_proof(access_token: str, client_secret: str) -> str:
    """Compute Meta Graph API ``appsecret_proof`` (HMAC-SHA256 hex digest)."""
    return hmac.new(
        client_secret.encode("utf-8"),
        access_token.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def build_authorize_url(
    provider: str,
    config: OAuthConfig,
    *,
    redirect_uri: str,
    state: str,
    code_challenge: str = "",
) -> str:
    """Build the official OAuth 2.0 / OIDC authorization URL for redirecting the user."""
    p = (provider or "").strip().lower()
    if p not in _PROVIDER_SPECS:
        raise OAuthError(f"Unsupported OAuth provider: {provider!r}", code="INVALID_PROVIDER")
    spec = _PROVIDER_SPECS[p]
    client_id, client_secret = config.credentials_for(p)
    if not client_id or not client_secret:
        raise OAuthError(
            f"{spec['label']} OAuth is not configured. Set {', '.join(spec['env_vars'])} in .env.",
            code="OAUTH_NOT_CONFIGURED",
            status_code=400,
        )

    params: dict[str, str] = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": spec["scope"],
        "state": state,
    }
    if p == "google":
        params["prompt"] = "select_account"
        params["access_type"] = "online"
    if spec.get("pkce") and code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"

    return f"{spec['authorize_url']}?{urllib.parse.urlencode(params)}"


def _http_json(req: urllib.request.Request, *, timeout: int, error_label: str) -> dict[str, Any]:
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        try:
            err_raw = exc.read().decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            err_raw = ""
        exc.close()
        raise OAuthError(
            f"{error_label} failed (HTTP {exc.code}).",
            code="OAUTH_EXCHANGE_FAILED",
            status_code=502,
        ) from (exc if not err_raw else None)
    except urllib.error.URLError as exc:
        raise OAuthError(
            f"Network error during {error_label}: {exc.reason}",
            code="OAUTH_NETWORK_ERROR",
            status_code=502,
        ) from exc

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise OAuthError(
            f"Invalid JSON received during {error_label}.",
            code="OAUTH_INVALID_RESPONSE",
            status_code=502,
        ) from exc
    if not isinstance(parsed, dict):
        raise OAuthError(
            f"Unexpected payload format during {error_label}.",
            code="OAUTH_INVALID_RESPONSE",
            status_code=502,
        )
    return parsed


def exchange_code_and_fetch_profile(
    provider: str,
    config: OAuthConfig,
    *,
    code: str,
    redirect_uri: str,
    code_verifier: str = "",
    timeout: int = 15,
) -> dict[str, Any]:
    """Exchange an authorization code for a token and return normalized profile metadata."""
    p = (provider or "").strip().lower()
    if p not in _PROVIDER_SPECS:
        raise OAuthError(f"Unsupported OAuth provider: {provider!r}", code="INVALID_PROVIDER")
    spec = _PROVIDER_SPECS[p]
    client_id, client_secret = config.credentials_for(p)
    if not client_id or not client_secret:
        raise OAuthError(
            f"{spec['label']} OAuth is not configured.",
            code="OAUTH_NOT_CONFIGURED",
            status_code=400,
        )
    if not code or not code.strip():
        raise OAuthError("Missing authorization code.", code="MISSING_CODE", status_code=400)

    # 1. Exchange authorization code for access token
    token_form: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code.strip(),
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "client_secret": client_secret,
    }
    if spec.get("pkce") and code_verifier:
        token_form["code_verifier"] = code_verifier

    token_req = urllib.request.Request(
        spec["token_url"],
        data=urllib.parse.urlencode(token_form).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "RolePulse/1.0",
        },
        method="POST",
    )
    token_data = _http_json(token_req, timeout=timeout, error_label=f"{spec['label']} token exchange")
    access_token = str(token_data.get("access_token") or "").strip()
    if not access_token:
        raise OAuthError(
            f"{spec['label']} did not return an access token.",
            code="OAUTH_NO_TOKEN",
            status_code=502,
        )

    # 2. Fetch profile via official UserInfo / Graph API
    if p == "facebook":
        proof = compute_facebook_appsecret_proof(access_token, client_secret)
        query = urllib.parse.urlencode(
            {
                "fields": "id,name,email,picture.type(large)",
                "access_token": access_token,
                "appsecret_proof": proof,
            }
        )
        ui_req = urllib.request.Request(
            f"{spec['userinfo_url']}?{query}",
            headers={"Accept": "application/json", "User-Agent": "RolePulse/1.0"},
            method="GET",
        )
        info = _http_json(ui_req, timeout=timeout, error_label="Facebook profile lookup")
        provider_user_id = str(info.get("id") or "").strip()
        email = str(info.get("email") or "").strip().lower()
        name = str(info.get("name") or "").strip()
        pic_obj = info.get("picture")
        avatar_url = ""
        if isinstance(pic_obj, dict):
            data_obj = pic_obj.get("data")
            if isinstance(data_obj, dict):
                avatar_url = str(data_obj.get("url") or "").strip()
        if not provider_user_id:
            raise OAuthError("Facebook did not return a user ID.", code="OAUTH_PROFILE_INVALID", status_code=502)
        if not email:
            raise OAuthError(
                "Your Facebook account did not share an email address. Please grant email permission or sign in with email.",
                code="OAUTH_EMAIL_MISSING",
                status_code=400,
            )
        return {
            "provider": "facebook",
            "provider_user_id": provider_user_id,
            "email": email,
            "email_verified": True,
            "display_name": name or email.split("@", 1)[0],
            "avatar_url": avatar_url if avatar_url.startswith("https://") else "",
        }

    # Google & LinkedIn (OpenID Connect /v1/userinfo & /v2/userinfo)
    ui_req = urllib.request.Request(
        spec["userinfo_url"],
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "User-Agent": "RolePulse/1.0",
        },
        method="GET",
    )
    info = _http_json(ui_req, timeout=timeout, error_label=f"{spec['label']} userinfo lookup")
    provider_user_id = str(info.get("sub") or "").strip()
    email = str(info.get("email") or "").strip().lower()
    if not provider_user_id or not email:
        raise OAuthError(
            f"{spec['label']} did not return a required user ID and email address.",
            code="OAUTH_PROFILE_INVALID",
            status_code=400,
        )

    raw_verified = info.get("email_verified")
    if p == "google":
        if raw_verified is not True:
            raise OAuthError(
                "Your Google email address is not verified.",
                code="OAUTH_EMAIL_UNVERIFIED",
                status_code=403,
            )
        email_verified = True
    else:  # linkedin
        if raw_verified is False:
            raise OAuthError(
                "Your LinkedIn email address is not verified.",
                code="OAUTH_EMAIL_UNVERIFIED",
                status_code=403,
            )
        email_verified = True

    display_name = str(info.get("name") or "").strip()
    if not display_name:
        gn = str(info.get("given_name") or "").strip()
        fn = str(info.get("family_name") or "").strip()
        display_name = f"{gn} {fn}".strip()
    avatar_url = str(info.get("picture") or "").strip()

    return {
        "provider": p,
        "provider_user_id": provider_user_id,
        "email": email,
        "email_verified": email_verified,
        "display_name": display_name or email.split("@", 1)[0],
        "avatar_url": avatar_url if avatar_url.startswith("https://") else "",
    }
