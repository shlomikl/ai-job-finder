"""Offline unit & integration tests for config, multi-LLM client, scheduler, and production server APIs."""

from __future__ import annotations

import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_finder.config import load_app_config, load_dotenv
from job_finder.goozali_client import GoozaliAPIError
from job_finder.llm_client import (
    LLMAPIError,
    _call_claude_json,
    _call_openai_json,
    analyze_resume_with_llm,
    generate_interview_prep_with_llm,
    get_llm_status,
    save_llm_settings,
)
from job_finder.models import JobPosting, MatchedJob, ResumeProfile
from job_finder.scheduler import (
    JobRefreshScheduler,
    _should_fetch_goozali,
    refresh_all_sources,
)
from job_finder.web_server import create_server


class _FakeHTTPResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeHTTPResp":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class TestAppConfig(unittest.TestCase):
    def test_load_dotenv_and_remote_bind_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            env_file = root / ".env"
            env_file.write_text(
                "# comment\n"
                "JOB_FINDER_PORT=9123\n"
                "JOB_FINDER_HOST=0.0.0.0\n"
                "JOB_FINDER_REFRESH_INTERVAL=1800\n"
                "CUSTOM_QUOTED='hello world'\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                loaded = load_dotenv(env_file)
                self.assertEqual(loaded["JOB_FINDER_PORT"], "9123")
                self.assertEqual(loaded["CUSTOM_QUOTED"], "hello world")

                cfg = load_app_config(settings_path=root / "missing.json")
                # Without ALLOW_REMOTE_BIND, 0.0.0.0 is coerced safely to 127.0.0.1
                self.assertEqual(cfg.host, "127.0.0.1")
                self.assertEqual(cfg.port, 9123)
                self.assertEqual(cfg.refresh_interval_seconds, 1800)

                os.environ["JOB_FINDER_ALLOW_REMOTE_BIND"] = "1"
                cfg_remote = load_app_config(settings_path=root / "missing.json")
                self.assertEqual(cfg_remote.host, "0.0.0.0")
                self.assertTrue(cfg_remote.allow_remote_bind)


class TestMultiLLMClient(unittest.TestCase):
    def test_save_and_status_across_claude_openai_and_custom(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            with (
                patch.dict(os.environ, {}, clear=True),
                patch("job_finder.gemini_client._probe_agy_login_status", return_value=(False, "")),
            ):
                save_llm_settings(
                    provider="claude",
                    api_key="sk-ant-api03-secret123456",
                    model="claude-sonnet-4-20250514",
                    settings_path=sp,
                )
                st = get_llm_status(sp)
                self.assertEqual(st["active_provider"], "claude")
                self.assertTrue(st["configured"])
                self.assertEqual(st["model"], "claude-sonnet-4-20250514")
                self.assertNotIn("secret123456", st["masked_key"])

                save_llm_settings(
                    provider="openai",
                    api_key="sk-proj-openaikey9999",
                    model="gpt-4o",
                    settings_path=sp,
                )
                st2 = get_llm_status(sp)
                self.assertEqual(st2["active_provider"], "openai")
                self.assertTrue(st2["configured"])
                self.assertEqual(st2["model"], "gpt-4o")
                # Claude config remains preserved
                self.assertTrue(st2["providers"]["claude"]["configured"])

                save_llm_settings(
                    provider="openai_compatible",
                    base_url="http://127.0.0.1:11434/v1",
                    model="llama3.1",
                    settings_path=sp,
                )
                st3 = get_llm_status(sp)
                self.assertEqual(st3["active_provider"], "openai_compatible")
                self.assertTrue(st3["configured"])
                self.assertEqual(st3["base_url"], "http://127.0.0.1:11434/v1")

    def test_claude_messages_api_and_openai_chat_completions_mocked(self) -> None:
        captured_reqs: list[Any] = []

        def fake_claude_urlopen(req: Any, timeout: int = 90, context: Any = None) -> _FakeHTTPResp:
            captured_reqs.append(req)
            return _FakeHTTPResp({"content": [{"type": "text", "text": '```json\n{"ok": true, "provider": "claude"}\n```'}]})

        with patch("urllib.request.urlopen", side_effect=fake_claude_urlopen):
            res = _call_claude_json("Return JSON", api_key="sk-ant-test", system_instruction="Be strict")
        self.assertEqual(res, {"ok": True, "provider": "claude"})
        self.assertEqual(captured_reqs[0].get_header("X-api-key"), "sk-ant-test")
        self.assertTrue(captured_reqs[0].full_url.endswith("/v1/messages"))

        captured_oai: list[Any] = []

        def fake_openai_urlopen(req: Any, timeout: int = 90, context: Any = None) -> _FakeHTTPResp:
            captured_oai.append(req)
            return _FakeHTTPResp({"choices": [{"message": {"content": '{"ok": true, "provider": "openai"}'}}]})

        with patch("urllib.request.urlopen", side_effect=fake_openai_urlopen):
            res2 = _call_openai_json("Return JSON", api_key="sk-oai-test", model="gpt-4o-mini")
        self.assertEqual(res2, {"ok": True, "provider": "openai"})
        self.assertEqual(captured_oai[0].get_header("Authorization"), "Bearer sk-oai-test")
        self.assertTrue(captured_oai[0].full_url.endswith("/chat/completions"))

        # o3-mini omits temperature
        with patch("urllib.request.urlopen", side_effect=fake_openai_urlopen):
            _call_openai_json("Return JSON", api_key="sk-oai-test", model="o3-mini")
        o3_body = json.loads(captured_oai[1].data.decode("utf-8"))
        self.assertNotIn("temperature", o3_body)

    def test_analyze_resume_and_prep_via_claude_and_missing_key_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaises(LLMAPIError) as ctx:
                    analyze_resume_with_llm("Python engineer", provider="claude", settings_path=sp)
                self.assertEqual(ctx.exception.code, "MISSING_LLM_KEY")

            save_llm_settings(provider="claude", api_key="sk-ant-test-key", settings_path=sp)
            fake_resume_json = {
                "candidate_name": "Dana Cohen",
                "seniority": "Senior",
                "years_experience": 8,
                "titles": ["Engineering Manager"],
                "skills": ["Python", "Kubernetes", "AWS"],
                "domains": ["Backend"],
                "locations": ["Tel Aviv"],
                "work_modes": ["Hybrid"],
                "has_metrics": True,
                "has_summary": True,
                "has_links": True,
                "summary": "Strong backend leader.",
            }
            with patch("job_finder.llm_client._call_claude_json", return_value=fake_resume_json):
                profile, summary = analyze_resume_with_llm("Dana Cohen Senior Python Engineer", settings_path=sp)
            self.assertEqual(profile.candidate_name, "Dana Cohen")
            self.assertIn("Kubernetes", profile.skills)
            self.assertEqual(summary, "Strong backend leader.")

            mj = MatchedJob(
                rank=1,
                job=JobPosting(id="j1", title="EM", company="Wiz", tech_stack=["Python"], source="goozali"),
                match_score=88,
            )
            fake_prep = {
                "en": {"executive_summary": "EN sum", "match_pitch": "EN pitch", "strengths": ["S1"], "gap_plan": [], "technical_questions": [{"topic": "Sys", "question": "Q?", "focus": "F"}], "behavioral_questions": [], "questions_for_interviewer": ["Ask?"], "readiness_checklist": []},
                "he": {"executive_summary": "סיכום", "match_pitch": "פיץ׳", "strengths": ["חוזק"], "gap_plan": [], "technical_questions": [{"topic": "מערכת", "question": "שאלה?", "focus": "דגש"}], "behavioral_questions": [], "questions_for_interviewer": ["שאלה למראיין?"], "readiness_checklist": []},
            }
            with patch("job_finder.llm_client._call_claude_json", return_value=fake_prep):
                plan = generate_interview_prep_with_llm(mj, profile, settings_path=sp)
            self.assertEqual(plan.en.executive_summary, "EN sum")
            self.assertEqual(plan.he.executive_summary, "סיכום")


class TestScheduler(unittest.TestCase):
    def test_goozali_quota_guard_and_cooldown(self) -> None:
        now = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)
        # Initial fetch allowed
        ok, reason, pages = _should_fetch_goozali({}, now=now, force_goozali=False, min_interval_minutes=0)
        self.assertTrue(ok)
        self.assertEqual(reason, "initial_fetch")
        self.assertEqual(pages, 2)

        # Basic plan cooldown (30m ago < 120m)
        basic_recent = {
            "goozali_plan": "basic",
            "goozali_calls_today": 4,
            "goozali_daily_limit": 20,
            "goozali_last_fetched_at": (now - timedelta(minutes=30)).isoformat(),
        }
        ok, reason, _ = _should_fetch_goozali(basic_recent, now=now, force_goozali=False, min_interval_minutes=0)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("cooldown_"))

        # Basic plan quota guard (remaining <= 2)
        basic_low = {
            "goozali_plan": "basic",
            "goozali_calls_today": 18,
            "goozali_daily_limit": 20,
            "goozali_last_fetched_at": (now - timedelta(hours=3)).isoformat(),
        }
        ok, reason, _ = _should_fetch_goozali(basic_low, now=now, force_goozali=False, min_interval_minutes=0)
        self.assertFalse(ok)
        self.assertEqual(reason, "daily_quota_guard")

        # Plus plan allows hourly fetch
        plus_due = {
            "goozali_plan": "plus",
            "goozali_calls_today": 50,
            "goozali_daily_limit": 500,
            "goozali_last_fetched_at": (now - timedelta(minutes=65)).isoformat(),
        }
        ok, reason, pages = _should_fetch_goozali(plus_due, now=now, force_goozali=False, min_interval_minutes=0)
        self.assertTrue(ok)
        self.assertEqual(reason, "due")
        self.assertEqual(pages, 2)

    def test_refresh_all_sources_handles_429_and_rebuilds_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            d_dir = root / "data"
            r_dir = root / "reports"
            d_dir.mkdir(parents=True)
            r_dir.mkdir(parents=True)
            resume_file = root / "resume.md"
            resume_file.write_text("# Dana Cohen\nSenior Python Engineer\nTel Aviv\nPython, SQL, Docker\n", encoding="utf-8")

            # Seed cached Goozali + LinkedIn jobs
            gz_path = d_dir / "goozali_jobs.json"
            gz_path.write_text(
                json.dumps({"attribution": "Jobs data: Goozali", "jobs": [{"id": "g1", "title": "Senior Python Engineer", "company": "Wiz", "location": "Tel Aviv", "mode": "Hybrid", "techStack": ["Python"]}]}),
                encoding="utf-8",
            )
            li_path = d_dir / "linkedin_jobs.json"
            li_path.write_text(
                json.dumps({"jobs": [{"id": "l1", "title": "Engineering Manager", "company": "Bluevine", "location": "Tel Aviv", "work_mode": "Hybrid", "description": "Python team"}]}),
                encoding="utf-8",
            )

            with (
                patch("job_finder.scheduler.discover_latest_resume", return_value=resume_file),
                patch("job_finder.scheduler.resolve_goozali_api_key", return_value=("fake_key", "env")),
                patch("job_finder.scheduler.GoozaliClient.fetch_jobs", side_effect=GoozaliAPIError(429, "rate_limited", "Quota")),
                patch("job_finder.scheduler._find_enriched_csv", return_value=None),
                patch("job_finder.pipeline.DEFAULT_LAST_RUN_PATH", d_dir / "last_run.json"),
            ):
                summary = refresh_all_sources(
                    reports_dir=r_dir,
                    data_dir=d_dir,
                    preferences_path=root / "prefs.json",
                    settings_path=root / "settings.json",
                    state_path=d_dir / "refresh_state.json",
                )

            self.assertEqual(summary["status"], "partial")
            self.assertEqual(summary["sources"]["goozali"]["status"], "error")
            self.assertEqual(summary["sources"]["linkedin"]["count"], 1)
            self.assertTrue(summary["pipeline"]["rebuilt"])
            self.assertEqual(summary["pipeline"]["unique_total"], 2)
            self.assertTrue((r_dir / "index.html").exists())
            idx = (r_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("job-sync-bar", idx)
            self.assertIn("llm-provider-select", idx)
            self.assertIn("Jobs data: Goozali", idx)

    def test_scheduler_start_stop_and_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            sched = JobRefreshScheduler(
                interval_seconds=3600,
                reports_dir=root / "reports",
                data_dir=root / "data",
            )
            sched.start()
            time.sleep(0.05)
            st = sched.get_status()
            self.assertTrue(st["enabled"])
            self.assertEqual(st["interval_seconds"], 3600)
            self.assertIsNotNone(st["next_run_at"])
            sched.stop(timeout=2.0)


class TestProductionWebEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.reports_dir = root / "reports"
        self.reports_dir.mkdir(parents=True)
        self.data_dir = root / "data"
        self.data_dir.mkdir(parents=True)
        self.settings_path = root / "config" / "settings.json"
        self.prefs_path = root / "config" / "preferences.json"

        p = patch("job_finder.gemini_client._probe_agy_login_status", return_value=(False, ""))
        p.start()
        self.addCleanup(p.stop)

        self.server = create_server(
            port=0,
            reports_dir=self.reports_dir,
            data_dir=self.data_dir,
            preferences_path=self.prefs_path,
            settings_path=self.settings_path,
            enable_scheduler=False,
        )
        self.host, self.port = self.server.server_address
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self._stop)

    def _stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _json_req(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        try:
            raw = json.dumps(body).encode("utf-8") if body is not None else None
            headers = {"Content-Type": "application/json"} if raw is not None else {}
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    def test_health_refresh_and_llm_endpoints(self) -> None:
        st_h, h = self._json_req("GET", "/api/health")
        self.assertEqual(st_h, 200)
        self.assertEqual(h["status"], "ok")
        self.assertIn("uptime_seconds", h)

        st_rs, rs = self._json_req("GET", "/api/refresh/status")
        self.assertEqual(st_rs, 200)
        self.assertEqual(rs["attribution"], "Jobs data: Goozali")

        with patch("job_finder.scheduler.refresh_all_sources", return_value={"status": "ok"}):
            st_r, r = self._json_req("POST", "/api/refresh", {"include_careers": False})
            self.assertIn(st_r, (200, 202))
            self.assertIn(r["status"], ("started", "already_running"))
            time.sleep(0.05)

        st_l, l_init = self._json_req("GET", "/api/llm/status")
        self.assertEqual(st_l, 200)
        self.assertIn("claude", l_init["providers"])
        self.assertIn("openai", l_init["providers"])
        self.assertIn("openai_compatible", l_init["providers"])

        st_lc, lc = self._json_req(
            "POST",
            "/api/llm/config",
            {"provider": "claude", "api_key": "sk-ant-test-9999", "model": "claude-sonnet-4-20250514"},
        )
        self.assertEqual(st_lc, 200)
        self.assertEqual(lc["active_provider"], "claude")
        self.assertTrue(lc["configured"])


if __name__ == "__main__":
    unittest.main()
