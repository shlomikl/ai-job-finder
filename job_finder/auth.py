"""PostgreSQL-backed multi-user authentication (scrypt + hashed sessions) and per-user data isolation.

Zero SQLite dependency. Supports ``psycopg`` (v3), ``psycopg2``, or ``pg8000.dbapi``
as optional DB-API drivers, plus an explicit in-memory fallback strictly for
offline unit tests or ``--no-auth`` single-user local sessions.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import secrets
import ssl
import threading
import time
import urllib.parse
import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_SECURITY_LOG = logging.getLogger("job_finder.security")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USER_ID_RE = re.compile(r"^(?:[a-f0-9]{32}|default)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_VALID_PG_SCHEMES = {"postgresql", "postgres"}
_VALID_OAUTH_PROVIDERS = {"google", "linkedin", "facebook"}

_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_MIN_PASSWORD_LEN = 8
_MAX_PASSWORD_LEN = 128
_COMMON_WEAK_PASSWORDS = frozenset(
    {
        "password",
        "password1",
        "password123",
        "12345678",
        "123456789",
        "1234567890",
        "qwerty123",
        "letmein123",
        "admin123",
        "welcome1",
        "changeme",
    }
)
_MAX_FAILED_ATTEMPTS = 10
_RATE_WINDOW_SEC = 300.0
_MAX_REG_ATTEMPTS = 15
_REG_WINDOW_SEC = 900.0

POSTGRES_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        email TEXT UNIQUE NOT NULL,
        display_name TEXT NOT NULL,
        password_hash TEXT NOT NULL,
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        created_at TIMESTAMPTZ NOT NULL
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at TIMESTAMPTZ NOT NULL,
        expires_at TIMESTAMPTZ NOT NULL,
        last_seen_at TIMESTAMPTZ NOT NULL
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON sessions(user_id)",
    """
    CREATE TABLE IF NOT EXISTS user_preferences (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        data JSONB NOT NULL DEFAULT '{}'::jsonb,
        updated_at TIMESTAMPTZ NOT NULL
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS user_settings (
        user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        data JSONB NOT NULL DEFAULT '{}'::jsonb,
        updated_at TIMESTAMPTZ NOT NULL
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS applied_jobs (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        job_id TEXT NOT NULL,
        applied_at TEXT NOT NULL,
        notes TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (user_id, job_id)
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS oauth_identities (
        provider TEXT NOT NULL,
        provider_user_id TEXT NOT NULL,
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        email TEXT NOT NULL DEFAULT '',
        avatar_url TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (provider, provider_user_id)
    )
    """.strip(),
    "CREATE INDEX IF NOT EXISTS idx_oauth_identities_user_id ON oauth_identities(user_id)",
)


class AuthError(ValueError):
    """Structured authentication/registration/database validation error."""

    def __init__(self, message: str, *, code: str = "AUTH_ERROR", status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class AuthRateLimitError(AuthError):
    """Raised when too many failed login attempts occur within the rate window."""

    def __init__(self, retry_after: int) -> None:
        super().__init__(
            f"Too many failed login attempts. Try again in {retry_after} seconds.",
            code="RATE_LIMITED",
            status_code=429,
        )
        self.retry_after = retry_after


def hash_password(password: str) -> str:
    """Hash a password with per-user random salt using stdlib hashlib.scrypt."""
    if not isinstance(password, str) or len(password) < _MIN_PASSWORD_LEN:
        raise AuthError(f"Password must be at least {_MIN_PASSWORD_LEN} characters.", code="WEAK_PASSWORD")
    if len(password) > _MAX_PASSWORD_LEN:
        raise AuthError(f"Password must be at most {_MAX_PASSWORD_LEN} characters.", code="PASSWORD_TOO_LONG")
    if not password.strip() or password.strip().lower() in _COMMON_WEAK_PASSWORDS:
        raise AuthError("Please choose a stronger, less common password.", code="WEAK_PASSWORD")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Constant-time password verification against a stored scrypt hash."""
    if not isinstance(password, str) or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected = bytes.fromhex(parts[5])
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Precomputed dummy hash used to keep missing-user login timing similar to valid-user checks
_DUMMY_HASH = hash_password("dummy-timing-guard-password")


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _to_iso(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value or "")


def _parse_iso_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(str(value))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        return _utc_now() - timedelta(seconds=1)


def _decode_jsonb(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, dict):
        return value
    if isinstance(value, (str, bytes, bytearray)):
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            return None
    return None


def _is_unique_violation(exc: Exception) -> bool:
    sqlstate = getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    if sqlstate == "23505":
        return True
    name = exc.__class__.__name__.lower()
    if "uniqueviolation" in name:
        return True
    msg = str(exc).lower()
    return "duplicate key" in msg or "unique constraint" in msg or "already exists" in msg


def validate_postgres_url(database_url: str) -> str:
    """Validate that a database URL uses postgresql:// or postgres:// (rejects sqlite://, etc.)."""
    clean = (database_url or "").strip()
    parsed = urllib.parse.urlsplit(clean)
    scheme = parsed.scheme.lower()
    if scheme not in _VALID_PG_SCHEMES:
        raise ValueError(
            f"Unsupported DATABASE_URL scheme {scheme!r}. Only PostgreSQL URLs "
            "(postgresql:// or postgres://) are supported."
        )
    if not parsed.hostname:
        raise ValueError("Invalid DATABASE_URL: missing PostgreSQL host.")
    return clean


def detect_pg_driver() -> str | None:
    """Return the first available PostgreSQL DB-API driver name, or None."""
    for mod_name in ("psycopg", "psycopg2", "pg8000.dbapi"):
        try:
            __import__(mod_name)
            return mod_name
        except ImportError:
            continue
    return None


def _connect_postgres(database_url: str) -> Any:
    """Open a PostgreSQL connection using psycopg (v3), psycopg2, or pg8000.dbapi."""
    clean_url = validate_postgres_url(database_url)

    # 1. psycopg (v3)
    try:
        import psycopg  # type: ignore[import-not-found]

        return psycopg.connect(clean_url, connect_timeout=10)
    except ImportError:
        pass

    # 2. psycopg2
    try:
        import psycopg2  # type: ignore[import-not-found]

        return psycopg2.connect(clean_url, connect_timeout=10)
    except ImportError:
        pass

    # 3. pg8000 (pure Python DB-API)
    try:
        import pg8000.dbapi  # type: ignore[import-not-found]

        parsed = urllib.parse.urlsplit(clean_url)
        qs = urllib.parse.parse_qs(parsed.query)
        sslmode = (qs.get("sslmode") or [""])[0].strip().lower()
        kwargs: dict[str, Any] = {
            "host": parsed.hostname,
            "port": parsed.port or 5432,
            "database": (parsed.path or "").lstrip("/") or "postgres",
            "user": urllib.parse.unquote(parsed.username) if parsed.username else None,
            "password": urllib.parse.unquote(parsed.password) if parsed.password else None,
            "timeout": 10,
        }
        if sslmode in {"require", "verify-ca", "verify-full"}:
            ctx = ssl.create_default_context()
            if sslmode == "require":
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            kwargs["ssl_context"] = ctx
        return pg8000.dbapi.connect(**kwargs)
    except ImportError:
        pass

    raise AuthError(
        "No PostgreSQL driver is installed. Install one with: pip install \"psycopg[binary]>=3.2\" "
        "(or pip install -e \".[postgres]\").",
        code="MISSING_PG_DRIVER",
        status_code=500,
    )


def _safe_user_tuple(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": str(row[0]),
        "email": str(row[1]),
        "display_name": str(row[2]),
        "is_active": bool(row[3]),
        "created_at": _to_iso(row[4]),
    }


def _safe_user_dict(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(user["id"]),
        "email": str(user["email"]),
        "display_name": str(user["display_name"]),
        "is_active": bool(user["is_active"]),
        "created_at": _to_iso(user["created_at"]),
    }


class AuthStore:
    """Thread-safe PostgreSQL store for users, sessions, preferences, settings, and applied jobs.

    When ``allow_memory_fallback=True`` and ``database_url`` is empty (and no
    ``connection_factory`` is provided), an isolated thread-safe in-memory store
    is used so offline unit tests and ``--no-auth`` single-user local sessions
    work without a live database or any SQLite files.
    """

    def __init__(
        self,
        database_url: str = "",
        users_root: str | Path = Path("data") / "users",
        *,
        session_ttl_hours: int = 168,
        connection_factory: Callable[[], Any] | None = None,
        allow_memory_fallback: bool = False,
    ) -> None:
        clean_url = (database_url or "").strip()
        self.database_url = clean_url
        self.users_root = Path(users_root)
        self.session_ttl_hours = max(1, int(session_ttl_hours))
        self._connection_factory = connection_factory
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = defaultdict(list)
        self._reg_attempts: dict[str, list[float]] = defaultdict(list)

        # In-memory fallback state (strictly opt-in; zero SQLite)
        self._mem_users: dict[str, dict[str, Any]] = {}
        self._mem_users_by_email: dict[str, str] = {}
        self._mem_sessions: dict[str, dict[str, Any]] = {}
        self._mem_preferences: dict[str, dict[str, Any]] = {}
        self._mem_settings: dict[str, dict[str, Any]] = {}
        self._mem_applied: dict[str, dict[str, tuple[str, str]]] = defaultdict(dict)
        self._mem_oauth_identities: dict[tuple[str, str], dict[str, Any]] = {}

        self.users_root.mkdir(parents=True, exist_ok=True)

        if self._connection_factory is not None:
            self.backend_name = "postgresql"
            self.init_schema()
        elif clean_url:
            validate_postgres_url(clean_url)
            self.backend_name = "postgresql"
            self.init_schema()
        elif allow_memory_fallback:
            self.backend_name = "memory"
        else:
            raise RuntimeError(
                "PostgreSQL DATABASE_URL is required (SQLite is not supported). "
                "Set DATABASE_URL=postgresql://user:pass@host:5432/dbname or pass --no-auth for single-user local mode."
            )

    def _connect(self) -> Any:
        if self._connection_factory is not None:
            return self._connection_factory()
        return _connect_postgres(self.database_url)

    def _run_conn(self, fn: Callable[[Any], Any]) -> Any:
        conn = self._connect()
        try:
            result = fn(conn)
            return result
        except Exception:
            if hasattr(conn, "rollback"):
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001
                    pass
            raise
        finally:
            if hasattr(conn, "close"):
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    def init_schema(self) -> None:
        """Create required PostgreSQL tables and indexes if they do not exist."""
        if self.backend_name == "memory":
            return

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                for stmt in POSTGRES_SCHEMA_STATEMENTS:
                    cur.execute(stmt)
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)

    def ping(self) -> bool:
        """Verify database connectivity."""
        if self.backend_name == "memory":
            return True

        def _op(conn: Any) -> bool:
            cur = conn.cursor()
            try:
                cur.execute("SELECT 1")
                cur.fetchone()
                return True
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        return bool(self._run_conn(_op))

    # --- Rate Limiting ---

    def _check_rate_limit(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            attempts = [ts for ts in self._failures.get(key, []) if now - ts < _RATE_WINDOW_SEC]
            if attempts:
                self._failures[key] = attempts
            else:
                self._failures.pop(key, None)
            if len(attempts) >= _MAX_FAILED_ATTEMPTS:
                retry = max(1, int(round(_RATE_WINDOW_SEC - (now - attempts[0]))))
                raise AuthRateLimitError(retry)

    def _record_failure(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            attempts = [ts for ts in self._failures.get(key, []) if now - ts < _RATE_WINDOW_SEC]
            attempts.append(now)
            self._failures[key] = attempts

    def _clear_failures(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def check_registration_rate_limit(self, client_ip: str) -> None:
        if not client_ip:
            return
        now = time.monotonic()
        with self._lock:
            attempts = [ts for ts in self._reg_attempts.get(client_ip, []) if now - ts < _REG_WINDOW_SEC]
            if attempts:
                self._reg_attempts[client_ip] = attempts
            else:
                self._reg_attempts.pop(client_ip, None)
            if len(attempts) >= _MAX_REG_ATTEMPTS:
                retry = max(1, int(round(_REG_WINDOW_SEC - (now - attempts[0]))))
                _SECURITY_LOG.warning("event=register_rate_limited ip=%s retry_after=%s", client_ip, retry)
                raise AuthRateLimitError(retry)

    def record_registration_attempt(self, client_ip: str) -> None:
        if not client_ip:
            return
        now = time.monotonic()
        with self._lock:
            attempts = [ts for ts in self._reg_attempts.get(client_ip, []) if now - ts < _REG_WINDOW_SEC]
            attempts.append(now)
            self._reg_attempts[client_ip] = attempts

    # --- Users & Authentication ---

    def register_user(self, email: str, password: str, display_name: str = "") -> dict[str, Any]:
        """Create a new user account with an opaque UUID hex ID and scrypt password hash."""
        norm_email = _normalize_email(email)
        if not norm_email or len(norm_email) > 254 or not _EMAIL_RE.match(norm_email):
            raise AuthError("Please enter a valid email address.", code="INVALID_EMAIL")
        clean_name = (display_name or "").strip() or norm_email.split("@", 1)[0]
        if len(clean_name) > 100:
            raise AuthError("Display name must be 100 characters or fewer.", code="INVALID_NAME")

        pw_hash = hash_password(password)
        user_id = uuid.uuid4().hex
        created_at = _utc_now()
        created_iso = created_at.isoformat()

        if self.backend_name == "memory":
            with self._lock:
                if norm_email in self._mem_users_by_email:
                    raise AuthError("An account with this email already exists.", code="EMAIL_EXISTS", status_code=409)
                rec = {
                    "id": user_id,
                    "email": norm_email,
                    "display_name": clean_name,
                    "password_hash": pw_hash,
                    "is_active": True,
                    "created_at": created_iso,
                }
                self._mem_users[user_id] = rec
                self._mem_users_by_email[norm_email] = user_id
        else:
            def _op(conn: Any) -> None:
                cur = conn.cursor()
                try:
                    cur.execute(
                        "INSERT INTO users (id, email, display_name, password_hash, is_active, created_at) "
                        "VALUES (%s, %s, %s, %s, TRUE, %s)",
                        (user_id, norm_email, clean_name, pw_hash, created_iso),
                    )
                    conn.commit()
                except Exception as exc:
                    if _is_unique_violation(exc):
                        raise AuthError(
                            "An account with this email already exists.",
                            code="EMAIL_EXISTS",
                            status_code=409,
                        ) from exc
                    raise
                finally:
                    if hasattr(cur, "close"):
                        cur.close()

            with self._lock:
                self._run_conn(_op)

        self.get_user_workspace(user_id)
        _SECURITY_LOG.info("event=register_success user_id=%s", user_id)
        return {
            "id": user_id,
            "email": norm_email,
            "display_name": clean_name,
            "is_active": True,
            "created_at": created_iso,
        }

    def find_or_create_oauth_user(
        self,
        *,
        provider: str,
        provider_user_id: str,
        email: str,
        display_name: str = "",
        email_verified: bool = True,
        avatar_url: str = "",
        allow_registration: bool = True,
    ) -> dict[str, Any]:
        """Resolve an OAuth identity into an isolated user account (auto-link verified emails only)."""
        norm_provider = (provider or "").strip().lower()
        if norm_provider not in _VALID_OAUTH_PROVIDERS:
            raise AuthError(f"Unsupported OAuth provider: {provider!r}", code="INVALID_PROVIDER")
        clean_puid = str(provider_user_id or "").strip()
        if not clean_puid or len(clean_puid) > 256:
            raise AuthError("Invalid OAuth provider user ID.", code="INVALID_OAUTH_ID")
        norm_email = _normalize_email(email)
        if not norm_email or len(norm_email) > 254 or not _EMAIL_RE.match(norm_email):
            raise AuthError("OAuth provider did not supply a valid email address.", code="INVALID_EMAIL")
        clean_name = (display_name or "").strip()[:100] or norm_email.split("@", 1)[0]
        clean_avatar = avatar_url.strip()[:512] if (avatar_url or "").strip().startswith("https://") else ""
        created_iso = _utc_now().isoformat()

        if self.backend_name == "memory":
            with self._lock:
                ident = self._mem_oauth_identities.get((norm_provider, clean_puid))
                if ident is not None:
                    user = self._mem_users.get(ident["user_id"])
                    if user is None:
                        self._mem_oauth_identities.pop((norm_provider, clean_puid), None)
                    elif not bool(user["is_active"]):
                        raise AuthError("This account is disabled.", code="ACCOUNT_DISABLED", status_code=403)
                    else:
                        _SECURITY_LOG.info("event=oauth_login provider=%s user_id=%s", norm_provider, user["id"])
                        return _safe_user_dict(user)

                existing_uid = self._mem_users_by_email.get(norm_email)
                if existing_uid is not None:
                    if not email_verified:
                        raise AuthError(
                            "Email must be verified by the provider to link to an existing account.",
                            code="EMAIL_UNVERIFIED",
                            status_code=403,
                        )
                    user = self._mem_users[existing_uid]
                    if not bool(user["is_active"]):
                        raise AuthError("This account is disabled.", code="ACCOUNT_DISABLED", status_code=403)
                    self._mem_oauth_identities[(norm_provider, clean_puid)] = {
                        "provider": norm_provider,
                        "provider_user_id": clean_puid,
                        "user_id": existing_uid,
                        "email": norm_email,
                        "avatar_url": clean_avatar,
                        "created_at": created_iso,
                    }
                    _SECURITY_LOG.info("event=oauth_linked provider=%s user_id=%s", norm_provider, existing_uid)
                    return _safe_user_dict(user)

                if not allow_registration:
                    raise AuthError("New account registration is disabled.", code="REGISTRATION_DISABLED", status_code=403)
                new_uid = uuid.uuid4().hex
                pw_hash = hash_password(secrets.token_urlsafe(32))
                rec = {
                    "id": new_uid,
                    "email": norm_email,
                    "display_name": clean_name,
                    "password_hash": pw_hash,
                    "is_active": True,
                    "created_at": created_iso,
                }
                self._mem_users[new_uid] = rec
                self._mem_users_by_email[norm_email] = new_uid
                self._mem_oauth_identities[(norm_provider, clean_puid)] = {
                    "provider": norm_provider,
                    "provider_user_id": clean_puid,
                    "user_id": new_uid,
                    "email": norm_email,
                    "avatar_url": clean_avatar,
                    "created_at": created_iso,
                }
            self.get_user_workspace(new_uid)
            _SECURITY_LOG.info("event=oauth_register provider=%s user_id=%s", norm_provider, new_uid)
            return {
                "id": new_uid,
                "email": norm_email,
                "display_name": clean_name,
                "is_active": True,
                "created_at": created_iso,
            }

        def _op(conn: Any) -> tuple[dict[str, Any], str]:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT u.id, u.email, u.display_name, u.is_active, u.created_at "
                    "FROM oauth_identities oi JOIN users u ON u.id = oi.user_id "
                    "WHERE oi.provider = %s AND oi.provider_user_id = %s",
                    (norm_provider, clean_puid),
                )
                row = cur.fetchone()
                if row is not None:
                    if not bool(row[3]):
                        raise AuthError("This account is disabled.", code="ACCOUNT_DISABLED", status_code=403)
                    return _safe_user_tuple(row), "oauth_login"

                cur.execute(
                    "SELECT id, email, display_name, is_active, created_at FROM users WHERE email = %s",
                    (norm_email,),
                )
                existing_row = cur.fetchone()
                if existing_row is not None:
                    if not email_verified:
                        raise AuthError(
                            "Email must be verified by the provider to link to an existing account.",
                            code="EMAIL_UNVERIFIED",
                            status_code=403,
                        )
                    if not bool(existing_row[3]):
                        raise AuthError("This account is disabled.", code="ACCOUNT_DISABLED", status_code=403)
                    uid = str(existing_row[0])
                    cur.execute(
                        "INSERT INTO oauth_identities (provider, provider_user_id, user_id, email, avatar_url, created_at) "
                        "VALUES (%s, %s, %s, %s, %s, %s)",
                        (norm_provider, clean_puid, uid, norm_email, clean_avatar, created_iso),
                    )
                    conn.commit()
                    return _safe_user_tuple(existing_row), "oauth_linked"

                if not allow_registration:
                    raise AuthError("New account registration is disabled.", code="REGISTRATION_DISABLED", status_code=403)

                new_uid = uuid.uuid4().hex
                pw_hash = hash_password(secrets.token_urlsafe(32))
                cur.execute(
                    "INSERT INTO users (id, email, display_name, password_hash, is_active, created_at) "
                    "VALUES (%s, %s, %s, %s, TRUE, %s)",
                    (new_uid, norm_email, clean_name, pw_hash, created_iso),
                )
                cur.execute(
                    "INSERT INTO oauth_identities (provider, provider_user_id, user_id, email, avatar_url, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    (norm_provider, clean_puid, new_uid, norm_email, clean_avatar, created_iso),
                )
                conn.commit()
                return {
                    "id": new_uid,
                    "email": norm_email,
                    "display_name": clean_name,
                    "is_active": True,
                    "created_at": created_iso,
                }, "oauth_register"
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            user_out, evt = self._run_conn(_op)
        self.get_user_workspace(user_out["id"])
        _SECURITY_LOG.info("event=%s provider=%s user_id=%s", evt, norm_provider, user_out["id"])
        return user_out

    def authenticate(self, email: str, password: str, client_ip: str = "") -> dict[str, Any]:
        """Authenticate email + password with constant-time check and per-IP/email rate limiting."""
        norm_email = _normalize_email(email)
        rate_key = f"{client_ip}|{norm_email}"
        self._check_rate_limit(rate_key)
        if client_ip:
            self._check_rate_limit(f"ip:{client_ip}")

        row_data: tuple[Any, ...] | None = None
        if self.backend_name == "memory":
            with self._lock:
                uid = self._mem_users_by_email.get(norm_email)
                rec = self._mem_users.get(uid) if uid else None
                if rec is not None:
                    row_data = (
                        rec["id"],
                        rec["email"],
                        rec["display_name"],
                        rec["password_hash"],
                        rec["is_active"],
                        rec["created_at"],
                    )
        else:
            def _op(conn: Any) -> tuple[Any, ...] | None:
                cur = conn.cursor()
                try:
                    cur.execute(
                        "SELECT id, email, display_name, password_hash, is_active, created_at "
                        "FROM users WHERE email = %s",
                        (norm_email,),
                    )
                    return cur.fetchone()
                finally:
                    if hasattr(cur, "close"):
                        cur.close()

            with self._lock:
                row_data = self._run_conn(_op)

        stored_hash = str(row_data[3]) if row_data is not None else _DUMMY_HASH
        ok = verify_password(password or "", stored_hash)
        if row_data is None or not bool(row_data[4]) or not ok:
            self._record_failure(rate_key)
            if client_ip:
                self._record_failure(f"ip:{client_ip}")
            _SECURITY_LOG.warning("event=login_failed ip=%s", client_ip or "unknown")
            raise AuthError("Invalid email or password.", code="INVALID_CREDENTIALS", status_code=401)

        self._clear_failures(rate_key)
        _SECURITY_LOG.info("event=login_success user_id=%s ip=%s", row_data[0], client_ip or "unknown")
        return {
            "id": str(row_data[0]),
            "email": str(row_data[1]),
            "display_name": str(row_data[2]),
            "is_active": bool(row_data[4]),
            "created_at": _to_iso(row_data[5]),
        }

    def purge_expired_sessions(self) -> int:
        """Delete expired sessions from PostgreSQL or memory store."""
        now = _utc_now()
        now_iso = now.isoformat()
        if self.backend_name == "memory":
            with self._lock:
                expired = [th for th, s in self._mem_sessions.items() if _parse_iso_dt(s["expires_at"]) <= now]
                for th in expired:
                    self._mem_sessions.pop(th, None)
                return len(expired)

        def _op(conn: Any) -> int:
            cur = conn.cursor()
            try:
                cur.execute("DELETE FROM sessions WHERE expires_at <= %s", (now_iso,))
                deleted = getattr(cur, "rowcount", 0) or 0
                conn.commit()
                return int(deleted) if deleted > 0 else 0
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            return int(self._run_conn(_op))

    def create_session(self, user_id: str) -> tuple[str, str]:
        """Create a new opaque session token, persisting only its SHA-256 hash."""
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        try:
            self.purge_expired_sessions()
        except Exception:  # noqa: BLE001
            pass
        raw_token = secrets.token_urlsafe(32)
        token_hash = _hash_token(raw_token)
        now = _utc_now()
        expires = now + timedelta(hours=self.session_ttl_hours)
        now_iso = now.isoformat()
        exp_iso = expires.isoformat()

        if self.backend_name == "memory":
            with self._lock:
                self._mem_sessions[token_hash] = {
                    "token_hash": token_hash,
                    "user_id": user_id,
                    "created_at": now_iso,
                    "expires_at": exp_iso,
                    "last_seen_at": now_iso,
                }
        else:
            def _op(conn: Any) -> None:
                cur = conn.cursor()
                try:
                    cur.execute(
                        "INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_seen_at) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (token_hash, user_id, now_iso, exp_iso, now_iso),
                    )
                    conn.commit()
                finally:
                    if hasattr(cur, "close"):
                        cur.close()

            with self._lock:
                self._run_conn(_op)
        return raw_token, exp_iso

    def get_user_by_session(self, raw_token: str | None) -> dict[str, Any] | None:
        """Resolve an active, non-expired session token into its user record."""
        if not raw_token or not isinstance(raw_token, str):
            return None
        token_hash = _hash_token(raw_token)
        now = _utc_now()

        if self.backend_name == "memory":
            with self._lock:
                sess = self._mem_sessions.get(token_hash)
                if sess is None:
                    return None
                user = self._mem_users.get(sess["user_id"])
                exp_dt = _parse_iso_dt(sess["expires_at"])
                if user is None or exp_dt <= now or not bool(user["is_active"]):
                    self._mem_sessions.pop(token_hash, None)
                    return None
                sess["last_seen_at"] = now.isoformat()
                return _safe_user_dict(user)

        def _op(conn: Any) -> dict[str, Any] | None:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT s.expires_at, u.id, u.email, u.display_name, u.is_active, u.created_at "
                    "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash = %s",
                    (token_hash,),
                )
                row = cur.fetchone()
                if row is None:
                    return None
                exp_dt = _parse_iso_dt(row[0])
                if exp_dt <= now or not bool(row[4]):
                    cur.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))
                    conn.commit()
                    return None
                cur.execute(
                    "UPDATE sessions SET last_seen_at = %s WHERE token_hash = %s",
                    (now.isoformat(), token_hash),
                )
                conn.commit()
                return _safe_user_tuple(row[1:])
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            return self._run_conn(_op)

    def revoke_session(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        token_hash = _hash_token(raw_token)
        if self.backend_name == "memory":
            with self._lock:
                self._mem_sessions.pop(token_hash, None)
            return

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                cur.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)

    def list_users(self) -> list[dict[str, Any]]:
        if self.backend_name == "memory":
            with self._lock:
                ordered = sorted(self._mem_users.values(), key=lambda u: str(u["created_at"]))
                return [_safe_user_dict(u) for u in ordered]

        def _op(conn: Any) -> list[dict[str, Any]]:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT id, email, display_name, is_active, created_at FROM users ORDER BY created_at ASC"
                )
                rows = cur.fetchall() or []
                return [_safe_user_tuple(r) for r in rows]
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            return self._run_conn(_op)

    def reset_password(self, email: str, new_password: str) -> bool:
        """Reset a user's password and revoke all of their existing sessions."""
        norm_email = _normalize_email(email)
        new_hash = hash_password(new_password)
        if self.backend_name == "memory":
            with self._lock:
                uid = self._mem_users_by_email.get(norm_email)
                if not uid or uid not in self._mem_users:
                    return False
                self._mem_users[uid]["password_hash"] = new_hash
                to_drop = [k for k, v in self._mem_sessions.items() if v["user_id"] == uid]
                for k in to_drop:
                    self._mem_sessions.pop(k, None)
                return True

        def _op(conn: Any) -> bool:
            cur = conn.cursor()
            try:
                cur.execute("SELECT id FROM users WHERE email = %s", (norm_email,))
                row = cur.fetchone()
                if row is None:
                    return False
                uid = str(row[0])
                cur.execute("UPDATE users SET password_hash = %s WHERE id = %s", (new_hash, uid))
                cur.execute("DELETE FROM sessions WHERE user_id = %s", (uid,))
                conn.commit()
                return True
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            ok = bool(self._run_conn(_op))
        if ok:
            _SECURITY_LOG.info("event=password_reset")
        return ok

    # --- Per-user Workspace Isolation ---

    def get_user_workspace(self, user_id: str) -> dict[str, Path]:
        """Return isolated per-user paths strictly contained under users_root/<user_id>."""
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        base_resolved = self.users_root.resolve()
        user_root = (base_resolved / user_id).resolve()
        if not user_root.is_relative_to(base_resolved):
            raise AuthError("Unsafe user workspace path.", code="INVALID_USER_ID")

        reports_dir = user_root / "reports"
        uploads_dir = user_root / "uploads"
        reports_dir.mkdir(parents=True, exist_ok=True)
        uploads_dir.mkdir(parents=True, exist_ok=True)
        return {
            "root": user_root,
            "preferences_path": user_root / "preferences.json",
            "settings_path": user_root / "settings.json",
            "reports_dir": reports_dir,
            "uploads_dir": uploads_dir,
        }

    # --- Per-user Preferences & Settings (JSONB in PostgreSQL) ---

    def save_user_preferences_json(self, user_id: str, prefs_dict: dict[str, Any]) -> None:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        if user_id == "default":
            return
        now_iso = _utc_now().isoformat()
        payload_json = json.dumps(prefs_dict, ensure_ascii=False)
        if self.backend_name == "memory":
            with self._lock:
                self._mem_preferences[user_id] = dict(prefs_dict)
            return

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                cur.execute(
                    "INSERT INTO user_preferences (user_id, data, updated_at) "
                    "VALUES (%s, %s::jsonb, %s) "
                    "ON CONFLICT (user_id) DO UPDATE SET data = EXCLUDED.data, updated_at = EXCLUDED.updated_at",
                    (user_id, payload_json, now_iso),
                )
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)

    def load_user_preferences_json(self, user_id: str) -> dict[str, Any] | None:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        if user_id == "default":
            return None
        if self.backend_name == "memory":
            with self._lock:
                data = self._mem_preferences.get(user_id)
                return dict(data) if data is not None else None

        def _op(conn: Any) -> dict[str, Any] | None:
            cur = conn.cursor()
            try:
                cur.execute("SELECT data FROM user_preferences WHERE user_id = %s", (user_id,))
                row = cur.fetchone()
                return _decode_jsonb(row[0]) if row is not None else None
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            return self._run_conn(_op)

    def delete_user_preferences_json(self, user_id: str) -> None:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        if user_id == "default":
            return
        if self.backend_name == "memory":
            with self._lock:
                self._mem_preferences.pop(user_id, None)
            return

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                cur.execute("DELETE FROM user_preferences WHERE user_id = %s", (user_id,))
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)

    def save_user_settings_json(self, user_id: str, settings_dict: dict[str, Any]) -> None:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        if user_id == "default":
            return
        now_iso = _utc_now().isoformat()
        payload_json = json.dumps(settings_dict, ensure_ascii=False)
        if self.backend_name == "memory":
            with self._lock:
                self._mem_settings[user_id] = dict(settings_dict)
            return

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                cur.execute(
                    "INSERT INTO user_settings (user_id, data, updated_at) "
                    "VALUES (%s, %s::jsonb, %s) "
                    "ON CONFLICT (user_id) DO UPDATE SET data = EXCLUDED.data, updated_at = EXCLUDED.updated_at",
                    (user_id, payload_json, now_iso),
                )
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)

    def load_user_settings_json(self, user_id: str) -> dict[str, Any] | None:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        if user_id == "default":
            return None
        if self.backend_name == "memory":
            with self._lock:
                data = self._mem_settings.get(user_id)
                return dict(data) if data is not None else None

        def _op(conn: Any) -> dict[str, Any] | None:
            cur = conn.cursor()
            try:
                cur.execute("SELECT data FROM user_settings WHERE user_id = %s", (user_id,))
                row = cur.fetchone()
                return _decode_jsonb(row[0]) if row is not None else None
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            return self._run_conn(_op)

    # --- Per-user Applied Jobs Tracking ---

    def get_applied_jobs(self, user_id: str) -> dict[str, str]:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        if self.backend_name == "memory":
            with self._lock:
                items = sorted(self._mem_applied.get(user_id, {}).items(), key=lambda kv: kv[1][0], reverse=True)
                return {job_id: meta[0] for job_id, meta in items}

        def _op(conn: Any) -> dict[str, str]:
            cur = conn.cursor()
            try:
                cur.execute(
                    "SELECT job_id, applied_at FROM applied_jobs WHERE user_id = %s ORDER BY applied_at DESC",
                    (user_id,),
                )
                rows = cur.fetchall() or []
                return {str(r[0]): _to_iso(r[1]) for r in rows}
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            return self._run_conn(_op)

    def set_applied_job(
        self,
        user_id: str,
        job_id: str,
        *,
        applied_date: str | None = None,
        notes: str = "",
    ) -> dict[str, str]:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        clean_job_id = str(job_id or "").strip()
        if not clean_job_id or len(clean_job_id) > 200:
            raise AuthError("Invalid job_id.", code="INVALID_JOB_ID")
        date_str = str(applied_date or "").strip()
        if not date_str or not _DATE_RE.match(date_str):
            date_str = _utc_now().date().isoformat()
        clean_notes = str(notes or "")[:1000]

        if self.backend_name == "memory":
            with self._lock:
                self._mem_applied[user_id][clean_job_id] = (date_str, clean_notes)
            return self.get_applied_jobs(user_id)

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                cur.execute(
                    "INSERT INTO applied_jobs (user_id, job_id, applied_at, notes) VALUES (%s, %s, %s, %s) "
                    "ON CONFLICT (user_id, job_id) DO UPDATE SET applied_at = EXCLUDED.applied_at, notes = EXCLUDED.notes",
                    (user_id, clean_job_id, date_str, clean_notes),
                )
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)
        return self.get_applied_jobs(user_id)

    def remove_applied_job(self, user_id: str, job_id: str) -> dict[str, str]:
        if not _USER_ID_RE.match(user_id):
            raise AuthError("Invalid user ID.", code="INVALID_USER_ID")
        clean_job_id = str(job_id or "").strip()
        if self.backend_name == "memory":
            with self._lock:
                if user_id in self._mem_applied:
                    self._mem_applied[user_id].pop(clean_job_id, None)
            return self.get_applied_jobs(user_id)

        def _op(conn: Any) -> None:
            cur = conn.cursor()
            try:
                cur.execute(
                    "DELETE FROM applied_jobs WHERE user_id = %s AND job_id = %s",
                    (user_id, clean_job_id),
                )
                conn.commit()
            finally:
                if hasattr(cur, "close"):
                    cur.close()

        with self._lock:
            self._run_conn(_op)
        return self.get_applied_jobs(user_id)
