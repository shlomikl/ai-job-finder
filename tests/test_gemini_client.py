"""Offline unit tests for job_finder.gemini_client (Antigravity CLI Browser OAuth + optional API key)."""

from __future__ import annotations

import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_finder.gemini_client import (
    GeminiAPIError,
    _call_agy_cli_json,
    _invalidate_oauth_status_cache,
    _resolve_agy_model,
    _resolve_rest_api_model,
    analyze_resume_with_gemini,
    ensure_gemini_cli_oauth_settings,
    generate_interview_prep_with_gemini,
    get_browser_oauth_info,
    get_gemini_status,
    resolve_gemini_api_key,
    save_gemini_settings,
)
from job_finder.models import JobPosting, MatchedJob, ResumeProfile


def _make_fake_jwt(email: str) -> str:
    hdr = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
    body = base64.urlsafe_b64encode(json.dumps({"email": email}).encode("utf-8")).rstrip(b"=").decode("ascii")
    return f"{hdr}.{body}.sig"


class TestGeminiClient(unittest.TestCase):
    """Tests for Antigravity Browser OAuth, API key fallback, resume analysis, and bilingual interview prep."""

    def setUp(self) -> None:
        _invalidate_oauth_status_cache()

    def test_model_mapping_helpers(self) -> None:
        self.assertEqual(_resolve_agy_model("gemini-2.5-flash"), "gemini-4-hydrogen-medium")
        self.assertEqual(_resolve_agy_model("gemini-2.5-pro"), "gemini-4-carbon-medium")
        self.assertEqual(_resolve_agy_model("gemini-4-neon-medium"), "gemini-4-neon-medium")
        self.assertEqual(_resolve_rest_api_model("gemini-4-hydrogen-medium"), "gemini-2.5-flash")
        self.assertEqual(_resolve_rest_api_model("gemini-2.5-pro"), "gemini-2.5-pro")

    def test_settings_save_resolve_and_masked_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            sp.write_text(json.dumps({"goozali_api_key_file": "gz.txt"}), encoding="utf-8")

            with (
                patch.dict("os.environ", {}, clear=True),
                patch("job_finder.gemini_client._probe_agy_login_status", return_value=(False, "")),
            ):
                key, src = resolve_gemini_api_key(sp)
                self.assertIsNone(key)
                self.assertEqual(src, "missing")
                st = get_gemini_status(sp)
                self.assertFalse(st["configured"])
                self.assertEqual(st["auth_mode"], "none")

                save_gemini_settings(api_key="AIzaSyFakeSecretKey9876", model="gemini-2.5-pro", settings_path=sp)
                saved = json.loads(sp.read_text(encoding="utf-8"))
                self.assertEqual(saved["goozali_api_key_file"], "gz.txt")
                self.assertEqual(saved["gemini_auth_mode"], "api_key")

                key2, src2 = resolve_gemini_api_key(sp)
                self.assertEqual(key2, "AIzaSyFakeSecretKey9876")
                self.assertEqual(src2, "settings:gemini_api_key")

                st2 = get_gemini_status(sp)
                self.assertTrue(st2["configured"])
                self.assertEqual(st2["auth_mode"], "api_key")
                self.assertEqual(st2["model"], "gemini-2.5-pro")
                self.assertEqual(st2["masked_key"], "AIza...9876")
                self.assertNotIn("FakeSecretKey", json.dumps(st2))

    def test_browser_oauth_info_and_status_agy_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            save_gemini_settings(model="gemini-2.5-flash", settings_path=sp)
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("job_finder.gemini_client.find_agy_cli", return_value="C:\\fake\\agy.exe"),
                patch(
                    "job_finder.gemini_client._probe_agy_login_status",
                    return_value=(True, "candidate@example.com"),
                ),
            ):
                st = get_gemini_status(sp)
                self.assertTrue(st["configured"])
                self.assertEqual(st["auth_mode"], "browser_oauth")
                self.assertEqual(st["source"], "agy_cli:browser_oauth")
                self.assertEqual(st["model"], "gemini-4-hydrogen-medium")
                self.assertTrue(st["cli_installed"])
                self.assertTrue(st["oauth_logged_in"])
                self.assertEqual(st["oauth_email"], "candidate@example.com")

    def test_browser_oauth_info_file_never_leaks_tokens(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            creds = Path(tmpdir) / "oauth_creds.json"
            creds.write_text(
                json.dumps(
                    {
                        "access_token": "super-secret-access",
                        "refresh_token": "super-secret-refresh",
                        "id_token": _make_fake_jwt("candidate@example.com"),
                    }
                ),
                encoding="utf-8",
            )
            info = get_browser_oauth_info(creds)
            self.assertTrue(info["logged_in"])
            self.assertEqual(info["email"], "candidate@example.com")
            self.assertNotIn("super-secret", json.dumps(info))

    def test_ensure_gemini_cli_oauth_settings_preserves_existing_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cli_settings = Path(tmpdir) / "settings.json"
            cli_settings.write_text(
                json.dumps({"theme": "Default", "security": {"folderTrust": {"enabled": True}}}),
                encoding="utf-8",
            )
            ensure_gemini_cli_oauth_settings(cli_settings)
            updated = json.loads(cli_settings.read_text(encoding="utf-8"))
            self.assertEqual(updated["theme"], "Default")
            self.assertTrue(updated["security"]["folderTrust"]["enabled"])
            self.assertEqual(updated["security"]["auth"]["selectedType"], "oauth-personal")

    def test_call_agy_cli_json_uses_isolated_cwd_and_flags(self) -> None:
        fake_stdout = json.dumps(
            {
                "conversation_id": "abc",
                "status": "SUCCESS",
                "response": json.dumps({"candidate_name": "Dana Cohen", "skills": ["Python"]}),
            }
        ).encode("utf-8")
        completed = subprocess.CompletedProcess(args=[], returncode=0, stdout=fake_stdout, stderr=b"")

        with (
            patch("job_finder.gemini_client.find_agy_cli", return_value="C:\\fake\\agy.exe"),
            patch("job_finder.gemini_client.subprocess.run", return_value=completed) as mock_run,
        ):
            parsed = _call_agy_cli_json(
                "RESUME PAYLOAD",
                model="gemini-2.5-flash",
                system_instruction="SYSTEM RULE",
            )

        self.assertEqual(parsed["candidate_name"], "Dana Cohen")
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[0], "C:\\fake\\agy.exe")
        self.assertIn("--output-format", cmd)
        self.assertIn("json", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertIn("--model", cmd)
        self.assertIn("gemini-4-hydrogen-medium", cmd)
        self.assertIn("--print", cmd)
        self.assertIn("SYSTEM RULE", cmd[-1])
        self.assertIn("RESUME PAYLOAD", cmd[-1])
        self.assertTrue(str(mock_run.call_args.kwargs["cwd"]).endswith("ai-job-finder-agy-cwd"))

    def test_missing_auth_raises_structured_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("job_finder.gemini_client._probe_agy_login_status", return_value=(False, "")),
            ):
                with self.assertRaises(GeminiAPIError) as ctx1:
                    analyze_resume_with_gemini("Python Engineer", settings_path=sp)
                self.assertEqual(ctx1.exception.code, "MISSING_GEMINI_KEY")

                job = JobPosting(id="j1", title="Senior SWE", company="Acme")
                mj = MatchedJob(rank=1, job=job, match_score=80)
                with self.assertRaises(GeminiAPIError) as ctx2:
                    generate_interview_prep_with_gemini(mj, ResumeProfile(source_file="r.md"), settings_path=sp)
                self.assertEqual(ctx2.exception.code, "MISSING_GEMINI_KEY")

    def test_analyze_resume_with_gemini_browser_oauth_merges_profile(self) -> None:
        fake_ai = {
            "candidate_name": "Dana Cohen",
            "seniority": "Manager",
            "years_experience": 10,
            "titles": ["Software Engineering Manager", "Backend Tech Lead"],
            "skills": ["Python", "Kubernetes", "GenAI", "Distributed Systems"],
            "domains": ["Software Engineering", "AI / ML"],
            "locations": ["Tel Aviv"],
            "work_modes": ["Hybrid"],
            "summary": "Strong engineering leader with 10 years scaling distributed backend and AI teams.",
            "has_metrics": True,
            "has_summary": True,
            "has_links": True,
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            with (
                patch.dict("os.environ", {}, clear=True),
                patch("job_finder.gemini_client.find_agy_cli", return_value="C:\\fake\\agy.exe"),
                patch("job_finder.gemini_client._probe_agy_login_status", return_value=(True, "dana@example.com")),
                patch("job_finder.gemini_client._call_agy_cli_json", return_value=fake_ai) as mock_cli,
            ):
                profile, summary = analyze_resume_with_gemini(
                    "Dana Cohen - Engineering Manager\n10 years experience with Python and PostgreSQL.",
                    source_file="dana.pdf",
                    settings_path=sp,
                )
        self.assertTrue(mock_cli.called)
        self.assertEqual(profile.candidate_name, "Dana Cohen")
        self.assertEqual(profile.seniority, "Manager")
        self.assertEqual(profile.years_experience, 10)
        self.assertIn("Python", profile.skills)
        self.assertIn("PostgreSQL", profile.skills)
        self.assertIn("Distributed Systems", profile.skills)
        self.assertIn("10 years", summary)

    def test_generate_interview_prep_with_gemini_bilingual(self) -> None:
        fake_prep = {
            "en": {
                "executive_summary": "Tailored summary for Acme Backend Lead.",
                "match_pitch": "I am a backend leader with deep Python and Kafka expertise.",
                "strengths": ["Python scale", "Kafka pipelines", "K8s", "Mentoring"],
                "gap_plan": [{"skill": "Rust", "reason": "Nice to have", "prep_action": "Review ownership basics"}],
                "technical_questions": [{"topic": "Kafka", "question": "Design an idempotent consumer", "focus": "Ordering & DLQ"}],
                "behavioral_questions": [{"question": "Tell me about an outage", "star_tip": "Use STAR metrics"}],
                "questions_for_interviewer": ["What are the 90-day priorities?"],
                "readiness_checklist": [{"id": "c1", "day": "Day 1", "category": "Research", "task": "Read Acme blog"}],
            },
            "he": {
                "executive_summary": "סיכום מותאם לתפקיד מוביל בקאנד ב-Acme.",
                "match_pitch": "אני מוביל פיתוח עם ניסיון עמוק ב-Python וב-Kafka.",
                "strengths": ["סקייל ב-Python", "צינורות Kafka", "Kubernetes", "מנטורינג"],
                "gap_plan": [{"skill": "Rust", "reason": "יתרון", "prep_action": "לחזור על עקרונות ownership"}],
                "technical_questions": [{"topic": "Kafka", "question": "תכנן consumer אידמפוטנטי", "focus": "סדר ו-DLQ"}],
                "behavioral_questions": [{"question": "ספר על תקלת פרודקשן", "star_tip": "הדגש מדדים"}],
                "questions_for_interviewer": ["מהם היעדים ל-90 הימים הראשונים?"],
                "readiness_checklist": [{"id": "h1", "day": "יום 1", "category": "מחקר", "task": "לקרוא את הבלוג של Acme"}],
            },
        }
        job = JobPosting(id="cp_1", title="Backend Lead", company="Acme", tech_stack=["Python", "Kafka"])
        mj = MatchedJob(rank=6, job=job, match_score=82, matched_skills=["Python", "Kafka"], missing_skills=["Rust"])
        resume = ResumeProfile(source_file="dana.pdf", candidate_name="Dana Cohen", skills=["Python", "Kafka"])
        with tempfile.TemporaryDirectory() as tmpdir:
            sp = Path(tmpdir) / "settings.json"
            save_gemini_settings(api_key="AIzaSyTest123456", settings_path=sp)
            with (
                patch("job_finder.gemini_client._probe_agy_login_status", return_value=(False, "")),
                patch("job_finder.gemini_client._call_gemini_json", return_value=fake_prep),
            ):
                plan = generate_interview_prep_with_gemini(mj, resume, settings_path=sp)
        self.assertEqual(plan.rank, 6)
        self.assertIn("Acme", plan.en.executive_summary)
        self.assertIn("מוביל", plan.he.executive_summary)
        self.assertTrue(plan.en_filename.endswith("-en.html"))
        self.assertTrue(plan.he_filename.endswith("-he.html"))
        self.assertEqual(mj.prep_en_path, plan.en_filename)
        self.assertEqual(mj.prep_he_path, plan.he_filename)


if __name__ == "__main__":
    unittest.main()
