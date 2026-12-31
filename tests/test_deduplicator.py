"""Tests for job_finder.deduplicator."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from pathlib import Path

from job_finder.deduplicator import (
    canonicalize_url,
    deduplicate_jobs,
    normalize_company,
    normalize_title,
)
from job_finder.goozali_client import load_goozali_jobs_file
from job_finder.linkedin_client import load_linkedin_jobs_file
from job_finder.models import JobPosting

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_GOOZALI_PATH = REPO_ROOT / "samples" / "sample_goozali_jobs.json"
SAMPLE_LINKEDIN_PATH = REPO_ROOT / "samples" / "sample_linkedin_jobs.json"


class TestDeduplicator(unittest.TestCase):
    """Tests for cross-platform job deduplication and metadata merging."""

    def test_canonical_apply_url_strips_utm_and_trk_params(self) -> None:
        url1 = "https://boards.greenhouse.io/wiz/jobs/4829101"
        url2 = "https://www.boards.greenhouse.io/wiz/jobs/4829101/?utm_source=linkedin&utm_medium=social&trk=public_jobs_apply"
        self.assertEqual(canonicalize_url(url1), canonicalize_url(url2))
        self.assertEqual(canonicalize_url(url1), "boards.greenhouse.io/wiz/jobs/4829101")

        # Internal viewer URLs must not collide cross-platform
        self.assertEqual(canonicalize_url("https://www.linkedin.com/jobs/view/3984100001"), "")
        self.assertEqual(canonicalize_url("https://goozali.com/jobs/gz-1001"), "")

        gz = JobPosting(
            id="gz-1",
            title="Cloud Platform Engineer",
            company="Wiz",
            apply_url=url1,
            source="goozali",
        )
        li = JobPosting(
            id="li-1",
            title="Different Title Variant",
            company="Wiz Security",
            apply_url=url2,
            applicants_count=34,
            applicants_text="34 applicants",
            source="linkedin",
        )
        unique, stats = deduplicate_jobs([gz, li])
        self.assertEqual(len(unique), 1)
        self.assertEqual(stats.duplicates_removed, 1)
        self.assertEqual(stats.matched_both, 1)
        self.assertEqual(unique[0].source, "both")

    def test_exact_normalized_company_and_title_match(self) -> None:
        self.assertEqual(normalize_company("Gong Labs Inc."), normalize_company("Gong"))
        self.assertEqual(normalize_company("Wiz Technologies Ltd"), normalize_company("Wiz"))
        self.assertEqual(
            normalize_title("Sr. Backend Engineer (Hybrid)"),
            normalize_title("Senior Backend Engineer (Tel Aviv)"),
        )

        gz = JobPosting(
            id="gz-2",
            title="Senior Data Platform Engineer",
            company="Gong Labs Inc.",
            source="goozali",
        )
        li = JobPosting(
            id="li-2",
            title="Sr. Data Platform Engineer (Hybrid)",
            company="Gong Ltd",
            source="linkedin",
        )
        unique, stats = deduplicate_jobs([gz, li])
        self.assertEqual(len(unique), 1)
        self.assertEqual(stats.duplicates_removed, 1)
        self.assertEqual(unique[0].source, "both")

    def test_fuzzy_title_match_on_same_company(self) -> None:
        gz = JobPosting(
            id="gz-3",
            title="Senior AI Platform Engineer",
            company="AI21 Labs Ltd",
            source="goozali",
        )
        li = JobPosting(
            id="li-3",
            title="Senior AI Platform & LLM Engineer",
            company="AI21",
            source="linkedin",
        )
        unique, stats = deduplicate_jobs([gz, li])
        self.assertEqual(len(unique), 1)
        self.assertEqual(stats.duplicates_removed, 1)
        self.assertEqual(unique[0].source, "both")

    def test_smart_metadata_merge_preserves_best_fields_from_both_platforms(self) -> None:
        gz = JobPosting(
            id="gz-merge",
            title="Senior Backend Engineer",
            company="Wiz Technologies Ltd",
            location="Tel Aviv",
            work_mode="Hybrid",
            seniority="Senior",
            experience_min=5,
            experience_max=10,
            field="Backend",
            tech_stack=["Python", "FastAPI", "Kubernetes", "AWS"],
            description="Short description.",
            snippet="Short snippet.",
            apply_url="https://boards.greenhouse.io/wiz/jobs/999",
            posted_at="2026-12-20T09:00:00Z",
            first_seen_at="2026-12-20T09:30:00Z",
            job_age_days=3,
            job_age_label="3 days ago",
            source="goozali",
            sources=["goozali"],
            source_ids={"goozali": "gz-merge"},
        )
        li = JobPosting(
            id="li-merge",
            title="Sr. Backend Engineer (Hybrid)",
            company="Wiz",
            location="Tel Aviv-Yafo, Israel",
            work_mode="Unknown",
            seniority="",
            tech_stack=["Python", "Terraform"],
            description="Much longer and richer job description detailing distributed systems, Python, FastAPI, Kafka, and Terraform.",
            snippet="Longer snippet with more detail.",
            apply_url="https://www.boards.greenhouse.io/wiz/jobs/999?utm_source=linkedin&trk=abc",
            job_url="https://www.linkedin.com/jobs/view/999",
            posted_at="2026-12-21T09:00:00Z",
            first_seen_at="2026-12-21T09:00:00Z",
            job_age_days=2,
            job_age_label="2 days ago",
            applicants_count=34,
            applicants_text="34 applicants",
            source="linkedin",
            sources=["linkedin"],
            source_ids={"linkedin": "li-merge"},
            is_ai=True,
        )

        unique, stats = deduplicate_jobs([li, gz])  # Reverse order to ensure order-independent merge
        self.assertEqual(len(unique), 1)
        merged = unique[0]

        self.assertEqual(merged.source, "both")
        self.assertEqual(merged.sources, ["goozali", "linkedin"])
        self.assertEqual(merged.source_ids, {"goozali": "gz-merge", "linkedin": "li-merge"})
        # LinkedIn applicant metrics preserved
        self.assertEqual(merged.applicants_count, 34)
        self.assertEqual(merged.applicants_text, "34 applicants")
        # Goozali structured metadata preserved
        self.assertEqual(merged.work_mode, "Hybrid")
        self.assertEqual(merged.seniority, "Senior")
        self.assertEqual(merged.experience_min, 5)
        self.assertEqual(merged.experience_max, 10)
        for skill in ("Python", "FastAPI", "Kubernetes", "AWS", "Terraform"):
            self.assertIn(skill, merged.tech_stack)
        # Longest description & earliest valid posting date preserved
        self.assertIn("Much longer and richer", merged.description)
        self.assertEqual(merged.posted_at, "2026-12-20T09:00:00Z")
        self.assertEqual(merged.first_seen_at, "2026-12-20T09:30:00Z")
        self.assertEqual(merged.job_age_days, 3)
        self.assertEqual(merged.title, "Senior Backend Engineer")
        self.assertTrue(merged.is_ai)
        self.assertEqual(stats.matched_both, 1)

    def test_distinct_roles_at_same_company_are_not_merged(self) -> None:
        role_a = JobPosting(
            id="gz-a",
            title="Senior Frontend React Engineer",
            company="Wiz",
            apply_url="https://boards.greenhouse.io/wiz/jobs/101",
            source="goozali",
        )
        role_b = JobPosting(
            id="li-b",
            title="Principal Security Research Engineer",
            company="Wiz",
            apply_url="https://boards.greenhouse.io/wiz/jobs/202",
            source="linkedin",
        )
        unique, stats = deduplicate_jobs([role_a, role_b])
        self.assertEqual(len(unique), 2)
        self.assertEqual(stats.duplicates_removed, 0)
        self.assertEqual(stats.matched_both, 0)

    def test_deduplicator_on_sample_goozali_and_linkedin_files(self) -> None:
        ref_now = datetime(2026, 12, 23, 9, 30, 0, tzinfo=timezone.utc)
        gz_jobs = load_goozali_jobs_file(SAMPLE_GOOZALI_PATH, now=ref_now)
        li_jobs = load_linkedin_jobs_file(SAMPLE_LINKEDIN_PATH, now=ref_now)

        unique, stats = deduplicate_jobs(gz_jobs + li_jobs)
        self.assertEqual(stats.raw_total, 18)
        self.assertEqual(stats.goozali_count, 9)
        self.assertEqual(stats.linkedin_count, 9)
        # Wiz, Monday.com, Gong, and AI21 exist in both sample files
        self.assertEqual(stats.duplicates_removed, 4)
        self.assertEqual(stats.unique_total, 14)
        self.assertEqual(stats.matched_both, 4)
        self.assertEqual(stats.goozali_only, 5)
        self.assertEqual(stats.linkedin_only, 5)

        both_companies = {normalize_company(j.company) for j in unique if j.source == "both"}
        self.assertEqual(both_companies, {"wiz", "monday com", "gong", "ai21"})


if __name__ == "__main__":
    unittest.main()
