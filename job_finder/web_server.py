"""Localhost-only (127.0.0.1) HTTP server for Preferences UI, Pipeline API, and HTML Reports."""

from __future__ import annotations

import base64
import http.cookies
import json
import mimetypes
import os
import re
import signal
import time
import urllib.parse
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from job_finder.auth import AuthError, AuthRateLimitError, AuthStore
from job_finder.config import configure_logging, load_app_config
from job_finder.gemini_client import (
    DEFAULT_SETTINGS_PATH,
    GeminiAPIError,
    analyze_resume_with_gemini,
    get_gemini_status,
    logout_gemini_browser_oauth,
    save_gemini_settings,
    start_gemini_browser_login,
)
from job_finder.goozali_client import resolve_goozali_api_key
from job_finder.linkedin_client import get_linkedin_status
from job_finder.llm_client import (
    analyze_resume_with_llm,
    get_llm_status,
    resolve_active_provider,
    save_llm_settings,
)
from job_finder.models import SearchPreferences
from job_finder.pipeline import DEFAULT_LAST_RUN_PATH, run_pipeline
from job_finder.scheduler import JobRefreshScheduler
from job_finder.preferences import (
    DEFAULT_PREFERENCES_PATH,
    load_preferences,
    reset_preferences,
    save_preferences,
    validate_preferences_dict,
)
from job_finder.report_generator import generate_awaiting_upload_dashboard, generate_prep_for_job
from job_finder.resume_parser import (
    SUPPORTED_RESUME_EXTENSIONS,
    discover_latest_resume,
    parse_resume_text,
    read_resume_text,
)

MAX_JSON_BODY_BYTES = 10 * 1024 * 1024  # 10 MiB for base64 PDF/DOCX uploads
MAX_UPLOAD_RAW_BYTES = 8 * 1024 * 1024  # 8 MiB raw resume file limit
WEB_ASSETS_DIR = Path(__file__).resolve().parent / "web_assets"
UPLOADS_DIR = Path("data") / "uploads"

_CONTENT_TYPE_MAP = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


def _safe_resolve_under(base_dir: Path, raw_rel_path: str) -> Path | None:
    """Resolve raw_rel_path strictly inside base_dir; block traversal, encoded dots, backslashes, null bytes."""
    if "\x00" in raw_rel_path or "\\" in raw_rel_path:
        return None
    decoded = urllib.parse.unquote(raw_rel_path)
    if "\x00" in decoded or "\\" in decoded:
        return None

    parts = [p for p in decoded.lstrip("/").split("/") if p]
    if any(p in {".", ".."} for p in parts):
        return None
    if not parts:
        return None

    base_resolved = base_dir.resolve()
    candidate = (base_resolved.joinpath(*parts)).resolve()
    try:
        if not candidate.is_relative_to(base_resolved):
            return None
    except AttributeError:
        if str(base_resolved) not in str(candidate):
            return None
    return candidate


