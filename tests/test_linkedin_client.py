"""Tests for job_finder.linkedin_client."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_finder.linkedin_client import (
    build_linkedin_search_urls,
    fetch_oauth_profile,
    import_linkedin_export,
    import_linkedin_jobs,
    parse_applicants,
    parse_relative_age,
)
from job_finder.models import ResumeProfile, SearchPreferences

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_LINKEDIN_PATH = REPO_ROOT / "samples" / "sample_linkedin_jobs.json"


class _FakeOAuthResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeOAuthResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class TestLinkedInClient(unittest.TestCase):
    """Tests for LinkedIn OAuth, Official Data Export ZIP import, job parsing, and URL builder."""

    def test_fetch_oauth_profile_calls_v2_userinfo(self) -> None:
        captured: list[Any] = []

        def fake_urlopen(req: Any, timeout: int = 15) -> _FakeOAuthResponse:
            captured.append(req)
            return _FakeOAuthResponse(
                {
                    "sub": "li-user-42",
                    "name": "Noam Ben-David",
                    "email": "noam@example.com",
                }
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            info = fetch_oauth_profile(token="oauth-secret-xyz")

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].full_url, "https://api.linkedin.com/v2/userinfo")
        self.assertEqual(captured[0].get_header("Authorization"), "Bearer oauth-secret-xyz")
        self.assertEqual(info["name"], "Noam Ben-David")

    def test_fetch_oauth_profile_raises_without_token(self) -> None:
        with patch.dict(os.environ, {"LINKEDIN_ACCESS_TOKEN": ""}, clear=False):
            with self.assertRaises(RuntimeError):
                fetch_oauth_profile()

    def test_import_linkedin_export_zip_with_hebrew_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            zip_path = root / "LinkedInExport.zip"
            out_path = root / "linkedin_profile.json"

            profile_csv = (
                "First Name,Last Name,Headline,Summary,Geo Location\n"
                "נועם,בן-דוד,Senior Backend & AI Engineer,\"מוביל מערכות מבוזרות ו-AI\",\"Tel Aviv, Israel\"\n"
            )
            skills_csv = "Name\npython\nk8s\npostgres\nLLMs\n"
            positions_csv = (
                "Company Name,Title,Description,Location,Started On,Finished On\n"
                "SentinelFlow,Senior Backend Engineer,Built Kafka & FastAPI pipelines,Tel Aviv,Jan 2023,\n"
                "Kestrel Analytics,Backend Engineer,Airflow & PostgreSQL ETL,Tel Aviv,Jan 2020,Dec 2022\n"
            )

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("Profile.csv", profile_csv.encode("utf-8"))
                zf.writestr("Skills.csv", skills_csv.encode("utf-8"))
                zf.writestr("Positions.csv", positions_csv.encode("utf-8"))

            profile = import_linkedin_export(zip_path, output_path=out_path)
            self.assertEqual(profile["name"], "נועם בן-דוד")
            self.assertEqual(profile["headline"], "Senior Backend & AI Engineer")
            self.assertIn("מוביל מערכות מבוזרות", profile["summary"])
            self.assertEqual(profile["skills"], ["Python", "Kubernetes", "PostgreSQL", "LLMs"])
            self.assertEqual(
                profile["titles"],
                ["Senior Backend Engineer", "Backend Engineer"],
            )
            self.assertTrue(out_path.exists())
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["name"], "נועם בן-דוד")

    def test_import_linkedin_jobs_and_parse_applicants(self) -> None:
        cases = [
            ("Over 200 applicants", (200, "Over 200 applicants")),
            ("47 applicants", (47, "47 applicants")),
            ("Be among the first 25 applicants", (25, "Be among the first 25 applicants")),
            ("1 applicant", (1, "1 applicant")),
            (123, (123, "123 applicants")),
            (None, (None, None)),
        ]
        for raw, expected in cases:
            self.assertEqual(parse_applicants(raw), expected, f"Failed for {raw!r}")

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "linkedin_jobs.json"
            ref_now = datetime(2026, 12, 23, 9, 30, 0, tzinfo=timezone.utc)
            jobs = import_linkedin_jobs(SAMPLE_LINKEDIN_PATH, output_path=out_path, now=ref_now)
            self.assertEqual(len(jobs), 9)
            self.assertTrue(out_path.exists())
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["count"], 9)
            self.assertEqual(len(saved["jobs"]), 9)
            # Check a couple of normalized applicant counts
            by_company = {j.company: j for j in jobs}
            self.assertEqual(by_company["Snyk"].applicants_count, 200)
            self.assertEqual(by_company["Tabnine"].applicants_count, 25)
            self.assertEqual(by_company["Gong"].applicants_count, 47)

    def test_parse_relative_age_all_variants(self) -> None:
        ref_now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)

        days, label, iso = parse_relative_age("Just now", now=ref_now)
        self.assertEqual(days, 0)
        self.assertEqual(label, "Just now")
        self.assertIsNotNone(iso)

        days, label, iso = parse_relative_age("Today", now=ref_now)
        self.assertEqual(days, 0)
        self.assertEqual(label, "Today")
        self.assertIsNotNone(iso)

        days, label, _ = parse_relative_age("5 hours ago", now=ref_now)
        self.assertEqual(days, 0)
        self.assertEqual(label, "5 hours ago")

        days, label, _ = parse_relative_age("Reposted 4 days ago", now=ref_now)
        self.assertEqual(days, 4)
        self.assertEqual(label, "4 days ago")

        days, label, _ = parse_relative_age("2 days ago", now=ref_now)
        self.assertEqual(days, 2)
        self.assertEqual(label, "2 days ago")

        days, label, _ = parse_relative_age("3 weeks ago", now=ref_now)
        self.assertEqual(days, 21)
        self.assertEqual(label, "3 weeks ago")

        days, label, _ = parse_relative_age("1 month ago", now=ref_now)
        self.assertEqual(days, 30)
        self.assertEqual(label, "1 month ago")

        days, label, iso = parse_relative_age("2026-12-21T12:00:00Z", now=ref_now)
        self.assertEqual(days, 2)
        self.assertEqual(label, "2 days ago")
        self.assertEqual(iso, "2026-12-21T12:00:00+00:00")

    def test_build_linkedin_search_urls(self) -> None:
        resume = ResumeProfile(
            source_file="resume.md",
            titles=["Senior Backend Engineer", "AI Platform Engineer"],
            locations=["Tel Aviv"],
        )
        prefs = SearchPreferences(
            target_roles=["Staff Backend Engineer"],
            locations=["Tel Aviv, Israel"],
            max_job_age_days=7,
        )

        urls = build_linkedin_search_urls(resume, prefs)
        self.assertEqual(len(urls), 1)
        url = urls[0]["url"]
        self.assertTrue(url.startswith("https://www.linkedin.com/jobs/search/?"))
        parsed = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(parsed.query))
        self.assertEqual(q["keywords"], "Staff Backend Engineer")
        self.assertEqual(q["location"], "Tel Aviv, Israel")
        self.assertEqual(q["sortBy"], "DD")
        self.assertEqual(q["f_TPR"], f"r{7 * 86400}")

        # Resume-only fallback uses resume titles
        resume_only_urls = build_linkedin_search_urls(resume, SearchPreferences())
        self.assertEqual(len(resume_only_urls), 2)
        for item in resume_only_urls:
            self.assertTrue(item["url"].startswith("https://www.linkedin.com/jobs/search/?"))


if __name__ == "__main__":
    unittest.main()
