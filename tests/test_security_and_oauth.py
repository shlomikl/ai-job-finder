"""Comprehensive offline tests for RolePulse security hardening and Google/LinkedIn/Facebook OAuth SSO."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_finder.auth import AuthError, AuthStore, hash_password
from job_finder.llm_client import _validate_base_url
from job_finder.oauth_providers import (
    OAuthConfig,
    OAuthError,
    OAuthStateStore,
    compute_facebook_appsecret_proof,
    exchange_code_and_fetch_profile,
)
from job_finder.web_server import create_server


class TestSecurityHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.auth_store = AuthStore(
            database_url="",
            users_root=self.root / "data" / "users",
            allow_memory_fallback=True,
        )
        self.oauth_cfg = OAuthConfig(
            google_client_id="gid-123",
            google_client_secret="gsec-123",
            linkedin_client_id="lid-123",
            linkedin_client_secret="lsec-123",
            facebook_client_id="fid-123",
            facebook_client_secret="fsec-123",
        )
        self.server = create_server(
            host="127.0.0.1",
            allow_remote_bind=True,
            port=0,
            reports_dir=self.root / "reports",
            data_dir=self.root / "data",
            preferences_path=self.root / "config" / "preferences.json",
            settings_path=self.root / "config" / "settings.json",
            auth_required=True,
            allow_registration=True,
            cookie_secure=True,
            app_name="RolePulse",
            app_domain="rolepulse.app",
            public_base_url="https://rolepulse.app",
            trust_proxy=True,
            allow_local_llm_urls=False,
            auth_store=self.auth_store,
            oauth_config=self.oauth_cfg,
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
        extra_headers: dict[str, str] | None = None,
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
        if extra_headers:
            headers.update(extra_headers)
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        set_cookies = resp.headers.get_all("Set-Cookie") or []
        if set_cookies:
            resp_headers["set-cookie-all"] = "\n".join(set_cookies)
            # Keep the session cookie in "set-cookie" if multiple Set-Cookie headers were emitted
            for sc in set_cookies:
                if "rolepulse_session=" in sc:
                    resp_headers["set-cookie"] = sc
                    break
        conn.close()
        return resp.status, resp_headers, data

    def _register_and_cookie(self, email: str, password: str = "StrongUnique!2026") -> tuple[str, str]:
        st, hdrs, raw = self._req(
            "POST",
            "/api/auth/register",
            {"email": email, "password": password, "display_name": "Tester"},
            extra_headers={"X-Forwarded-For": "203.0.113.10"},
        )
        self.assertEqual(st, 201)
        sc = hdrs["set-cookie"]
        self.assertIn("__Host-rolepulse_session=", sc)
        self.assertIn("secure", sc.lower())
        self.assertIn("httponly", sc.lower())
        self.assertIn("samesite=lax", sc.lower())
        return sc.split(";", 1)[0].strip(), json.loads(raw.decode("utf-8"))["user"]["id"]

    def test_security_headers_and_server_banner(self) -> None:
        st, hdrs, _ = self._req("GET", "/api/health")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("server"), "RolePulse")
        self.assertNotIn("python", hdrs.get("server", "").lower())
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs.get("x-frame-options"), "DENY")
        self.assertEqual(hdrs.get("referrer-policy"), "strict-origin-when-cross-origin")
        self.assertIn("camera=()", hdrs.get("permissions-policy", ""))
        self.assertEqual(hdrs.get("cross-origin-opener-policy"), "same-origin")
        self.assertEqual(hdrs.get("cross-origin-resource-policy"), "same-origin")
        self.assertIn("script-src 'self'", hdrs.get("content-security-policy", ""))
        self.assertNotIn("'unsafe-inline'", hdrs.get("content-security-policy", "").split("style-src")[0])
        self.assertIn("max-age=31536000", hdrs.get("strict-transport-security", ""))

    def test_origin_csrf_and_fetch_metadata_bypass_blocked(self) -> None:
        cookie, _ = self._register_and_cookie("csrf@example.com")
        # Regression test: previously allow_remote_bind=True allowed Origin: https://evil.com!
        st, _, _ = self._req(
            "POST",
            "/api/preferences",
            {"work_modes": ["Hybrid"]},
            cookie=cookie,
            extra_headers={"Origin": "https://evil.com"},
        )
        self.assertEqual(st, 403)

        st, _, _ = self._req(
            "POST",
            "/api/preferences",
            {"work_modes": ["Hybrid"]},
            cookie=cookie,
            extra_headers={"Origin": "", "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(st, 403)

        st, _, _ = self._req(
            "POST",
            "/api/preferences",
            {"work_modes": ["Hybrid"]},
            cookie=cookie,
            extra_headers={"Origin": "", "Referer": "https://evil.com/attack"},
        )
        self.assertEqual(st, 403)

    def test_api_key_file_and_ssrf_blocked(self) -> None:
        cookie, _ = self._register_and_cookie("ssrf@example.com")

        # Arbitrary file read blocked over HTTP
        st, _, raw = self._req(
            "POST",
            "/api/llm/config",
            {"provider": "claude", "api_key_file": "/etc/passwd"},
            cookie=cookie,
        )
        self.assertEqual(st, 400)
        self.assertIn("api_key_file", json.loads(raw.decode("utf-8"))["error"])

        # SSRF blocked URLs in multi-user mode
        for bad_url in (
            "http://169.254.169.254/latest/meta-data/",
            "https://metadata.google.internal/computeMetadata/v1/",
            "http://127.0.0.1:5432/",
            "https://127.0.0.1:11434/v1",
            "https://10.0.0.1:8080/v1",
            "https://100.64.0.5/v1",
            "https://user:pass@api.openai.com/v1",
            "http://api.openai.com/v1",
        ):
            st, _, _ = self._req(
                "POST",
                "/api/llm/config",
                {"provider": "openai_compatible", "base_url": bad_url},
                cookie=cookie,
            )
            self.assertEqual(st, 400, f"Expected SSRF rejection for {bad_url}")

        # Direct validator sanity check: metadata IP blocked even when allow_local=True
        with self.assertRaises(ValueError):
            _validate_base_url("http://169.254.169.254/latest/meta-data/", allow_local=True)

    def test_upload_magic_bytes_validation(self) -> None:
        cookie, _ = self._register_and_cookie("upload@example.com")
        for fname, content in (
            ("fake.pdf", b"not actually a pdf"),
            ("fake.docx", b"not actually a zip"),
            ("evil.txt", b"hello\x00binary"),
        ):
            b64 = base64.b64encode(content).decode("ascii")
            st, _, _ = self._req(
                "POST",
                "/api/resume/analyze",
                {"filename": fname, "content_base64": b64, "use_gemini": False},
                cookie=cookie,
            )
            self.assertEqual(st, 400, f"Expected magic-byte rejection for {fname}")

    def test_multi_user_host_isolation_and_no_path_leak(self) -> None:
        cookie, _ = self._register_and_cookie("iso@example.com")
        # Host Gemini browser OAuth disabled in multi-user mode
        st, _, _ = self._req("POST", "/api/gemini/login", {}, cookie=cookie)
        self.assertEqual(st, 403)
        st, _, _ = self._req("POST", "/api/gemini/logout", {}, cookie=cookie)
        self.assertEqual(st, 403)

        # Raw filesystem paths omitted for authenticated users
        st, _, raw_prefs = self._req("GET", "/api/preferences", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertNotIn("preferences_path", json.loads(raw_prefs.decode("utf-8")))

        st, _, raw_status = self._req("GET", "/api/status", cookie=cookie)
        self.assertEqual(st, 200)
        self.assertNotIn("path", json.loads(raw_status.decode("utf-8"))["resume"])

    def test_password_policy_session_fixation_and_registration_rate_limit(self) -> None:
        # Weak & oversized passwords rejected
        for bad_pw in ("short", "password123", "        ", "A" * 129):
            with self.assertRaises(AuthError):
                hash_password(bad_pw)

        # Session fixation: login revokes old session cookie
        old_cookie, _ = self._register_and_cookie("fixation@example.com", "GoodPassword!99")
        old_tok = old_cookie.split("=", 1)[1]
        self.assertIsNotNone(self.auth_store.get_user_by_session(old_tok))
        st, hdrs, _ = self._req(
            "POST",
            "/api/auth/login",
            {"email": "fixation@example.com", "password": "GoodPassword!99"},
            cookie=old_cookie,
        )
        self.assertEqual(st, 200)
        new_cookie = hdrs["set-cookie"].split(";", 1)[0].strip()
        new_tok = new_cookie.split("=", 1)[1]
        self.assertNotEqual(old_tok, new_tok)
        self.assertIsNone(self.auth_store.get_user_by_session(old_tok))
        self.assertIsNotNone(self.auth_store.get_user_by_session(new_tok))

        # Registration rate limit (15 per IP per 15 min)
        rl_ip = "198.51.100.77"
        hit_429 = False
        for i in range(18):
            st, hdrs, _ = self._req(
                "POST",
                "/api/auth/register",
                {"email": f"rl{i}@example.com", "password": "StrongUnique!2026"},
                extra_headers={"X-Forwarded-For": rl_ip},
            )
            if st == 429:
                hit_429 = True
                self.assertIn("retry-after", hdrs)
                break
        self.assertTrue(hit_429)

    def test_oauth_social_login_google_linkedin_facebook(self) -> None:
        # /api/auth/me exposes RolePulse + all 3 OAuth providers (no secrets)
        st, _, raw_me = self._req("GET", "/api/auth/me")
        self.assertEqual(st, 200)
        me = json.loads(raw_me.decode("utf-8"))
        self.assertEqual(me["app_name"], "RolePulse")
        self.assertEqual(me["app_domain"], "rolepulse.app")
        provs = {p["id"]: p for p in me["oauth_providers"]}
        self.assertEqual(set(provs.keys()), {"google", "linkedin", "facebook"})
        for pid in ("google", "linkedin", "facebook"):
            self.assertTrue(provs[pid]["configured"])
        self.assertNotIn("gsec-123", raw_me.decode("utf-8"))

        # Start Google OAuth -> sets HttpOnly state cookie & redirects with PKCE S256
        st, hdrs, _ = self._req("GET", "/auth/oauth/google/start?next=%2Fpreferences")
        self.assertEqual(st, 302)
        loc = hdrs["location"]
        parsed = urllib.parse.urlsplit(loc)
        qs = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "accounts.google.com")
        self.assertEqual(qs["code_challenge_method"], ["S256"])
        self.assertEqual(qs["redirect_uri"], ["https://rolepulse.app/auth/oauth/google/callback"])
        state_val = qs["state"][0]
        state_cookie = hdrs["set-cookie"].split(";", 1)[0].strip()
        self.assertIn("__Host-rolepulse_oauth_state=", state_cookie)

        # Tampered state / missing cookie must fail safely (no session cookie!)
        st, bad_hdrs, _ = self._req(
            "GET",
            f"/auth/oauth/google/callback?code=abc&state={state_val}",
        )
        self.assertEqual(st, 302)
        self.assertIn("oauth_error=", bad_hdrs["location"])
        self.assertNotIn("__Host-rolepulse_session=", bad_hdrs.get("set-cookie", ""))

        # Valid Google callback creates user & logs in
        st, start_hdrs, _ = self._req("GET", "/auth/oauth/google/start?next=%2Fpreferences")
        g_state = urllib.parse.parse_qs(urllib.parse.urlsplit(start_hdrs["location"]).query)["state"][0]
        g_cookie = start_hdrs["set-cookie"].split(";", 1)[0].strip()
        with patch(
            "job_finder.web_server.exchange_code_and_fetch_profile",
            return_value={
                "provider": "google",
                "provider_user_id": "g-sub-1",
                "email": "sso@example.com",
                "email_verified": True,
                "display_name": "SSO User",
                "avatar_url": "https://lh3.googleusercontent.com/pic",
            },
        ):
            st, cb_hdrs, _ = self._req(
                "GET",
                f"/auth/oauth/google/callback?code=validcode&state={g_state}",
                cookie=g_cookie,
            )
        self.assertEqual(st, 302)
        self.assertEqual(cb_hdrs["location"], "/preferences")
        session_cookie = cb_hdrs["set-cookie"].split(";", 1)[0].strip()
        self.assertIn("__Host-rolepulse_session=", session_cookie)

        st, _, raw = self._req("GET", "/api/auth/me", cookie=session_cookie)
        google_uid = json.loads(raw.decode("utf-8"))["user"]["id"]

        # LinkedIn login with same VERIFIED email links cleanly to same user ID
        st, start_hdrs, _ = self._req("GET", "/auth/oauth/linkedin/start?next=/")
        l_state = urllib.parse.parse_qs(urllib.parse.urlsplit(start_hdrs["location"]).query)["state"][0]
        l_cookie = start_hdrs["set-cookie"].split(";", 1)[0].strip()
        with patch(
            "job_finder.web_server.exchange_code_and_fetch_profile",
            return_value={
                "provider": "linkedin",
                "provider_user_id": "li-sub-99",
                "email": "sso@example.com",
                "email_verified": True,
                "display_name": "SSO User",
                "avatar_url": "",
            },
        ):
            st, cb_hdrs, _ = self._req(
                "GET",
                f"/auth/oauth/linkedin/callback?code=licode&state={l_state}",
                cookie=l_cookie,
            )
        self.assertEqual(st, 302)
        li_session = cb_hdrs["set-cookie"].split(";", 1)[0].strip()
        st, _, raw = self._req("GET", "/api/auth/me", cookie=li_session)
        self.assertEqual(json.loads(raw.decode("utf-8"))["user"]["id"], google_uid)

        # Unverified email from another provider must NOT auto-link to existing account!
        with self.assertRaises(AuthError) as exc_ctx:
            self.auth_store.find_or_create_oauth_user(
                provider="facebook",
                provider_user_id="fb-unverified-1",
                email="sso@example.com",
                email_verified=False,
            )
        self.assertEqual(exc_ctx.exception.status_code, 403)

    def test_facebook_appsecret_proof_and_exchange(self) -> None:
        proof = compute_facebook_appsecret_proof("tok_abc", "fsec-123")
        expected = hmac.new(b"fsec-123", b"tok_abc", hashlib.sha256).hexdigest()
        self.assertEqual(proof, expected)

        calls: list[Any] = []

        class _FakeResp:
            def __init__(self, obj: dict[str, Any]) -> None:
                self._raw = json.dumps(obj).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> "_FakeResp":
                return self

            def __exit__(self, *args: Any) -> None:
                return None

        def fake_urlopen(req: Any, timeout: int = 15, context: Any = None) -> _FakeResp:
            calls.append(req.full_url)
            if "oauth/access_token" in req.full_url:
                return _FakeResp({"access_token": "tok_abc"})
            return _FakeResp(
                {
                    "id": "fb-42",
                    "name": "Maya Levi",
                    "email": "maya@example.com",
                    "picture": {"data": {"url": "https://graph.facebook.com/pic.jpg"}},
                }
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            prof = exchange_code_and_fetch_profile(
                "facebook",
                self.oauth_cfg,
                code="fbcode",
                redirect_uri="https://rolepulse.app/auth/oauth/facebook/callback",
            )
        self.assertEqual(prof["provider"], "facebook")
        self.assertEqual(prof["provider_user_id"], "fb-42")
        self.assertEqual(prof["email"], "maya@example.com")
        self.assertIn(f"appsecret_proof={expected}", calls[1])

    def test_oauth_state_store_rejects_replay_and_mismatch(self) -> None:
        store = OAuthStateStore(ttl_seconds=60.0)
        state, binding, verifier, challenge = store.create_state("google", "/preferences", "https://rolepulse.app/cb")
        self.assertTrue(verifier and challenge)
        with self.assertRaises(OAuthError):
            store.consume_state("linkedin", state, binding)
        # Wrong provider popped state? Consume again should fail either way
        state2, binding2, _, _ = store.create_state("google", "/", "https://rolepulse.app/cb")
        consumed = store.consume_state("google", state2, binding2)
        self.assertEqual(consumed["next_path"], "/")
        # Replay rejected
        with self.assertRaises(OAuthError):
            store.consume_state("google", state2, binding2)

    def test_topbar_account_menu_and_preferences_link(self) -> None:
        from job_finder.models import DedupStats, PipelineReport, ResumeProfile, SearchPreferences
        from job_finder.report_generator import render_index_html, render_market_insights_html

        dummy_report = PipelineReport(
            generated_at="2026-12-31T10:00:00Z",
            mode="resume_only",
            is_demo=False,
            resume=ResumeProfile(source_file="cv.md", candidate_name="Alex"),
            preferences=SearchPreferences(),
            dedup_stats=DedupStats(),
            matched_jobs=[],
        )
        for html_out in (render_index_html(dummy_report), render_market_insights_html(dummy_report)):
            self.assertIn('id="auth-signin-link"', html_out)
            self.assertIn('id="auth-user-menu"', html_out)
            self.assertIn('href="/preferences"', html_out)

        cookie, _ = self._register_and_cookie("ui-check@example.com")
        st, _, raw = self._req("GET", "/preferences", cookie=cookie)
        self.assertEqual(st, 200)
        prefs_html = raw.decode("utf-8")
        self.assertIn('id="auth-signin-link"', prefs_html)
        self.assertIn('id="auth-user-menu"', prefs_html)
        self.assertIn('id="account-section"', prefs_html)
        self.assertIn("brand-logo", prefs_html)

        # Favicon & logo.svg served publicly with image/svg+xml
        st_fav, hdrs_fav, body_fav = self._req("GET", "/favicon.ico")
        self.assertEqual(st_fav, 200)
        self.assertIn("image/svg+xml", hdrs_fav.get("content-type", ""))
        self.assertIn(b"<svg", body_fav)

        st_logo, hdrs_logo, body_logo = self._req("GET", "/web_assets/logo.svg")
        self.assertEqual(st_logo, 200)
        self.assertIn("image/svg+xml", hdrs_logo.get("content-type", ""))
        self.assertIn(b"<svg", body_logo)


if __name__ == "__main__":
    unittest.main()
