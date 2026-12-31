"""Offline unit tests for job_finder.career_scraper and career_page pipeline integration."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from job_finder.career_scraper import (
    _extract_ashby,
    _extract_comeet_positions_from_html,
    _extract_greenhouse,
    _extract_smartrecruiters,
    _extract_workday,
    extract_html_job_links,
    extract_jsonld_jobs,
    filter_jobs_for_israel_and_cap,
    infer_field_and_secondary,
    infer_seniority,
    infer_work_mode,
)
from job_finder.deduplicator import deduplicate_jobs
from job_finder.matcher import match_jobs
from job_finder.models import JobPosting, ResumeProfile, SearchPreferences
from job_finder.pipeline import run_pipeline

_NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


class TestCareerScraper(unittest.TestCase):
    """Tests for ATS extractors, JSON-LD, HTML links, inference, dedup, matching, and HTML report rendering."""

    def test_ats_parsers_greenhouse_ashby_smartrecruiters_comeet_workday(self) -> None:
        # Greenhouse
        gh_payload = {
            "jobs": [
                {
                    "title": "Senior Backend Engineer",
                    "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/101",
                    "location": {"name": "Tel Aviv, Israel"},
                    "departments": [{"name": "R&D"}],
                    "updated_at": "2026-12-22T10:00:00Z",
                    "content": "<p>Build Python and Kubernetes microservices in a hybrid team.</p>",
                }
            ]
        }
        with patch("job_finder.career_scraper._fetch_json", return_value=(200, gh_payload)):
            gh_jobs = _extract_greenhouse("acme", "510000001", "Acme", "https://job-boards.greenhouse.io/acme", _NOW)
        self.assertEqual(len(gh_jobs), 1)
        self.assertEqual(gh_jobs[0].source, "career_page")
        self.assertEqual(gh_jobs[0].field, "Software Engineering")
        self.assertEqual(gh_jobs[0].work_mode, "Hybrid")
        self.assertIn("Python", gh_jobs[0].tech_stack)
        self.assertIn("Kubernetes", gh_jobs[0].tech_stack)
        self.assertEqual(gh_jobs[0].job_age_days, 2)

        # Ashby
        ash_payload = {
            "jobs": [
                {
                    "title": "AI Platform Lead",
                    "location": "Remote",
                    "isRemote": True,
                    "department": "AI Engineering",
                    "jobUrl": "https://jobs.ashbyhq.com/acme/abc-123",
                    "publishedAt": "2026-12-23T00:00:00Z",
                    "descriptionPlain": "Lead LLMs and RAG platform engineering.",
                }
            ]
        }
        with patch("job_finder.career_scraper._fetch_json", return_value=(200, ash_payload)):
            ash_jobs = _extract_ashby("acme", "510000001", "Acme", "https://jobs.ashbyhq.com/acme", _NOW)
        self.assertEqual(len(ash_jobs), 1)
        self.assertEqual(ash_jobs[0].work_mode, "Remote")
        self.assertTrue(ash_jobs[0].is_ai)
        self.assertTrue(ash_jobs[0].is_managerial)

        # SmartRecruiters
        sr_payload = {
            "content": [
                {
                    "id": "999",
                    "name": "Engineering Manager",
                    "location": {"city": "Tel Aviv", "country": "IL", "remote": False},
                    "department": {"label": "Software"},
                    "releasedDate": "2026-12-20T00:00:00Z",
                }
            ]
        }
        with patch("job_finder.career_scraper._fetch_json", return_value=(200, sr_payload)):
            sr_jobs = _extract_smartrecruiters("Acme", "510000001", "Acme", "https://careers.smartrecruiters.com/Acme", _NOW)
        self.assertEqual(len(sr_jobs), 1)
        self.assertEqual(sr_jobs[0].apply_url, "https://jobs.smartrecruiters.com/Acme/999")
        self.assertEqual(sr_jobs[0].seniority, "Manager")

        # Comeet embedded HTML COMPANY_POSITIONS_DATA
        comeet_positions = [
            {
                "name": "Senior DevOps Engineer",
                "department": "Cloud",
                "location": {"name": "Herzliya, Israel", "is_remote": False},
                "url_active_page": "https://www.comeet.com/jobs/acme/AB.123/senior-devops/99.1",
                "time_updated": "2026-12-21T10:00:00Z",
                "details": [{"value": "Terraform, AWS, Kubernetes"}],
            }
        ]
        comeet_html = f"<script>var COMPANY_POSITIONS_DATA = {json.dumps(comeet_positions)};</script>"
        cm_jobs = _extract_comeet_positions_from_html(
            comeet_html, "510000001", "Acme", "https://www.comeet.com/jobs/acme/AB.123", _NOW
        )
        self.assertEqual(len(cm_jobs), 1)
        self.assertIn("AWS", cm_jobs[0].tech_stack)
        self.assertEqual(cm_jobs[0].location, "Herzliya, Israel")

        # Workday POST API
        wd_payload = {
            "total": 1,
            "jobPostings": [
                {
                    "title": "Software Team Lead",
                    "externalPath": "/job/Tel-Aviv/Software-Team-Lead_R1234",
                    "locationsText": "Tel Aviv, Israel",
                    "postedOn": "2026-12-24",
                }
            ],
        }
        with patch("job_finder.career_scraper._post_json", return_value=(200, wd_payload)):
            wd_jobs = _extract_workday(
                "https://acme.wd5.myworkdayjobs.com/en-US/AcmeCareers",
                "510000001",
                "Acme",
                "https://acme.wd5.myworkdayjobs.com/en-US/AcmeCareers",
                _NOW,
            )
        self.assertEqual(len(wd_jobs), 1)
        self.assertEqual(wd_jobs[0].apply_url, "https://acme.wd5.myworkdayjobs.com/AcmeCareers/job/Tel-Aviv/Software-Team-Lead_R1234")

    def test_jsonld_and_html_job_link_extraction_filters_nav_noise(self) -> None:
        jsonld_html = """
        <html><head>
          <script type="application/ld+json">
          {
            "@context": "https://schema.org",
            "@graph": [
              {
                "@type": "JobPosting",
                "title": "Staff Software Engineer",
                "description": "<p>Distributed systems with Go and Kafka.</p>",
                "datePosted": "2026-12-22",
                "jobLocationType": "TELECOMMUTE",
                "url": "https://acme.io/careers/staff-software-engineer",
                "jobLocation": {"@type": "Place", "address": {"addressLocality": "Tel Aviv", "addressCountry": "IL"}}
              }
            ]
          }
          </script>
        </head><body></body></html>
        """
        ld_jobs = extract_jsonld_jobs(jsonld_html, "510000001", "Acme", "https://acme.io/careers", _NOW)
        self.assertEqual(len(ld_jobs), 1)
        self.assertEqual(ld_jobs[0].title, "Staff Software Engineer")
        self.assertEqual(ld_jobs[0].work_mode, "Remote")
        self.assertIn("Go", ld_jobs[0].tech_stack)

        links_html = """
        <html><body>
          <a href="/careers">Careers</a>
          <a href="/privacy">Privacy Policy</a>
          <a href="https://twitter.com/acme">Senior Engineer on Twitter</a>
          <a href="/jobs/apply">Apply Now</a>
          <a href="/jobs/senior-backend-engineer">Senior Backend Engineer</a>
          <a href="/positions/engineering-manager-ai">Engineering Manager - AI Platform</a>
          <a href="/careers/role.pdf">Brochure PDF</a>
          <a href="/he/jobs/123">מפתח בקאנד בכיר</a>
        </body></html>
        """
        link_jobs = extract_html_job_links(links_html, "https://acme.io/careers", "510000001", "Acme", "https://acme.io/careers", _NOW)
        titles = {j.title for j in link_jobs}
        self.assertEqual(
            titles,
            {"Senior Backend Engineer", "Engineering Manager - AI Platform", "מפתח בקאנד בכיר"},
        )

    def test_field_seniority_workmode_inference_and_israel_filter(self) -> None:
        self.assertEqual(infer_field_and_secondary("Senior Backend Engineer", "R&D", "Python AWS")[0], "Software Engineering")
        self.assertEqual(infer_field_and_secondary("Software Engineering Manager", "Platform")[0], "Software Engineering")
        self.assertEqual(infer_field_and_secondary("Account Executive", "Sales")[0], "Sales / Business")
        self.assertEqual(infer_field_and_secondary("Talent Acquisition Specialist", "HR")[0], "HR / Operations")
        self.assertEqual(infer_field_and_secondary("Product Manager", "Product")[0], "Product")
        self.assertEqual(infer_seniority("VP Engineering"), "Director")
        self.assertEqual(infer_seniority("Engineering Team Lead"), "Lead")
        self.assertEqual(infer_work_mode("", "Tel Aviv (Hybrid)"), "Hybrid")
        self.assertEqual(infer_work_mode("", "New York"), "Unknown")

        # Large multinational board (>25 jobs) filters to Israel / Remote / unspecified
        big_board = [
            JobPosting(
                id=f"us_{i}",
                title=f"Backend Engineer {i}",
                company="MegaCorp",
                location="New York, USA",
                work_mode="On-site",
                apply_url=f"https://megacorp.com/jobs/us-{i}",
                source="career_page",
            )
            for i in range(26)
        ]
        big_board.append(
            JobPosting(
                id="il_1",
                title="Software Engineering Manager",
                company="MegaCorp",
                location="Tel Aviv, Israel",
                work_mode="Hybrid",
                apply_url="https://megacorp.com/jobs/il-1",
                source="career_page",
            )
        )
        big_board.append(
            JobPosting(
                id="rem_1",
                title="Senior Python Engineer",
                company="MegaCorp",
                location="Remote",
                work_mode="Remote",
                apply_url="https://megacorp.com/jobs/rem-1",
                source="career_page",
            )
        )
        filtered = filter_jobs_for_israel_and_cap(big_board, israel_only=True, max_per_company=50)
        self.assertEqual({j.id for j in filtered}, {"il_1", "rem_1"})

    def test_pipeline_dedup_matcher_and_html_report_with_career_page_jobs(self) -> None:
        cp_job_unknown_mode = JobPosting(
            id="cp_1",
            title="Software Engineering Manager",
            company="Pentera",
            location="Petah Tikva, Israel",
            work_mode="Unknown",
            seniority="Manager",
            field="Software Engineering",
            tech_stack=["Python", "Kubernetes", "AWS"],
            description="Manage a backend team building Python microservices.",
            apply_url="https://pentera.io/careers/software-engineering-manager",
            source="career_page",
        )
        cp_job_onsite = JobPosting(
            id="cp_2",
            title="Senior Software Engineer",
            company="OtherCo",
            location="Tel Aviv",
            work_mode="On-site",
            seniority="Senior",
            field="Software Engineering",
            tech_stack=["Python"],
            apply_url="https://otherco.io/careers/senior-swe",
            source="career_page",
        )
        gz_job = JobPosting(
            id="gz_1",
            title="Software Engineering Manager",
            company="Pentera",
            location="Petah Tikva",
            work_mode="Hybrid",
            seniority="Manager",
            field="Software Engineering",
            tech_stack=["Python", "Docker"],
            apply_url="https://pentera.io/careers/software-engineering-manager",
            source="goozali",
        )

        # Dedup merges career_page into goozali while keeping career_page_count accurate
        unique, stats = deduplicate_jobs([cp_job_unknown_mode, cp_job_onsite, gz_job])
        self.assertEqual(stats.career_page_count, 2)
        self.assertEqual(stats.duplicates_removed, 1)
        self.assertEqual(stats.career_page_only, 1)

        # Matcher keeps Unknown work_mode when prefs.work_modes == ["Hybrid"] but drops explicit On-site
        resume = ResumeProfile(
            source_file="resume.md",
            candidate_name="Test Candidate",
            skills=["Python", "Kubernetes", "AWS"],
            titles=["Software Engineering Manager"],
            seniority="Manager",
        )
        prefs = SearchPreferences(work_modes=["Hybrid"], fields=["Software Engineering"])
        matched, filtered_out = match_jobs([cp_job_unknown_mode, cp_job_onsite], resume, prefs)
        self.assertEqual([m.job.id for m in matched], ["cp_1"])
        self.assertEqual(filtered_out, 1)

        # End-to-end report generation renders badge-source-career_page, filter option & Goozali attribution
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            resume_p = tmp / "resume.md"
            resume_p.write_text("# Test Candidate\nSoftware Engineering Manager\nPython Kubernetes AWS", encoding="utf-8")
            cp_json = tmp / "career_page_jobs.json"
            cp_json.write_text(
                json.dumps({"jobs": [cp_job_unknown_mode.to_dict()]}, ensure_ascii=False),
                encoding="utf-8",
            )
            gz_json = tmp / "goozali_jobs.json"
            gz_json.write_text(json.dumps({"jobs": []}, ensure_ascii=False), encoding="utf-8")
            li_json = tmp / "linkedin_jobs.json"
            li_json.write_text(json.dumps({"jobs": []}, ensure_ascii=False), encoding="utf-8")
            pref_json = tmp / "preferences.json"
            pref_json.write_text(json.dumps({"work_modes": ["Hybrid"], "fields": ["Software Engineering"]}), encoding="utf-8")
            out_dir = tmp / "reports"

            report = run_pipeline(
                resume_path=resume_p,
                preferences_path=pref_json,
                goozali_file=gz_json,
                linkedin_file=li_json,
                career_jobs_file=cp_json,
                output_dir=out_dir,
                use_samples=False,
            )
            self.assertEqual(report.dedup_stats.career_page_count, 1)
            index_html = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("badge-source-career_page", index_html)
            self.assertIn('<option value="career_page">Career Page Only</option>', index_html)
            self.assertIn("Career Pages: 1", index_html)
            self.assertIn("Jobs data: Goozali", index_html)


if __name__ == "__main__":
    unittest.main()
