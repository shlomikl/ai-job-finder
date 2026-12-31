"""Offline tests for PostgreSQL-only multi-user AuthStore and HTTP isolation."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from job_finder.auth import (
    AuthError,
    AuthRateLimitError,
    AuthStore,
    POSTGRES_SCHEMA_STATEMENTS,
    hash_password,
    validate_postgres_url,
    verify_password,
)
from job_finder.web_server import create_server


class _FakeUniqueError(Exception):
    sqlstate = "23505"


class _FakeCursor:
    def __init__(self, db: "_FakePostgresDB") -> None:
        self._db = db
        self._rows: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> None:
        norm = " ".join(sql.strip().split())
        self._db.executed.append((norm, params))
        self._rows = []

        if norm == "SELECT 1":
            self._rows = [(1,)]
            return

        if norm.startswith("CREATE TABLE IF NOT EXISTS") or norm.startswith("CREATE INDEX IF NOT EXISTS"):
            return

        p = params or ()
        if norm.startswith("INSERT INTO users "):
            uid, email, display_name, pw_hash, created_at = p
            for existing in self._db.users.values():
                if existing[1] == email:
                    raise _FakeUniqueError("duplicate key value violates unique constraint")
            self._db.users[uid] = (uid, email, display_name, pw_hash, True, created_at)
            return

        if norm.startswith("SELECT id, email, display_name, password_hash, is_active, created_at FROM users WHERE email = %s"):
            email = p[0]
            for rec in self._db.users.values():
                if rec[1] == email:
                    self._rows = [rec]
                    return
            return

        if norm.startswith("SELECT id, email, display_name, is_active, created_at FROM users ORDER BY created_at ASC"):
            ordered = sorted(self._db.users.values(), key=lambda r: str(r[5]))
            self._rows = [(r[0], r[1], r[2], r[4], r[5]) for r in ordered]
            return

        if norm.startswith("SELECT id FROM users WHERE email = %s"):
            email = p[0]
            for rec in self._db.users.values():
                if rec[1] == email:
                    self._rows = [(rec[0],)]
                    return
            return

        if norm.startswith("UPDATE users SET password_hash = %s WHERE id = %s"):
            pw_hash, uid = p
            rec = self._db.users.get(uid)
            if rec is not None:
                self._db.users[uid] = (rec[0], rec[1], rec[2], pw_hash, rec[4], rec[5])
            return

        if norm.startswith("INSERT INTO sessions "):
            token_hash, user_id, created_at, expires_at, last_seen_at = p
            self._db.sessions[token_hash] = [token_hash, user_id, created_at, expires_at, last_seen_at]
            return

        if norm.startswith("SELECT s.expires_at, u.id, u.email, u.display_name, u.is_active, u.created_at FROM sessions s JOIN users u"):
            token_hash = p[0]
            sess = self._db.sessions.get(token_hash)
            if sess is not None:
                user = self._db.users.get(sess[1])
                if user is not None:
                    self._rows = [(sess[3], user[0], user[1], user[2], user[4], user[5])]
            return

        if norm.startswith("UPDATE sessions SET last_seen_at = %s WHERE token_hash = %s"):
            last_seen, token_hash = p
            if token_hash in self._db.sessions:
                self._db.sessions[token_hash][4] = last_seen
            return

        if norm.startswith("DELETE FROM sessions WHERE token_hash = %s"):
            self._db.sessions.pop(p[0], None)
            return

        if norm.startswith("DELETE FROM sessions WHERE user_id = %s"):
            uid = p[0]
            for th in [k for k, v in self._db.sessions.items() if v[1] == uid]:
                self._db.sessions.pop(th, None)
            return

        if norm.startswith("DELETE FROM sessions WHERE expires_at <= %s"):
            cutoff = str(p[0])
            for th in [k for k, v in self._db.sessions.items() if str(v[3]) <= cutoff]:
                self._db.sessions.pop(th, None)
            return

        if norm.startswith("INSERT INTO user_preferences "):
            uid, data_json, _updated_at = p
            self._db.preferences[uid] = json.loads(data_json)
            return

        if norm.startswith("SELECT data FROM user_preferences WHERE user_id = %s"):
            if p[0] in self._db.preferences:
                self._rows = [(self._db.preferences[p[0]],)]
            return

        if norm.startswith("DELETE FROM user_preferences WHERE user_id = %s"):
            self._db.preferences.pop(p[0], None)
            return

        if norm.startswith("INSERT INTO user_settings "):
            uid, data_json, _updated_at = p
            self._db.settings[uid] = json.loads(data_json)
            return

        if norm.startswith("SELECT data FROM user_settings WHERE user_id = %s"):
            if p[0] in self._db.settings:
                self._rows = [(self._db.settings[p[0]],)]
            return

        if norm.startswith("SELECT job_id, applied_at FROM applied_jobs WHERE user_id = %s"):
            uid = p[0]
            items = sorted(self._db.applied.get(uid, {}).items(), key=lambda kv: kv[1][0], reverse=True)
            self._rows = [(job_id, meta[0]) for job_id, meta in items]
            return

        if norm.startswith("INSERT INTO applied_jobs "):
            uid, job_id, applied_at, notes = p
            self._db.applied.setdefault(uid, {})[job_id] = (applied_at, notes)
            return

        if norm.startswith("DELETE FROM applied_jobs WHERE user_id = %s AND job_id = %s"):
            uid, job_id = p
            self._db.applied.get(uid, {}).pop(job_id, None)
            return

        raise AssertionError(f"Unhandled SQL in fake Postgres DB: {norm}")

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._rows)

    def close(self) -> None:
        pass


class _FakePostgresConn:
    def __init__(self, db: "_FakePostgresDB") -> None:
        self._db = db
        self.commits = 0

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self._db)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


class _FakePostgresDB:
    def __init__(self) -> None:
        self.executed: list[tuple[str, tuple[Any, ...] | None]] = []
        self.users: dict[str, tuple[Any, ...]] = {}
        self.sessions: dict[str, list[Any]] = {}
        self.preferences: dict[str, dict[str, Any]] = {}
        self.settings: dict[str, dict[str, Any]] = {}
        self.applied: dict[str, dict[str, tuple[str, str]]] = {}

    def connect(self) -> _FakePostgresConn:
        return _FakePostgresConn(self)


class TestPostgresAuthStore(unittest.TestCase):
    def test_zero_sqlite_references(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        for rel in ("job_finder/auth.py", "job_finder/web_server.py"):
            content = (repo_root / rel).read_text(encoding="utf-8")
            self.assertNotIn("import sqlite3", content, f"Found sqlite3 import in {rel}")
            self.assertNotIn("auth.db", content, f"Found legacy auth.db path in {rel}")

    def test_url_validation_rejects_sqlite(self) -> None:
        self.assertEqual(
            validate_postgres_url("postgresql://user:pass@localhost:5432/app"),
            "postgresql://user:pass@localhost:5432/app",
        )
        self.assertEqual(
            validate_postgres_url("postgres://user:pass@db:5432/app?sslmode=require"),
            "postgres://user:pass@db:5432/app?sslmode=require",
        )
        with self.assertRaises(ValueError):
            validate_postgres_url("sqlite:///tmp/test.db")
        with self.assertRaises(ValueError):
            validate_postgres_url("mysql://user:pass@localhost/app")
        with self.assertRaises(ValueError):
            validate_postgres_url("postgresql:///nohost")

    def test_missing_database_url_raises_without_memory_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError) as ctx:
                AuthStore(database_url="", users_root=Path(tmp) / "users", allow_memory_fallback=False)
            self.assertIn("PostgreSQL DATABASE_URL", str(ctx.exception))

    def test_password_hashing_and_verification(self) -> None:
        pw_hash = hash_password("StrongPass!2026")
        self.assertTrue(pw_hash.startswith("scrypt$"))
        self.assertTrue(verify_password("StrongPass!2026", pw_hash))
        self.assertFalse(verify_password("WrongPass!2026", pw_hash))
        with self.assertRaises(AuthError):
            hash_password("short")

    def test_postgres_schema_and_crud_via_fake_dbapi(self) -> None:
        db = _FakePostgresDB()
        with tempfile.TemporaryDirectory() as tmp:
            store = AuthStore(
                users_root=Path(tmp) / "users",
                connection_factory=db.connect,
            )
            self.assertEqual(store.backend_name, "postgresql")
            self.assertTrue(store.ping())

            joined_sql = "\n".join(stmt for stmt, _ in db.executed)
            for table in ("users", "sessions", "user_preferences", "user_settings", "applied_jobs", "oauth_identities"):
                self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", joined_sql)
            self.assertIn("CREATE INDEX IF NOT EXISTS idx_sessions_user_id", joined_sql)
            self.assertIn("CREATE INDEX IF NOT EXISTS idx_oauth_identities_user_id", joined_sql)
            self.assertEqual(len(POSTGRES_SCHEMA_STATEMENTS), 8)

            user = store.register_user("Alice@Example.com", "AliceSecret123", "Alice")
            self.assertEqual(user["email"], "alice@example.com")

            # Duplicate email -> 409
            with self.assertRaises(AuthError) as dup_ctx:
                store.register_user("alice@example.com", "AnotherSecret1", "Alice 2")
            self.assertEqual(dup_ctx.exception.status_code, 409)

            # Authenticate & session lifecycle
            authed = store.authenticate("alice@example.com", "AliceSecret123", client_ip="127.0.0.1")
            self.assertEqual(authed["id"], user["id"])
            token, _ = store.create_session(user["id"])
            self.assertEqual(store.get_user_by_session(token)["id"], user["id"])

            # Verify no raw SQLite placeholders (?) were used in parameterized queries
            for stmt, params in db.executed:
                if params:
                    self.assertIn("%s", stmt)
                    self.assertNotIn("?", stmt)

            # JSONB prefs & settings
            store.save_user_preferences_json(user["id"], {"work_modes": ["Hybrid"]})
            self.assertEqual(store.load_user_preferences_json(user["id"]), {"work_modes": ["Hybrid"]})
            store.delete_user_preferences_json(user["id"])
            self.assertIsNone(store.load_user_preferences_json(user["id"]))

            store.save_user_settings_json(user["id"], {"llm_provider": "claude"})
            self.assertEqual(store.load_user_settings_json(user["id"]), {"llm_provider": "claude"})

            # Applied jobs
            applied = store.set_applied_job(user["id"], "job-101", applied_date="2026-12-31")
            self.assertEqual(applied, {"job-101": "2026-12-31"})
            applied = store.remove_applied_job(user["id"], "job-101")
            self.assertEqual(applied, {})

            # Reset password revokes existing session
            self.assertTrue(store.reset_password("alice@example.com", "NewAlicePass456"))
            self.assertIsNone(store.get_user_by_session(token))
            self.assertEqual(store.authenticate("alice@example.com", "NewAlicePass456")["id"], user["id"])

            # Rate limiting
            for _ in range(10):
                with self.assertRaises(AuthError):
                    store.authenticate("alice@example.com", "WrongPassword!", client_ip="10.0.0.9")
            with self.assertRaises(AuthRateLimitError) as rl_ctx:
                store.authenticate("alice@example.com", "WrongPassword!", client_ip="10.0.0.9")
            self.assertEqual(rl_ctx.exception.status_code, 429)
            self.assertGreater(rl_ctx.exception.retry_after, 0)


class TestMultiUserHTTPIsolation(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = _FakePostgresDB()
        self.auth_store = AuthStore(
            users_root=self.root / "data" / "users",
            connection_factory=self.db.connect,
        )
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            reports_dir=self.root / "reports",
            data_dir=self.root / "data",
            preferences_path=self.root / "config" / "preferences.json",
            settings_path=self.root / "config" / "settings.json",
            auth_required=True,
            allow_registration=True,
            auth_store=self.auth_store,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3.0)
        self.tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        cookie: str | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers: dict[str, str] = {"Host": f"127.0.0.1:{self.port}"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        conn.close()
        return resp.status, resp_headers, data

    @staticmethod
    def _cookie_pair(set_cookie: str) -> str:
        return set_cookie.split(";", 1)[0].strip()

    def test_auth_enforcement_and_full_two_user_isolation(self) -> None:
        # 1. /api/health reports PostgreSQL backend ok
        st, _, raw = self._req("GET", "/api/health")
        self.assertEqual(st, 200)
        health = json.loads(raw.decode("utf-8"))
        self.assertEqual(health["database"], {"backend": "postgresql", "ok": True})
        self.assertTrue(health["auth_required"])

        # 2. Unauthenticated browser & API checks
        st, hdrs, _ = self._req("GET", "/")
        self.assertEqual(st, 302)
        self.assertEqual(hdrs["location"], "/login?next=/")
        st, _, _ = self._req("GET", "/api/preferences")
        self.assertEqual(st, 401)

        # 3. Register User A and User B; verify secure cookie flags
        st, hdrs_a, raw_a = self._req(
            "POST",
            "/api/auth/register",
            {"email": "usera@example.com", "password": "PasswordA123!", "display_name": "User A"},
        )
        self.assertEqual(st, 201)
        self.assertIn("httponly", hdrs_a["set-cookie"].lower())
        self.assertIn("samesite=lax", hdrs_a["set-cookie"].lower())
        cookie_a = self._cookie_pair(hdrs_a["set-cookie"])
        uid_a = json.loads(raw_a.decode("utf-8"))["user"]["id"]

        st, hdrs_b, raw_b = self._req(
            "POST",
            "/api/auth/register",
            {"email": "userb@example.com", "password": "PasswordB123!", "display_name": "User B"},
        )
        self.assertEqual(st, 201)
        cookie_b = self._cookie_pair(hdrs_b["set-cookie"])
        uid_b = json.loads(raw_b.decode("utf-8"))["user"]["id"]
        self.assertNotEqual(uid_a, uid_b)

        # 4. Isolated preferences (also persisted in Postgres JSONB)
        st, _, _ = self._req("POST", "/api/preferences", {"work_modes": ["Hybrid"]}, cookie=cookie_a)
        self.assertEqual(st, 200)
        st, _, _ = self._req("POST", "/api/preferences", {"work_modes": ["Remote"]}, cookie=cookie_b)
        self.assertEqual(st, 200)
        self.assertEqual(self.db.preferences[uid_a]["work_modes"], ["Hybrid"])
        self.assertEqual(self.db.preferences[uid_b]["work_modes"], ["Remote"])

        st, _, raw = self._req("GET", "/api/preferences", cookie=cookie_a)
        self.assertEqual(json.loads(raw.decode("utf-8"))["preferences"]["work_modes"], ["Hybrid"])
        st, _, raw = self._req("GET", "/api/preferences", cookie=cookie_b)
        self.assertEqual(json.loads(raw.decode("utf-8"))["preferences"]["work_modes"], ["Remote"])

        # 5. Isolated LLM settings
        st, _, _ = self._req("POST", "/api/llm/config", {"provider": "claude", "model": "claude-sonnet-4-20250514"}, cookie=cookie_a)
        self.assertEqual(st, 200)
        st, _, _ = self._req("POST", "/api/llm/config", {"provider": "openai", "model": "gpt-4o"}, cookie=cookie_b)
        self.assertEqual(st, 200)
        self.assertEqual(self.db.settings[uid_a]["llm_provider"], "claude")
        self.assertEqual(self.db.settings[uid_b]["llm_provider"], "openai")

        # 6. Isolated applied jobs
        st, _, _ = self._req("PUT", "/api/applied", {"job_id": "job-alpha", "applied": True}, cookie=cookie_a)
        self.assertEqual(st, 200)
        st, _, raw = self._req("GET", "/api/applied", cookie=cookie_a)
        self.assertIn("job-alpha", json.loads(raw.decode("utf-8"))["applied"])
        st, _, raw = self._req("GET", "/api/applied", cookie=cookie_b)
        self.assertEqual(json.loads(raw.decode("utf-8"))["applied"], {})

        # 7. Isolated reports directories
        ws_a = self.auth_store.get_user_workspace(uid_a)
        ws_b = self.auth_store.get_user_workspace(uid_b)
        (ws_a["reports_dir"] / "index.html").write_text("<h1>User A Report</h1>", encoding="utf-8")
        (ws_b["reports_dir"] / "index.html").write_text("<h1>User B Report</h1>", encoding="utf-8")
        st, _, raw = self._req("GET", "/", cookie=cookie_a)
        self.assertEqual(st, 200)
        self.assertIn(b"User A Report", raw)
        st, _, raw = self._req("GET", "/", cookie=cookie_b)
        self.assertEqual(st, 200)
        self.assertIn(b"User B Report", raw)

        # 8. Logout revokes session
        st, _, _ = self._req("POST", "/api/auth/logout", {}, cookie=cookie_a)
        self.assertEqual(st, 200)
        st, _, raw = self._req("GET", "/api/auth/me", cookie=cookie_a)
        self.assertFalse(json.loads(raw.decode("utf-8"))["authenticated"])
        st, _, _ = self._req("GET", "/api/preferences", cookie=cookie_a)
        self.assertEqual(st, 401)


if __name__ == "__main__":
    unittest.main()
