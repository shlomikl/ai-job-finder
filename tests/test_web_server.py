"""Tests for job_finder.web_server (localhost-only HTTP server, APIs, and traversal security)."""

from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_finder.web_server import create_server


class TestWebServer(unittest.TestCase):
    """Integration tests against ThreadingHTTPServer bound to 127.0.0.1 on an ephemeral port."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)
        root = Path(self._tmpdir.name)
        self.reports_dir = root / "reports"
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.preferences_path = root / "config" / "preferences.json"
        self.settings_path = root / "config" / "settings.json"
        self.missing_oauth_creds = root / "missing_oauth_creds.json"
        self.temp_last_run = root / "data" / "last_run.json"

        oauth_patcher = patch(
            "job_finder.gemini_client._probe_agy_login_status",
            return_value=(False, ""),
        )
        oauth_patcher.start()
        self.addCleanup(oauth_patcher.stop)
        from job_finder.gemini_client import _invalidate_oauth_status_cache
        _invalidate_oauth_status_cache()

        self.server = create_server(
            port=0,
            reports_dir=self.reports_dir,
            preferences_path=self.preferences_path,
            settings_path=self.settings_path,
        )
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)

    def _stop_server(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | str | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            req_headers = dict(headers or {})
            payload: bytes | None = None
            if isinstance(body, str):
                payload = body.encode("utf-8")
            elif isinstance(body, bytes):
                payload = body
            if payload is not None and "Content-Length" not in req_headers:
                req_headers["Content-Length"] = str(len(payload))
            conn.request(method, path, body=payload, headers=req_headers)
            resp = conn.getresponse()
            data = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, data
        finally:
            conn.close()

    def _request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json; charset=utf-8"} if body is not None else {}
        status, _, raw = self._request(method, path, body=body, headers=headers)
        return status, json.loads(raw.decode("utf-8"))

    def test_binds_strictly_to_loopback_ephemeral_port(self) -> None:
        self.assertEqual(self.host, "127.0.0.1")
        self.assertGreater(self.port, 0)

    def test_static_pages_status_and_api_run_workflow(self) -> None:
        # Before running pipeline, GET / serves fallback HTML notice
        status, headers, raw = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))
        self.assertIn("Jobs data: Goozali", raw.decode("utf-8"))

        # GET /preferences & /web_assets/styles.css
        status, headers, raw = self._request("GET", "/preferences")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))

        status, headers, raw = self._request("GET", "/web_assets/styles.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", headers.get("content-type", ""))
        self.assertGreater(len(raw), 50)

        # GET /api/status
        status, status_data = self._request_json("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertIn("resume", status_data)
        self.assertIn("preferences", status_data)
        self.assertIn("goozali", status_data)
        self.assertEqual(status_data["goozali"]["attribution"], "Jobs data: Goozali")
        self.assertFalse(status_data["reports_ready"])

        # POST /api/run with use_samples=True into isolated temp reports_dir
        with (
            patch("job_finder.pipeline.DEFAULT_LAST_RUN_PATH", self.temp_last_run),
            patch("job_finder.web_server.DEFAULT_LAST_RUN_PATH", self.temp_last_run),
        ):
            status, run_data = self._request_json("POST", "/api/run", {"use_samples": True})
            self.assertEqual(status, 200)
            self.assertEqual(run_data["status"], "ok")
            self.assertTrue(run_data["is_demo"])
            self.assertEqual(run_data["matched_count"], 14)
            self.assertEqual(run_data["duplicates_removed"], 4)
            self.assertEqual(run_data["prep_count"], 5)

            # Verify reports are now served cleanly
            status, headers, raw = self._request("GET", "/")
            self.assertEqual(status, 200)
            index_text = raw.decode("utf-8")
            self.assertIn("Ranked Job Opportunities", index_text)
            self.assertIn("Jobs data: Goozali", index_text)

            status, headers, raw = self._request("GET", "/market-insights.html")
            self.assertEqual(status, 200)
            self.assertIn("text/html", headers.get("content-type", ""))
            self.assertIn("Market Insights", raw.decode("utf-8"))

            status, headers, raw = self._request("GET", "/assets/styles.css")
            self.assertEqual(status, 200)
            self.assertIn("text/css", headers.get("content-type", ""))

            status, status_after = self._request_json("GET", "/api/status")
            self.assertEqual(status, 200)
            self.assertTrue(status_after["reports_ready"])

    def test_preferences_crud_and_error_handling(self) -> None:
        # Initial GET /api/preferences is Resume-Only
        status, data = self._request_json("GET", "/api/preferences")
        self.assertEqual(status, 200)
        self.assertTrue(data["is_resume_only"])

        # Valid POST /api/preferences
        status, updated = self._request_json(
            "POST",
            "/api/preferences",
            {
                "work_modes": ["Remote", "Hybrid"],
                "locations": ["Tel Aviv", "תל אביב"],
                "max_applicants": 75,
                "min_match_score": 65,
                "ai_only": True,
            },
        )
        self.assertEqual(status, 200)
        self.assertFalse(updated["is_resume_only"])
        self.assertEqual(updated["preferences"]["work_modes"], ["Remote", "Hybrid"])
        self.assertEqual(updated["preferences"]["max_applicants"], 75)
        self.assertTrue(self.preferences_path.exists())

        # Confirm GET reflects persisted preferences
        status, fetched = self._request_json("GET", "/api/preferences")
        self.assertEqual(status, 200)
        self.assertFalse(fetched["is_resume_only"])
        self.assertIn("תל אביב", fetched["preferences"]["locations"])

        # Invalid JSON body returns HTTP 400
        status, _, raw = self._request(
            "POST",
            "/api/preferences",
            body="{invalid-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        err = json.loads(raw.decode("utf-8"))
        self.assertIn("error", err)

        # Invalid numeric bound returns HTTP 400
        status, err_bounds = self._request_json(
            "POST",
            "/api/preferences",
            {"min_match_score": 500},
        )
        self.assertEqual(status, 400)
        self.assertIn("error", err_bounds)

        # DELETE /api/preferences resets cleanly to Resume-Only mode
        status, deleted = self._request_json("DELETE", "/api/preferences")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["is_resume_only"])
        self.assertFalse(self.preferences_path.exists())

        status, after_delete = self._request_json("GET", "/api/preferences")
        self.assertEqual(status, 200)
        self.assertTrue(after_delete["is_resume_only"])

    def test_on_demand_prep_generation_endpoint(self) -> None:
        from job_finder.interview_prep import generate_single_prep_plan
        from job_finder.models import MatchedJob, ResumeProfile

        with patch("job_finder.pipeline.DEFAULT_LAST_RUN_PATH", self.temp_last_run):
            status, run_res = self._request_json("POST", "/api/run", {"use_samples": True})
        self.assertEqual(status, 200)
        self.assertEqual(run_res["matched_count"], 14)

        # Missing Gemini API key -> HTTP 400 MISSING_GEMINI_KEY
        with patch.dict("os.environ", {}, clear=True):
            st_miss, err_miss = self._request_json("POST", "/api/prep/generate", {"rank": 6})
        self.assertEqual(st_miss, 400)
        self.assertEqual(err_miss.get("code"), "MISSING_GEMINI_KEY")

        # Configure Gemini key and mock LLM response
        st_cfg, cfg_res = self._request_json(
            "POST",
            "/api/gemini/config",
            {"api_key": "AIzaSyFakeKey123456", "model": "gemini-2.5-flash"},
        )
        self.assertEqual(st_cfg, 200)
        self.assertTrue(cfg_res["configured"])

        def fake_gemini_prep(mj: MatchedJob, resume: ResumeProfile, *, settings_path=None):
            return generate_single_prep_plan(mj, resume)

        with patch("job_finder.report_generator.generate_interview_prep_with_gemini", side_effect=fake_gemini_prep):
            status, prep_res = self._request_json("POST", "/api/prep/generate", {"rank": 6})
        self.assertEqual(status, 200)
        self.assertEqual(prep_res["status"], "ok")
        self.assertEqual(prep_res["generator"], "gemini")
        self.assertEqual(prep_res["rank"], 6)
        en_rel = prep_res["prep_en_path"]
        he_rel = prep_res["prep_he_path"]
        self.assertTrue((self.reports_dir / en_rel).exists())
        self.assertTrue((self.reports_dir / he_rel).exists())

        # Serve both newly generated EN & HE prep pages
        st_en, _, raw_en = self._request("GET", f"/{en_rel}")
        self.assertEqual(st_en, 200)
        en_text = raw_en.decode("utf-8")
        self.assertIn('<html lang="en" dir="ltr">', en_text)
        self.assertIn("Jobs data: Goozali", en_text)

        st_he, _, raw_he = self._request("GET", f"/{he_rel}")
        self.assertEqual(st_he, 200)
        he_text = raw_he.decode("utf-8")
        self.assertIn('<html lang="he" dir="rtl">', he_text)
        self.assertIn("Jobs data: Goozali", he_text)

        # report_data.json & index.html are updated with the new prep links
        rd = json.loads((self.reports_dir / "report_data.json").read_text(encoding="utf-8"))
        job6 = next(m for m in rd["matched_jobs"] if m["rank"] == 6)
        self.assertEqual(job6["prep_en_path"], en_rel)
        self.assertEqual(job6["prep_he_path"], he_rel)
        index_html = (self.reports_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn(f'href="{en_rel}"', index_html)
        self.assertIn(f'href="{he_rel}"', index_html)

        # Nonexistent job_id -> 404
        st_404, err_404 = self._request_json("POST", "/api/prep/generate", {"job_id": "does-not-exist"})
        self.assertEqual(st_404, 404)
        self.assertIn("error", err_404)

    def test_gemini_config_and_manual_resume_upload_analyze(self) -> None:
        import base64
        from job_finder.models import ResumeProfile

        with patch.dict("os.environ", {}, clear=True):
            st0, g0 = self._request_json("GET", "/api/gemini/status")
            self.assertEqual(st0, 200)
            self.assertFalse(g0["configured"])

            st_cfg, g1 = self._request_json(
                "POST",
                "/api/gemini/config",
                {"api_key": "AIzaSyUploadKey5555", "model": "gemini-2.5-flash"},
            )
            self.assertEqual(st_cfg, 200)
            self.assertTrue(g1["configured"])
            self.assertEqual(g1["masked_key"], "AIza...5555")

        fake_resume = ResumeProfile(
            source_file="uploaded.txt",
            candidate_name="Alex Tester",
            raw_text="Alex Tester Senior Python Kubernetes Engineer",
            skills=["Python", "Kubernetes", "AWS"],
            titles=["Senior Backend Engineer"],
            seniority="Senior",
        )
        b64 = base64.b64encode(b"Alex Tester - Senior Python Kubernetes AWS Engineer").decode("ascii")
        temp_uploads = Path(self._tmpdir.name) / "uploads"

        with (
            patch("job_finder.web_server.UPLOADS_DIR", temp_uploads),
            patch("job_finder.pipeline.DEFAULT_LAST_RUN_PATH", self.temp_last_run),
            patch("job_finder.web_server.analyze_resume_with_gemini", return_value=(fake_resume, "Strong backend profile.")),
        ):
            st_up, up_res = self._request_json(
                "POST",
                "/api/resume/analyze",
                {"filename": "uploaded.txt", "content_base64": b64, "use_gemini": True},
            )
        self.assertEqual(st_up, 200)
        self.assertEqual(up_res["status"], "ok")
        self.assertEqual(up_res["candidate_name"], "Alex Tester")
        self.assertEqual(up_res["generator"], "gemini")
        self.assertTrue((self.reports_dir / "index.html").exists())
        idx = (self.reports_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn("Alex Tester", idx)
        self.assertIn("filter-seniority", idx)
        self.assertIn("filter-ai-only", idx)
        self.assertIn("resume-upload-input", idx)
        self.assertIn("gemini-browser-login-btn", idx)

    def test_gemini_browser_login_and_logout_endpoints(self) -> None:
        with patch(
            "job_finder.web_server.start_gemini_browser_login",
            return_value={"login_status": "started", "message": "Opening browser..."},
        ) as mock_login:
            st_login, login_res = self._request_json("POST", "/api/gemini/login", {})
        self.assertEqual(st_login, 200)
        self.assertTrue(mock_login.called)
        self.assertEqual(login_res["login_status"], "started")

        with patch(
            "job_finder.web_server.logout_gemini_browser_oauth",
            return_value={"removed": True, "message": "Signed out from Google Browser OAuth."},
        ) as mock_logout:
            st_out, out_res = self._request_json("POST", "/api/gemini/logout", {})
        self.assertEqual(st_out, 200)
        self.assertTrue(mock_logout.called)
        self.assertTrue(out_res["removed"])
        self.assertFalse(out_res["configured"])

    def test_path_traversal_attacks_are_rejected(self) -> None:
        traversal_paths = [
            "/reports/../../AGENTS.md",
            "/reports/%2e%2e/AGENTS.md",
            "/web_assets/%2e%2e/models.py",
            "/web_assets/..%5cmodels.py",
        ]
        for bad_path in traversal_paths:
            status, _, raw = self._request("GET", bad_path)
            self.assertIn(
                status,
                (403, 404),
                f"Expected 403/404 for traversal path {bad_path!r}, got {status}",
            )
            text = raw.decode("utf-8", errors="replace")
            self.assertNotIn("AI Job Finder Agent", text)
            self.assertNotIn("class JobPosting", text)


if __name__ == "__main__":
    unittest.main()
