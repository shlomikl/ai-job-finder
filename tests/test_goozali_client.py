"""Tests for job_finder.goozali_client."""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_finder.goozali_client import (
    GoozaliAPIError,
    GoozaliClient,
    encode_goozali_query,
    load_goozali_jobs_file,
    normalize_goozali_job,
    resolve_goozali_api_key,
    save_goozali_settings,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_GOOZALI_PATH = REPO_ROOT / "samples" / "sample_goozali_jobs.json"


class _FakeHTTPResponse:
    """Minimal context-manager mock for urllib.request.urlopen responses."""

    def __init__(self, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        msg = Message()
        for k, v in (headers or {}).items():
            msg[k] = v
        self.headers = msg

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


def _make_http_error(
    url: str,
    code: int,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> urllib.error.HTTPError:
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    raw = json.dumps(payload).encode("utf-8")
    return urllib.error.HTTPError(url, code, "Error", msg, io.BytesIO(raw))


class TestGoozaliClient(unittest.TestCase):
    """Tests for Goozali Jobs API v1 auth, query encoding, error handling, and normalization."""

    def test_credential_lookup_env_wins_over_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cred_file = Path(tmpdir) / "credentials.json"
            missing_settings = Path(tmpdir) / "missing_settings.json"
            cred_file.write_text(json.dumps({"apiKey": "file-key-123"}), encoding="utf-8")

            with patch.dict(os.environ, {"GOOZALI_API_KEY": "env-key-999", "GOOZALI_API_KEY_FILE": ""}, clear=False):
                key, source = resolve_goozali_api_key(
                    credentials_path=cred_file,
                    settings_path=missing_settings,
                )
                self.assertEqual(key, "env-key-999")
                self.assertEqual(source, "env:GOOZALI_API_KEY")

            with patch.dict(os.environ, {"GOOZALI_API_KEY": "", "GOOZALI_API_KEY_FILE": ""}, clear=False):
                key, source = resolve_goozali_api_key(
                    credentials_path=cred_file,
                    settings_path=missing_settings,
                )
                self.assertEqual(key, "file-key-123")
                self.assertTrue(source.startswith("file:"))

            missing_file = Path(tmpdir) / "does_not_exist.json"
            with patch.dict(os.environ, {"GOOZALI_API_KEY": "", "GOOZALI_API_KEY_FILE": ""}, clear=False):
                key, source = resolve_goozali_api_key(
                    credentials_path=missing_file,
                    settings_path=missing_settings,
                )
                self.assertIsNone(key)
                self.assertEqual(source, "missing")

    def test_credential_lookup_from_settings_and_key_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            plain_key_file = tmp / "goozali api key.txt"
            plain_key_file.write_text("\ufeffgzj_plain_test_key_0001\r\n", encoding="utf-8")

            dotenv_key_file = tmp / "goozali.env"
            dotenv_key_file.write_text("# comment\nGOOZALI_API_KEY=gzj_dotenv_key_0002\n", encoding="utf-8")

            settings_file = tmp / "settings.json"
            save_goozali_settings({"goozali_api_key_file": str(plain_key_file)}, settings_path=settings_file)

            missing_creds = tmp / "no_creds.json"
            with patch.dict(os.environ, {"GOOZALI_API_KEY": "", "GOOZALI_API_KEY_FILE": ""}, clear=False):
                key, source = resolve_goozali_api_key(
                    credentials_path=missing_creds,
                    settings_path=settings_file,
                )
                self.assertEqual(key, "gzj_plain_test_key_0001")
                self.assertEqual(source, f"config_file:{plain_key_file}")

            # GOOZALI_API_KEY_FILE env var overrides config/settings.json
            with patch.dict(
                os.environ,
                {"GOOZALI_API_KEY": "", "GOOZALI_API_KEY_FILE": str(dotenv_key_file)},
                clear=False,
            ):
                key, source = resolve_goozali_api_key(
                    credentials_path=missing_creds,
                    settings_path=settings_file,
                )
                self.assertEqual(key, "gzj_dotenv_key_0002")
                self.assertEqual(source, f"env_file:{dotenv_key_file}")

            # GOOZALI_API_KEY env var overrides all files
            with patch.dict(
                os.environ,
                {"GOOZALI_API_KEY": "gzj_direct_env_0003", "GOOZALI_API_KEY_FILE": str(dotenv_key_file)},
                clear=False,
            ):
                key, source = resolve_goozali_api_key(
                    credentials_path=missing_creds,
                    settings_path=settings_file,
                )
                self.assertEqual(key, "gzj_direct_env_0003")
                self.assertEqual(source, "env:GOOZALI_API_KEY")

            # Explicit api_key_file works when GOOZALI_API_KEY is unset
            with patch.dict(
                os.environ,
                {"GOOZALI_API_KEY": "", "GOOZALI_API_KEY_FILE": str(dotenv_key_file)},
                clear=False,
            ):
                key, source = resolve_goozali_api_key(
                    credentials_path=missing_creds,
                    api_key_file=plain_key_file,
                    settings_path=settings_file,
                )
                self.assertEqual(key, "gzj_plain_test_key_0001")
                self.assertEqual(source, f"key_file:{plain_key_file}")

    def test_bearer_header_and_endpoints(self) -> None:
        client = GoozaliClient(api_key="test-token-abc", base_url="https://goozali.com")
        captured_requests: list[Any] = []

        def fake_urlopen(req: Any, timeout: int = 20) -> _FakeHTTPResponse:
            captured_requests.append(req)
            return _FakeHTTPResponse(
                {"ok": True, "jobs": [], "hasMore": False},
                headers={
                    "X-Goozali-Plan": "plus",
                    "X-Goozali-Calls-Today": "7",
                    "X-Goozali-Daily-Limit": "100",
                },
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            client.get_usage()
            client.get_today_jobs(params={"field": ["Backend", "Data"]}, page=2)
            client.get_all_jobs(params={"mode": ["Remote"]}, page=1)
            client.get_job_detail("gz-1001")

        self.assertEqual(len(captured_requests), 4)
        expected_paths = [
            "/api/v1/usage",
            "/api/v1/jobs/today",
            "/api/v1/jobs",
            "/api/v1/jobs/gz-1001",
        ]
        for req, exp_path in zip(captured_requests, expected_paths):
            self.assertEqual(req.get_header("Authorization"), "Bearer test-token-abc")
            parsed = urllib.parse.urlsplit(req.full_url)
            self.assertEqual(parsed.path, exp_path)

        # Verify response header tracking
        self.assertEqual(client.last_headers.get("X-Goozali-Plan"), "plus")
        self.assertEqual(client.last_headers.get("X-Goozali-Calls-Today"), "7")
        self.assertEqual(client.last_headers.get("X-Goozali-Daily-Limit"), "100")

    def test_multi_value_query_param_encoding_and_role_slugs(self) -> None:
        query = encode_goozali_query(
            {
                "field": ["Backend", "AI / ML"],
                "seniority": ["Senior", "Staff"],
                "location": ["Tel Aviv", "Herzliya"],
                "mode": ["Remote", "Hybrid"],
                "tech": ["Python", "Kubernetes"],
                "roleSlugs": ["backend-engineer", "ai-platform-engineer"],
                "sort": "newest",
            }
        )
        pairs = urllib.parse.parse_qsl(query)
        grouped: dict[str, list[str]] = {}
        for k, v in pairs:
            grouped.setdefault(k, []).append(v)

        self.assertEqual(grouped["field"], ["Backend", "AI / ML"])
        self.assertEqual(grouped["seniority"], ["Senior", "Staff"])
        self.assertEqual(grouped["location"], ["Tel Aviv", "Herzliya"])
        self.assertEqual(grouped["mode"], ["Remote", "Hybrid"])
        self.assertEqual(grouped["tech"], ["Python", "Kubernetes"])
        self.assertEqual(grouped["roleSlugs"], ["backend-engineer,ai-platform-engineer"])
        self.assertEqual(grouped["sort"], ["newest"])

    def test_sort_is_never_sent_alongside_search(self) -> None:
        query = encode_goozali_query(
            {
                "search": "Python Backend",
                "sort": "newest",
                "field": ["Backend"],
            }
        )
        parsed = dict(urllib.parse.parse_qsl(query))
        self.assertEqual(parsed.get("search"), "Python Backend")
        self.assertNotIn("sort", parsed)
        self.assertEqual(parsed.get("field"), "Backend")

    def test_http_402_plus_required_falls_back_to_today(self) -> None:
        client = GoozaliClient(api_key="basic-key", base_url="https://goozali.com")
        called_paths: list[str] = []

        def fake_urlopen(req: Any, timeout: int = 20) -> _FakeHTTPResponse:
            path = urllib.parse.urlsplit(req.full_url).path
            called_paths.append(path)
            if path == "/api/v1/jobs":
                err = _make_http_error(
                    req.full_url,
                    402,
                    {"error": "plus_required", "message": "Upgrade to Plus for full catalog"},
                    headers={"X-Goozali-Plan": "basic"},
                )
                self.addCleanup(err.close)
                raise err
            return _FakeHTTPResponse(
                {
                    "jobs": [
                        {
                            "id": "gz-today-1",
                            "title": "Senior Python Engineer",
                            "company": "Acme IL",
                            "location": "Tel Aviv",
                            "mode": "Hybrid",
                            "postedAt": "2026-12-23T06:00:00Z",
                        }
                    ],
                    "hasMore": False,
                    "asOf": "2026-12-23T09:00:00Z",
                },
                headers={
                    "X-Goozali-Plan": "basic",
                    "X-Goozali-Calls-Today": "2",
                    "X-Goozali-Daily-Limit": "15",
                },
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            jobs, meta = client.fetch_jobs(max_pages=2)

        self.assertEqual(called_paths, ["/api/v1/jobs", "/api/v1/jobs/today"])
        self.assertTrue(meta["fallback_402"])
        self.assertEqual(meta["endpoint"], "/api/v1/jobs/today")
        self.assertEqual(meta["attribution"], "Jobs data: Goozali")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].id, "gz-today-1")
        self.assertEqual(meta["headers"].get("X-Goozali-Plan"), "basic")
        self.assertEqual(meta["headers"].get("X-Goozali-Calls-Today"), "2")
        self.assertEqual(meta["headers"].get("X-Goozali-Daily-Limit"), "15")

    def test_http_429_raises_goozali_api_error_with_retry_after(self) -> None:
        client = GoozaliClient(api_key="rate-key", base_url="https://goozali.com")

        def fake_urlopen(req: Any, timeout: int = 20) -> Any:
            err = _make_http_error(
                req.full_url,
                429,
                {"error": "rate_limited", "message": "Too many requests"},
                headers={"Retry-After": "42"},
            )
            self.addCleanup(err.close)
            raise err

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            with self.assertRaises(GoozaliAPIError) as ctx:
                client.get_today_jobs()

        self.assertEqual(ctx.exception.status_code, 429)
        self.assertEqual(ctx.exception.error_code, "rate_limited")
        self.assertEqual(ctx.exception.retry_after, 42)

    def test_normalize_goozali_job_age_from_posted_at_and_first_seen_at(self) -> None:
        ref_now = datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone.utc)

        job_posted = normalize_goozali_job(
            {
                "id": "gz-1",
                "title": "Senior Backend Engineer",
                "company": "Wiz",
                "mode": "hybrid",
                "techStack": ["python", "k8s", "postgres"],
                "postedAt": "2026-12-20T12:00:00Z",
                "firstSeenAt": "2026-12-22T12:00:00Z",
            },
            now=ref_now,
        )
        self.assertEqual(job_posted.job_age_days, 3)
        self.assertEqual(job_posted.job_age_label, "3 days ago")
        self.assertEqual(job_posted.work_mode, "Hybrid")
        self.assertIn("Python", job_posted.tech_stack)
        self.assertIn("Kubernetes", job_posted.tech_stack)
        self.assertIn("PostgreSQL", job_posted.tech_stack)

        # Fallback to firstSeenAt when postedAt is missing
        job_first_seen = normalize_goozali_job(
            {
                "id": "gz-2",
                "title": "Platform Engineer",
                "company": "Coralogix",
                "firstSeenAt": "2026-12-23T07:00:00Z",
            },
            now=ref_now,
        )
        self.assertEqual(job_first_seen.job_age_days, 0)
        self.assertEqual(job_first_seen.job_age_label, "5 hours ago")

    def test_normalize_goozali_job_company_dict_object(self) -> None:
        job = normalize_goozali_job(
            {
                "id": "gz-obj-1",
                "title": "Senior Backend Engineer",
                "company": {"name": "Gloat", "url": "https://goozali.com/company/gloat"},
            }
        )
        self.assertEqual(job.company, "Gloat")
        self.assertEqual(job.company_url, "https://goozali.com/company/gloat")

    def test_load_sample_goozali_jobs_file(self) -> None:
        jobs = load_goozali_jobs_file(SAMPLE_GOOZALI_PATH)
        self.assertEqual(len(jobs), 9)
        self.assertTrue(all(j.source == "goozali" for j in jobs))
        self.assertTrue(all(j.job_age_days is not None for j in jobs))
        ids = {j.id for j in jobs}
        self.assertIn("gz-1001", ids)
        self.assertIn("gz-1009", ids)


if __name__ == "__main__":
    unittest.main()