def _content_type_for(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _CONTENT_TYPE_MAP:
        return _CONTENT_TYPE_MAP[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed and guessed.startswith("text/"):
        return f"{guessed}; charset=utf-8"
    return guessed or "application/octet-stream"


def _build_handler_class(
    reports_dir: Path,
    preferences_path: Path,
    web_assets_dir: Path,
    settings_path: Path = DEFAULT_SETTINGS_PATH,
    *,
    allow_remote_bind: bool = False,
    scheduler: JobRefreshScheduler | None = None,
    started_at_monotonic: float | None = None,
    auth_store: AuthStore | None = None,
    auth_required: bool = False,
    allow_registration: bool = True,
    cookie_secure: bool = False,
) -> type[BaseHTTPRequestHandler]:
    start_ts = started_at_monotonic if started_at_monotonic is not None else time.monotonic()
    cookie_name = "aijf_session"
    extra_allowed_hosts = {
        h.strip().lower()
        for h in (os.environ.get("JOB_FINDER_ALLOWED_HOSTS") or "").split(",")
        if h.strip()
    }
    _public_get_paths = {"/login", "/register", "/api/health", "/api/auth/me"}
    _public_post_paths = {"/api/auth/login", "/api/auth/register", "/api/auth/logout"}

    class JobFinderHTTPHandler(BaseHTTPRequestHandler):
        server_version = "AIJobFinderLocal/1.0"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Keep server output concise and clean
            pass

        def _send_security_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")

        def _is_allowed_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if not host:
                return False
            port = self.server.server_port
            allowed = {
                f"127.0.0.1:{port}",
                f"localhost:{port}",
                "127.0.0.1",
                "localhost",
                "[::1]",
                f"[::1]:{port}",
            }
            if allow_remote_bind:
                allowed.update(extra_allowed_hosts)
                bound_host = str(self.server.server_address[0]).lower()
                if bound_host and bound_host not in {"0.0.0.0", "::"}:
                    allowed.add(bound_host)
                    allowed.add(f"{bound_host}:{port}")
                if "*" in extra_allowed_hosts:
                    return True
            return host in allowed

        def _is_allowed_origin(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip()
            if not origin:
                return True
            parsed = urllib.parse.urlsplit(origin)
            scheme = parsed.scheme.lower()
            netloc = parsed.netloc.lower()
            port = self.server.server_port
            allowed_netlocs = {
                f"127.0.0.1:{port}",
                f"localhost:{port}",
            }
            if allow_remote_bind:
                allowed_netlocs.update(extra_allowed_hosts)
            return scheme in {"http", "https"} if (allow_remote_bind and scheme == "https") else (scheme == "http") and netloc in allowed_netlocs

        def _is_json_content_type(self) -> bool:
            ctype = (self.headers.get("Content-Type") or "").strip().lower()
            return ctype.startswith("application/json")

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, status: int, html_text: str) -> None:
            raw = html_text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _extract_session_token(self) -> str | None:
            raw_cookie = self.headers.get("Cookie") or ""
            if not raw_cookie:
                return None
            jar = http.cookies.SimpleCookie()
            try:
                jar.load(raw_cookie)
            except http.cookies.CookieError:
                return None
            morsel = jar.get(cookie_name)
            return morsel.value if morsel else None

        def _current_user(self) -> dict[str, Any] | None:
            if auth_store is None:
                return None
            return auth_store.get_user_by_session(self._extract_session_token())

        def _set_session_cookie(self, token: str) -> None:
            max_age = (auth_store.session_ttl_hours * 3600) if auth_store else 604800
            parts = [
                f"{cookie_name}={token}",
                "HttpOnly",
                "SameSite=Lax",
                "Path=/",
                f"Max-Age={max_age}",
            ]
            if cookie_secure:
                parts.append("Secure")
            self.send_header("Set-Cookie", "; ".join(parts))

        def _clear_session_cookie(self) -> None:
            parts = [
                f"{cookie_name}=",
                "HttpOnly",
                "SameSite=Lax",
                "Path=/",
                "Max-Age=0",
            ]
            if cookie_secure:
                parts.append("Secure")
            self.send_header("Set-Cookie", "; ".join(parts))

        def _send_json_with_cookie(
            self,
            status: int,
            payload: dict[str, Any],
            *,
            set_token: str | None = None,
            clear_cookie: bool = False,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            if set_token:
                self._set_session_cookie(set_token)
            elif clear_cookie:
                self._clear_session_cookie()
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(raw)

        def _send_redirect(self, location: str) -> None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", location)
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()

        def _resolve_context(self, user: dict[str, Any] | None) -> dict[str, Any]:
            if user is not None and auth_store is not None:
                ws = auth_store.get_user_workspace(user["id"])
                # Hydrate workspace files from PostgreSQL JSONB if not present on disk
                if not ws["preferences_path"].exists():
                    stored_prefs = auth_store.load_user_preferences_json(user["id"])
                    if stored_prefs is not None:
                        try:
                            ws["preferences_path"].write_text(
                                json.dumps(stored_prefs, indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8",
                            )
                        except OSError:
                            pass
                if not ws["settings_path"].exists():
                    stored_settings = auth_store.load_user_settings_json(user["id"])
                    if stored_settings is not None:
                        try:
                            ws["settings_path"].write_text(
                                json.dumps(stored_settings, indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8",
                            )
                        except OSError:
                            pass
                return {
                    "user_id": user["id"],
                    "reports_dir": ws["reports_dir"],
                    "preferences_path": ws["preferences_path"],
                    "settings_path": ws["settings_path"],
                    "uploads_dir": ws["uploads_dir"],
                }
            return {
                "user_id": "default",
                "reports_dir": reports_dir,
                "preferences_path": preferences_path,
                "settings_path": settings_path,
                "uploads_dir": UPLOADS_DIR,
            }

        def _sync_user_settings_to_db(self, user: dict[str, Any] | None, u_settings: Path) -> None:
            if user is None or auth_store is None or not u_settings.exists():
                return
            try:
                data = json.loads(u_settings.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    auth_store.save_user_settings_json(user["id"], data)
            except (OSError, json.JSONDecodeError):
                pass

        def _require_auth_or_respond(self, path: str, *, is_api: bool) -> tuple[bool, dict[str, Any] | None]:
            user = self._current_user()
            if user is not None or not auth_required:
                return True, user
            if is_api:
                self._send_json(
                    HTTPStatus.UNAUTHORIZED,
                    {"error": "Authentication required.", "code": "AUTH_REQUIRED"},
                )
            else:
                next_q = urllib.parse.quote(path or "/", safe="/")
                self._send_redirect(f"/login?next={next_q}")
            return False, None

        def _serve_file_under(self, base_dir: Path, rel_path: str) -> None:
            target = _safe_resolve_under(base_dir, rel_path)
            if target is None:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
                return
            if not target.exists() or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "File not found"})
                return

            data = target.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", _content_type_for(target))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self._send_security_headers()
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> dict[str, Any]:
            length_str = self.headers.get("Content-Length", "0")
            try:
                length = int(length_str)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header.") from exc
            if length < 0 or length > MAX_JSON_BODY_BYTES:
                raise ValueError("Request body exceeds maximum allowed size (1 MiB).")
            if length == 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            if not raw.strip():
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object.")
            return parsed

        def do_GET(self) -> None:  # noqa: N802
            if not self._is_allowed_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header"})
                return

            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            # Reject raw traversal patterns early
            if ".." in path or "%2e" in path.lower() or "\\" in path or "%5c" in path.lower() or "\x00" in path:
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
                return

            if path == "/api/health":
                refresh_info = scheduler.get_status() if scheduler is not None else {"enabled": False, "running": False}
                db_backend = auth_store.backend_name if auth_store is not None else "none"
                db_ok = True
                if auth_store is not None:
                    try:
                        db_ok = auth_store.ping()
                    except Exception:  # noqa: BLE001
                        db_ok = False
                self._send_json(
                    HTTPStatus.OK if db_ok else HTTPStatus.SERVICE_UNAVAILABLE,
                    {
                        "status": "ok" if db_ok else "degraded",
                        "version": "1.0.0",
                        "uptime_seconds": round(max(0.0, time.monotonic() - start_ts), 1),
                        "auth_required": auth_required,
                        "database": {
                            "backend": db_backend,
                            "ok": db_ok,
                        },
                        "refresh": {
                            "enabled": refresh_info.get("enabled"),
                            "running": refresh_info.get("running"),
                            "last_completed_at": refresh_info.get("last_completed_at"),
                            "next_run_at": refresh_info.get("next_run_at"),
                        },
                    },
                )
                return

            if path == "/api/auth/me":
                user = self._current_user()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "authenticated": user is not None,
                        "auth_required": auth_required,
                        "allow_registration": allow_registration,
                        "user": user,
                    },
                )
                return

            if path in {"/login", "/register"}:
                if self._current_user() is not None:
                    self._send_redirect("/")
                    return
                self._serve_file_under(web_assets_dir, "login.html")
                return

            if path.startswith("/web_assets/"):
                rel = path[len("/web_assets/"):]
                self._serve_file_under(web_assets_dir, rel)
                return

            # All remaining GET routes require auth when auth_required=True
            is_api = path.startswith("/api/")
            ok, user = self._require_auth_or_respond(path, is_api=is_api)
            if not ok:
                return
            ctx = self._resolve_context(user)
            u_reports = ctx["reports_dir"]
            u_prefs = ctx["preferences_path"]
            u_settings = ctx["settings_path"]

            if path == "/":
                index_file = u_reports / "index.html"
                if not index_file.exists():
                    generate_awaiting_upload_dashboard(u_reports)
                self._serve_file_under(u_reports, "index.html")
                return

            if path == "/api/refresh/status":
                info = scheduler.get_status() if scheduler is not None else {
                    "enabled": False,
                    "interval_seconds": 0,
                    "running": False,
                    "next_run_at": None,
                    "report_generated_at": None,
                    "attribution": "Jobs data: Goozali",
                }
                self._send_json(HTTPStatus.OK, info)
                return

            if path == "/api/applied":
                applied_map = auth_store.get_applied_jobs(ctx["user_id"]) if auth_store is not None else {}
                self._send_json(HTTPStatus.OK, {"applied": applied_map, "count": len(applied_map)})
                return

            if path == "/api/llm/status":
                self._send_json(HTTPStatus.OK, get_llm_status(u_settings))
                return

            if path == "/api/gemini/status":
                self._send_json(HTTPStatus.OK, get_gemini_status(u_settings))
                return

            if path == "/preferences":
                self._serve_file_under(web_assets_dir, "preferences.html")
                return

            if path.startswith("/reports/"):
                rel = path[len("/reports/"):]
                self._serve_file_under(u_reports, rel)
                return

            if path in {"/index.html", "/market-insights.html", "/report_data.json", "/market_insights.md"}:
                self._serve_file_under(u_reports, path.lstrip("/"))
                return

            if path.startswith("/prep/") or path.startswith("/assets/"):
                self._serve_file_under(u_reports, path.lstrip("/"))
                return

            if path == "/api/status":
                self._handle_status(user=user, ctx=ctx)
                return

            if path == "/api/preferences":
                warning: str | None = None
                try:
                    prefs = load_preferences(u_prefs)
                except ValueError as exc:
                    prefs = SearchPreferences()
                    warning = f"Preferences file is corrupted; using Resume-Only defaults ({exc})."
                payload: dict[str, Any] = {
                    "preferences": prefs.to_dict(),
                    "is_resume_only": prefs.is_resume_only(),
                    "preferences_path": str(u_prefs),
                }
                if warning:
                    payload["warning"] = warning
                self._send_json(HTTPStatus.OK, payload)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._is_allowed_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header"})
                return
            if not self._is_allowed_origin():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Origin header"})
                return
            if not self._is_json_content_type():
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"error": "Content-Type must be application/json"},
                )
                return

            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            # Public auth endpoints
            if path == "/api/auth/register":
                if not allow_registration:
                    self._send_json(HTTPStatus.FORBIDDEN, {"error": "Registration is disabled."})
                    return
                if auth_store is None:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Auth store unavailable."})
                    return
                try:
                    body = self._read_json_body()
                    new_user = auth_store.register_user(
                        email=str(body.get("email") or ""),
                        password=str(body.get("password") or ""),
                        display_name=str(body.get("display_name") or ""),
                    )
                    token, _exp = auth_store.create_session(new_user["id"])
                    self._send_json_with_cookie(
                        HTTPStatus.CREATED,
                        {"status": "ok", "user": new_user},
                        set_token=token,
                    )
                except AuthError as exc:
                    self._send_json(exc.status_code, {"error": str(exc), "code": exc.code})
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/auth/login":
                if auth_store is None:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Auth store unavailable."})
                    return
                try:
                    body = self._read_json_body()
                    client_ip = str(self.client_address[0]) if self.client_address else ""
                    authed = auth_store.authenticate(
                        email=str(body.get("email") or ""),
                        password=str(body.get("password") or ""),
                        client_ip=client_ip,
                    )
                    token, _exp = auth_store.create_session(authed["id"])
                    self._send_json_with_cookie(
                        HTTPStatus.OK,
                        {"status": "ok", "user": authed},
                        set_token=token,
                    )
                except AuthRateLimitError as exc:
                    self._send_json_with_cookie(
                        exc.status_code,
                        {"error": str(exc), "code": exc.code, "retry_after": exc.retry_after},
                        extra_headers={"Retry-After": str(exc.retry_after)},
                    )
                except AuthError as exc:
                    self._send_json(exc.status_code, {"error": str(exc), "code": exc.code})
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/auth/logout":
                if auth_store is not None:
                    auth_store.revoke_session(self._extract_session_token())
                self._send_json_with_cookie(
                    HTTPStatus.OK,
                    {"status": "ok"},
                    clear_cookie=True,
                )
                return

            ok, user = self._require_auth_or_respond(path, is_api=True)
            if not ok:
                return
            ctx = self._resolve_context(user)
            u_reports = ctx["reports_dir"]
            u_prefs = ctx["preferences_path"]
            u_settings = ctx["settings_path"]
            u_uploads = ctx["uploads_dir"]

            if path == "/api/applied":
                self._handle_set_applied(ctx["user_id"])
                return

            if path == "/api/preferences":
                try:
                    body = self._read_json_body()
                    payload = body.get("preferences") if isinstance(body.get("preferences"), dict) else body
                    prefs, warnings = validate_preferences_dict(payload)
                    save_preferences(prefs, u_prefs)
                    if user is not None and auth_store is not None:
                        auth_store.save_user_preferences_json(user["id"], prefs.to_dict())
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "preferences": prefs.to_dict(),
                            "is_resume_only": prefs.is_resume_only(),
                            "warnings": warnings,
                        },
                    )
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/run":
                try:
                    body = self._read_json_body()
                    use_samples = bool(body.get("use_samples", False))
                    fetch_goozali = bool(body.get("fetch_goozali", False))

                    # Auto-fallback to samples if user requests auto and no local resume exists
                    if not use_samples and discover_latest_resume("resumes") is None:
                        if body.get("fallback_to_samples", True):
                            use_samples = True

                    report = run_pipeline(
                        preferences_path=u_prefs,
                        fetch_goozali=fetch_goozali,
                        output_dir=u_reports,
                        use_samples=use_samples,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "mode": report.mode,
                            "is_demo": report.is_demo,
                            "matched_count": len(report.matched_jobs),
                            "duplicates_removed": report.dedup_stats.duplicates_removed,
                            "prep_count": len(report.prep_plans),
                            "warnings": report.warnings,
                            "urls": {
                                "report": "/",
                                "market_insights": "/market-insights.html",
                                "preferences": "/preferences",
                            },
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/refresh":
                try:
                    body = self._read_json_body()
                    if scheduler is None:
                        raise ValueError("Refresh scheduler is not available on this server instance.")
                    started, status_payload = scheduler.trigger_now(
                        force_goozali=bool(body.get("force_goozali", False)),
                        include_goozali=bool(body.get("include_goozali", True)),
                        include_careers=bool(body.get("include_careers", True)),
                    )
                    if started:
                        self._send_json(
                            HTTPStatus.ACCEPTED,
                            {"status": "started", "message": "Job refresh started in background.", **status_payload},
                        )
                    else:
                        self._send_json(
                            HTTPStatus.OK,
                            {"status": "already_running", "message": "A job refresh is already running.", **status_payload},
                        )
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/llm/config":
                try:
                    body = self._read_json_body()
                    save_llm_settings(
                        provider=str(body.get("provider") or "").strip() or None,
                        api_key=str(body.get("api_key")).strip() if body.get("api_key") is not None else None,
                        api_key_file=str(body.get("api_key_file")).strip() if body.get("api_key_file") is not None else None,
                        model=str(body.get("model") or "").strip() or None,
                        base_url=str(body.get("base_url")).strip() if body.get("base_url") is not None else None,
                        auth_mode=str(body.get("auth_mode") or "").strip() or None,
                        settings_path=u_settings,
                    )
                    self._sync_user_settings_to_db(user, u_settings)
                    self._send_json(HTTPStatus.OK, get_llm_status(u_settings))
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/gemini/config":
                try:
                    body = self._read_json_body()
                    api_key = str(body.get("api_key") or "").strip() or None
                    model = str(body.get("model") or "").strip() or None
                    auth_mode = str(body.get("auth_mode") or "").strip() or None
                    if not api_key and not model and not auth_mode:
                        raise ValueError("Provide api_key, model, and/or auth_mode.")
                    save_gemini_settings(
                        api_key=api_key,
                        model=model,
                        auth_mode=auth_mode,
                        settings_path=u_settings,
                    )
                    self._sync_user_settings_to_db(user, u_settings)
                    self._send_json(HTTPStatus.OK, get_gemini_status(u_settings))
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/gemini/login":
                try:
                    result = start_gemini_browser_login(settings_path=u_settings)
                    status_payload = get_gemini_status(u_settings)
                    status_payload.update(result)
                    self._send_json(HTTPStatus.OK, status_payload)
                except GeminiAPIError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": exc.code})
                return

            if path == "/api/gemini/logout":
                try:
                    result = logout_gemini_browser_oauth(settings_path=u_settings)
                    status_payload = get_gemini_status(u_settings)
                    status_payload.update(result)
                    self._send_json(HTTPStatus.OK, status_payload)
                except GeminiAPIError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": exc.code})
                return

            if path == "/api/resume/analyze":
                try:
                    body = self._read_json_body()
                    raw_filename = str(body.get("filename") or "").strip()
                    b64_content = str(body.get("content_base64") or "").strip()
                    use_gemini = bool(body.get("use_gemini", True))
                    if not raw_filename or not b64_content:
                        raise ValueError("Both filename and content_base64 are required.")
                    # Strip optional data URL prefix
                    if "," in b64_content and b64_content.lower().startswith("data:"):
                        b64_content = b64_content.split(",", 1)[1]
                    base_name = Path(raw_filename).name
                    ext = Path(base_name).suffix.lower()
                    if ext not in SUPPORTED_RESUME_EXTENSIONS:
                        raise ValueError(
                            f"Unsupported resume format {ext!r}. Allowed: {', '.join(sorted(SUPPORTED_RESUME_EXTENSIONS))}."
                        )
                    safe_stem = re.sub(r"[^A-Za-z0-9._\-]+", "_", Path(base_name).stem).strip("_") or "resume"
                    clean_filename = f"{safe_stem}{ext}"
                    try:
                        file_bytes = base64.b64decode(b64_content, validate=True)
                    except (ValueError, TypeError) as exc:
                        raise ValueError("Invalid base64 file content.") from exc
                    if not file_bytes or len(file_bytes) > MAX_UPLOAD_RAW_BYTES:
                        raise ValueError("Uploaded resume must be non-empty and at most 8 MiB.")

                    u_uploads.mkdir(parents=True, exist_ok=True)
                    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                    upload_path = u_uploads / f"{ts}_{clean_filename}"
                    upload_path.write_bytes(file_bytes)

                    raw_text = read_resume_text(upload_path)
                    if not raw_text.strip():
                        raise ValueError("No readable text could be extracted from the uploaded resume.")

                    used_provider = "local"
                    if use_gemini:
                        req_provider = str(body.get("provider") or "").strip().lower() or None
                        active_provider = req_provider or resolve_active_provider(u_settings)
                        if active_provider == "gemini":
                            resume, ai_summary = analyze_resume_with_gemini(
                                raw_text,
                                source_file=clean_filename,
                                settings_path=u_settings,
                            )
                        else:
                            resume, ai_summary = analyze_resume_with_llm(
                                raw_text,
                                source_file=clean_filename,
                                provider=active_provider,
                                settings_path=u_settings,
                            )
                        used_provider = active_provider
                    else:
                        resume = parse_resume_text(raw_text, source_file=clean_filename)
                        ai_summary = ""

                    user_prefs = load_preferences(u_prefs) if u_prefs.exists() else SearchPreferences()
                    report = run_pipeline(
                        resume_override=resume,
                        preferences_override=user_prefs,
                        output_dir=u_reports,
                        use_samples=False,
                        top_n_prep=0,
                    )
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "status": "ok",
                            "generator": used_provider,
                            "candidate_name": resume.candidate_name,
                            "seniority": resume.seniority,
                            "skills_count": len(resume.skills),
                            "matched_count": len(report.matched_jobs),
                            "unique_total": report.dedup_stats.unique_total,
                            "raw_total": report.dedup_stats.raw_total,
                            "ai_summary": ai_summary,
                            "redirect": "/",
                        },
                    )
                except GeminiAPIError as exc:
                    st = HTTPStatus.BAD_REQUEST if exc.code in {"MISSING_GEMINI_KEY", "MISSING_LLM_KEY"} else HTTPStatus.BAD_GATEWAY
                    self._send_json(st, {"error": str(exc), "code": exc.code})
                except (ValueError, json.JSONDecodeError, RuntimeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            if path == "/api/prep/generate":
                try:
                    body = self._read_json_body()
                    raw_job_id = body.get("job_id")
                    job_id = str(raw_job_id).strip() if raw_job_id is not None and str(raw_job_id).strip() else None
                    raw_rank = body.get("rank")
                    rank = int(raw_rank) if raw_rank is not None and str(raw_rank).strip() != "" else None
                    use_gemini = bool(body.get("use_gemini", True))
                    result = generate_prep_for_job(
                        reports_dir=u_reports,
                        job_id=job_id,
                        rank=rank,
                        use_gemini=use_gemini,
                        settings_path=u_settings,
                    )
                    self._send_json(HTTPStatus.OK, result)
                except GeminiAPIError as exc:
                    st = HTTPStatus.BAD_REQUEST if exc.code in {"MISSING_GEMINI_KEY", "MISSING_LLM_KEY"} else HTTPStatus.BAD_GATEWAY
                    self._send_json(st, {"error": str(exc), "code": exc.code})
                except (ValueError, json.JSONDecodeError) as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                except (KeyError, FileNotFoundError) as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_PUT(self) -> None:  # noqa: N802
            if not self._is_allowed_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header"})
                return
            if not self._is_allowed_origin():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Origin header"})
                return
            if not self._is_json_content_type():
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {"error": "Content-Type must be application/json"},
                )
                return
            parsed = urllib.parse.urlsplit(self.path)
            ok, user = self._require_auth_or_respond(parsed.path, is_api=True)
            if not ok:
                return
            ctx = self._resolve_context(user)
            if parsed.path == "/api/applied":
                self._handle_set_applied(ctx["user_id"])
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def _handle_set_applied(self, user_id: str) -> None:
            if auth_store is None:
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Auth store unavailable."})
                return
            try:
                body = self._read_json_body()
                job_id = str(body.get("job_id") or "").strip()
                if not job_id:
                    raise AuthError("job_id is required.", code="INVALID_JOB_ID")
                applied = bool(body.get("applied", True))
                if applied:
                    updated = auth_store.set_applied_job(
                        user_id,
                        job_id,
                        applied_date=str(body.get("applied_at") or "").strip() or None,
                        notes=str(body.get("notes") or ""),
                    )
                else:
                    updated = auth_store.remove_applied_job(user_id, job_id)
                self._send_json(HTTPStatus.OK, {"status": "ok", "applied": updated, "count": len(updated)})
            except AuthError as exc:
                self._send_json(exc.status_code, {"error": str(exc), "code": exc.code})
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._is_allowed_host():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Host header"})
                return
            if not self._is_allowed_origin():
                self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden Origin header"})
                return

            parsed = urllib.parse.urlsplit(self.path)
            ok, user = self._require_auth_or_respond(parsed.path, is_api=True)
            if not ok:
                return
            ctx = self._resolve_context(user)

            if parsed.path == "/api/preferences":
                prefs = reset_preferences(ctx["preferences_path"])
                if user is not None and auth_store is not None:
                    auth_store.delete_user_preferences_json(user["id"])
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "preferences": prefs.to_dict(),
                        "is_resume_only": prefs.is_resume_only(),
                        "message": "Preferences reset to Resume-Only Mode.",
                    },
                )
                return

            if parsed.path == "/api/applied":
                if auth_store is None:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Auth store unavailable."})
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                job_id = (qs.get("job_id") or [""])[0].strip()
                if not job_id:
                    try:
                        body = self._read_json_body()
                        job_id = str(body.get("job_id") or "").strip()
                    except (ValueError, json.JSONDecodeError):
                        job_id = ""
                if not job_id:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "job_id is required."})
                    return
                updated = auth_store.remove_applied_job(ctx["user_id"], job_id)
                self._send_json(HTTPStatus.OK, {"status": "ok", "applied": updated, "count": len(updated)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def _handle_status(self, *, user: dict[str, Any] | None = None, ctx: dict[str, Any] | None = None) -> None:
            active_ctx = ctx or self._resolve_context(user)
            u_reports = active_ctx["reports_dir"]
            u_prefs = active_ctx["preferences_path"]
            u_settings = active_ctx["settings_path"]

            latest_resume = discover_latest_resume("resumes")
            pref_warning: str | None = None
            try:
                prefs = load_preferences(u_prefs)
            except ValueError as exc:
                prefs = SearchPreferences()
                pref_warning = f"Preferences file is corrupted; using Resume-Only defaults ({exc})."
            gz_key, gz_src = resolve_goozali_api_key()
            li_status = get_linkedin_status()

            last_run: dict[str, Any] | None = None
            if DEFAULT_LAST_RUN_PATH.exists():
                try:
                    last_run = json.loads(DEFAULT_LAST_RUN_PATH.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    last_run = None

            pref_info: dict[str, Any] = {
                "mode": "resume_only" if prefs.is_resume_only() else "fine_tuned",
                "is_resume_only": prefs.is_resume_only(),
                "exists": u_prefs.exists(),
            }
            if pref_warning:
                pref_info["warning"] = pref_warning

            reports_ready = False
            data_file = u_reports / "report_data.json"
            if data_file.exists():
                try:
                    rd_head = json.loads(data_file.read_text(encoding="utf-8"))
                    reports_ready = (rd_head.get("resume") or {}).get("source_file") != "<awaiting-upload>"
                except (OSError, json.JSONDecodeError):
                    reports_ready = False

            self._send_json(
                HTTPStatus.OK,
                {
                    "user": user,
                    "auth_required": auth_required,
                    "resume": {
                        "found": latest_resume is not None,
                        "path": str(latest_resume) if latest_resume else None,
                    },
                    "preferences": pref_info,
                    "goozali": {
                        "configured": bool(gz_key),
                        "key_source": gz_src,
                        "attribution": "Jobs data: Goozali",
                    },
                    "linkedin": li_status,
                    "llm": get_llm_status(u_settings),
                    "refresh": scheduler.get_status() if scheduler is not None else {"enabled": False, "running": False},
                    "last_run": last_run,
                    "reports_ready": reports_ready,
                },
            )

    return JobFinderHTTPHandler


def create_server(
    *,
    host: str = "127.0.0.1",
    allow_remote_bind: bool = False,
    port: int = 8765,
    reports_dir: str | Path = "reports",
    data_dir: str | Path = "data",
    preferences_path: str | Path | None = None,
    web_assets_dir: str | Path | None = None,
    settings_path: str | Path | None = None,
    enable_scheduler: bool = False,
    refresh_interval: int = 3600,
    refresh_on_start: bool = False,
    goozali_min_interval_minutes: int = 0,
    career_workers: int = 16,
    career_max_per_company: int = 50,
    top_prep: int = 5,
    auth_required: bool = False,
    allow_registration: bool = True,
    session_ttl_hours: int = 168,
    cookie_secure: bool = False,
    database_url: str | None = None,
    auth_store: AuthStore | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer (strictly bound to 127.0.0.1 unless allow_remote_bind=True)."""
    r_dir = Path(reports_dir)
    d_dir = Path(data_dir)
    p_path = Path(preferences_path) if preferences_path is not None else DEFAULT_PREFERENCES_PATH
    a_dir = Path(web_assets_dir) if web_assets_dir is not None else WEB_ASSETS_DIR
    s_path = Path(settings_path) if settings_path is not None else DEFAULT_SETTINGS_PATH

    bind_host = (host or "127.0.0.1").strip() or "127.0.0.1"
    if bind_host not in {"127.0.0.1", "localhost", "::1"} and not allow_remote_bind:
        bind_host = "127.0.0.1"

    resolved_auth_store = auth_store
    if resolved_auth_store is None:
        resolved_auth_store = AuthStore(
            database_url=(database_url or "").strip(),
            users_root=d_dir / "users",
            session_ttl_hours=session_ttl_hours,
            allow_memory_fallback=(not auth_required),
        )
    scheduler = JobRefreshScheduler(
        interval_seconds=refresh_interval if enable_scheduler else 0,
        reports_dir=r_dir,
        data_dir=d_dir,
        preferences_path=p_path,
        settings_path=s_path,
        refresh_on_start=refresh_on_start,
        goozali_min_interval_minutes=goozali_min_interval_minutes,
        career_workers=career_workers,
        career_max_per_company=career_max_per_company,
        top_prep=top_prep,
    )
    handler_cls = _build_handler_class(
        r_dir,
        p_path,
        a_dir,
        s_path,
        allow_remote_bind=allow_remote_bind,
        scheduler=scheduler,
        started_at_monotonic=time.monotonic(),
        auth_store=resolved_auth_store,
        auth_required=auth_required,
        allow_registration=allow_registration,
        cookie_secure=cookie_secure,
    )
    server = ThreadingHTTPServer((bind_host, int(port)), handler_cls)
    server.scheduler = scheduler  # type: ignore[attr-defined]
    server.auth_store = resolved_auth_store  # type: ignore[attr-defined]
    if enable_scheduler and refresh_interval > 0:
        scheduler.start()
    return server


def serve_forever(
    *,
    host: str | None = None,
    port: int | None = None,
    reports_dir: str | Path | None = None,
    preferences_path: str | Path | None = None,
    refresh_interval: int | None = None,
    no_auto_refresh: bool = False,
    refresh_on_start: bool = False,
    open_browser: bool = False,
    no_auth: bool = False,
) -> None:
    """Start the AI Job Finder server with optional hourly job refresh and multi-user login."""
    cfg = load_app_config()
    configure_logging(cfg.log_level)

    eff_host = host if host is not None else cfg.host
    eff_port = int(port) if port is not None else cfg.port
    eff_reports = Path(reports_dir) if reports_dir is not None else cfg.reports_dir
    eff_prefs = Path(preferences_path) if preferences_path is not None else cfg.preferences_path
    eff_interval = 0 if no_auto_refresh else (int(refresh_interval) if refresh_interval is not None else cfg.refresh_interval_seconds)
    eff_auth = False if no_auth else cfg.auth_required

    server = create_server(
        host=eff_host,
        allow_remote_bind=cfg.allow_remote_bind,
        port=eff_port,
        reports_dir=eff_reports,
        data_dir=cfg.data_dir,
        preferences_path=eff_prefs,
        settings_path=cfg.settings_path,
        enable_scheduler=eff_interval > 0,
        refresh_interval=eff_interval,
        refresh_on_start=refresh_on_start,
        goozali_min_interval_minutes=cfg.goozali_min_interval_minutes,
        career_workers=cfg.career_workers,
        career_max_per_company=cfg.career_max_per_company,
        top_prep=cfg.top_prep,
        auth_required=eff_auth,
        allow_registration=cfg.allow_registration,
        session_ttl_hours=cfg.session_ttl_hours,
        cookie_secure=cfg.cookie_secure,
        database_url=cfg.database_url,
    )
    actual_host, actual_port = server.server_address[0], server.server_address[1]
    display_host = "127.0.0.1" if actual_host in {"0.0.0.0", "::"} else actual_host
    db_backend = getattr(server.auth_store, "backend_name", "unknown")  # type: ignore[attr-defined]
    url_base = f"http://{display_host}:{actual_port}"
    print(f"AI Job Finder server listening on {url_base} (bind={actual_host})")
    print(f"  Matches Report : {url_base}/")
    print(f"  Sign In / Up   : {url_base}/login")
    print(f"  Preferences UI : {url_base}/preferences")
    print(f"  Health Check   : {url_base}/api/health")
    print(f"  Auth Mode      : {'required (multi-user)' if eff_auth else 'disabled (--no-auth)'}")
    print(f"  Database       : {db_backend}")
    if eff_interval > 0:
        print(f"  Auto-Refresh   : every {eff_interval}s (quota-aware for Goozali)")
    else:
        print("  Auto-Refresh   : disabled (manual refresh available in UI)")
    print("  Press Ctrl+C to stop.")

    if open_browser:
        try:
            webbrowser.open(f"{url_base}/")
        except Exception:  # noqa: BLE001
            pass

    def _handle_sigterm(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt

    if hasattr(signal, "SIGTERM"):
        try:
            signal.signal(signal.SIGTERM, _handle_sigterm)
        except ValueError:
            pass

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
    finally:
        sched = getattr(server, "scheduler", None)
        if sched is not None:
            sched.stop(timeout=5.0)
        server.server_close()
