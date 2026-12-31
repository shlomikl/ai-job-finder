"""Tests for job_finder.interview_prep, job_finder.report_generator, and end-to-end pipeline."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_finder.interview_prep import generate_top_prep_plans
from job_finder.market_analyzer import analyze_market
from job_finder.matcher import match_jobs
from job_finder.models import (
    DedupStats,
    JobPosting,
    PipelineReport,
    ResumeProfile,
    SearchPreferences,
)
from job_finder.pipeline import run_pipeline
from job_finder.report_generator import generate_prep_for_job, generate_reports, safe_external_url


class TestInterviewPrepAndReports(unittest.TestCase):
    """End-to-end tests for pipeline output, bilingual EN/HE prep pages, attribution, and XSS safety."""

    def test_end_to_end_sample_pipeline_and_all_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            out_dir = root / "reports"
            missing_pref = root / "config" / "preferences.json"
            temp_last_run = root / "data" / "last_run.json"

            with patch("job_finder.pipeline.DEFAULT_LAST_RUN_PATH", temp_last_run):
                report = run_pipeline(
                    preferences_path=missing_pref,
                    output_dir=out_dir,
                    use_samples=True,
                )

            self.assertEqual(report.mode, "resume_only")
            self.assertTrue(report.is_demo)
            self.assertEqual(report.dedup_stats.raw_total, 18)
            self.assertEqual(report.dedup_stats.duplicates_removed, 4)
            self.assertEqual(len(report.matched_jobs), 14)
            self.assertEqual(len(report.prep_plans), 5)
            self.assertTrue(temp_last_run.exists())

            # Core report artifacts
            index_path = out_dir / "index.html"
            insights_html_path = out_dir / "market-insights.html"
            insights_md_path = out_dir / "market_insights.md"
            data_json_path = out_dir / "report_data.json"

            for artifact in (
                index_path,
                insights_html_path,
                insights_md_path,
                data_json_path,
                out_dir / "assets" / "styles.css",
                out_dir / "assets" / "dashboard.js",
                out_dir / "assets" / "prep.js",
            ):
                self.assertTrue(artifact.exists(), f"Missing expected artifact: {artifact}")

            index_html = index_path.read_text(encoding="utf-8")
            insights_html = insights_html_path.read_text(encoding="utf-8")
            insights_md = insights_md_path.read_text(encoding="utf-8")
            report_data = json.loads(data_json_path.read_text(encoding="utf-8"))

            self.assertEqual(report_data["attribution"], "Jobs data: Goozali")
            self.assertEqual(len(report_data["prep_plans"]), 5)

            # Mandatory Goozali attribution in main reports
            self.assertIn("Jobs data: Goozali", index_html)
            self.assertIn("Jobs data: Goozali", insights_html)
            self.assertIn("Jobs data: Goozali", insights_md)

            # Interactive Applied tracking column & updated colspan
            self.assertIn('data-sort-key="applied"', index_html)
            self.assertIn('id="filter-applied"', index_html)
            self.assertIn("data-applied-checkbox", index_html)
            self.assertIn('colspan="10"', index_html)
            self.assertNotIn('colspan="9"', index_html)

            # Client-side pagination controls & JS persistence
            self.assertIn('id="pagination-bar"', index_html)
            self.assertIn('id="page-size-select"', index_html)
            self.assertIn('id="pagination-controls"', index_html)
            self.assertIn('aria-label="Job list pagination"', index_html)
            dashboard_js = (out_dir / "assets" / "dashboard.js").read_text(encoding="utf-8")
            self.assertIn("PAGE_SIZE_STORAGE_KEY", dashboard_js)

            # On-demand interview prep buttons for non-Top-5 jobs (#6-#14) & status banner
            self.assertIn('id="prep-status-banner"', index_html)
            self.assertIn("data-generate-prep", index_html)
            self.assertIn("Generate Prep", index_html)

            # Verify ALL 10 Top-5 bilingual prep HTML files
            prep_files = list((out_dir / "prep").glob("*.html"))
            self.assertEqual(len(prep_files), 10)

            hebrew_re = re.compile(r"[\u0590-\u05FF]")
            for plan in report.prep_plans:
                en_file = out_dir / plan.en_filename
                he_file = out_dir / plan.he_filename
                self.assertTrue(en_file.exists(), f"Missing EN prep file: {en_file}")
                self.assertTrue(he_file.exists(), f"Missing HE prep file: {he_file}")

                # Main index.html links directly to both EN and HE prep pages
                self.assertIn(f'href="{plan.en_filename}"', index_html)
                self.assertIn(f'href="{plan.he_filename}"', index_html)

                # Validate English (LTR) prep page
                en_html = en_file.read_text(encoding="utf-8")
                self.assertIn('<html lang="en" dir="ltr">', en_html)
                self.assertIn('href="../index.html"', en_html)
                self.assertIn(f'href="{Path(plan.he_filename).name}"', en_html)
                self.assertIn("Jobs data: Goozali", en_html)

                # Validate Hebrew (RTL) prep page
                he_html = he_file.read_text(encoding="utf-8")
                self.assertIn('<html lang="he" dir="rtl">', he_html)
                self.assertIsNotNone(hebrew_re.search(he_html), f"No Hebrew characters in {he_file}")
                self.assertIn('class="ltr-term"', he_html)
                self.assertIn('href="../index.html"', he_html)
                self.assertIn(f'href="{Path(plan.en_filename).name}"', he_html)
                self.assertIn("Jobs data: Goozali", he_html)

            # Direct generate_prep_for_job call on rank #6 (offline template mode for unit test)
            res1 = generate_prep_for_job(reports_dir=out_dir, rank=6, use_gemini=False)
            res2 = generate_prep_for_job(reports_dir=out_dir, job_id=res1["job_id"], use_gemini=False)
            self.assertEqual(res1["prep_en_path"], res2["prep_en_path"])
            self.assertEqual(res1["prep_he_path"], res2["prep_he_path"])
            updated_index = index_path.read_text(encoding="utf-8")
            self.assertIn(f'href="{res1["prep_en_path"]}"', updated_index)
            self.assertIn(f'href="{res1["prep_he_path"]}"', updated_index)
            self.assertNotIn(f'data-prep-cell="{res1["job_id"]}"><button', updated_index)
            self.assertEqual(len(list((out_dir / "prep").glob("*.html"))), 12)
            # Verify AI upload panel & full UI filter controls are present
            self.assertIn('id="ai-resume-panel"', updated_index)
            self.assertIn('id="resume-upload-input"', updated_index)
            self.assertIn('id="filter-seniority"', updated_index)
            self.assertIn('id="filter-field"', updated_index)
            self.assertIn('id="filter-exclude"', updated_index)
            self.assertIn('id="filter-ai-only"', updated_index)
            self.assertIn('id="filter-managerial-only"', updated_index)

    def test_xss_and_unsafe_url_escaping_in_all_generated_html(self) -> None:
        # Direct URL validator checks
        self.assertEqual(safe_external_url("javascript:alert(1)"), "")
        self.assertEqual(safe_external_url("JAVASCRIPT:alert(1)"), "")
        self.assertEqual(safe_external_url("data:text/html,<script>alert(1)</script>"), "")
        self.assertEqual(safe_external_url("https://example.com/jobs/1"), "https://example.com/jobs/1")

        xss_script = "<script>alert(1)</script>"
        xss_img = "<img src=x onerror=alert(1)>"
        xss_js_url = "javascript:alert(1)"

        malicious_job = JobPosting(
            id="xss-1",
            title=f"Senior Python Engineer {xss_script}",
            company=f"EvilCorp {xss_img}",
            company_url=xss_js_url,
            location=f"Tel Aviv {xss_img}",
            work_mode="Hybrid",
            seniority="Senior",
            field="Backend",
            tech_stack=["Python", "FastAPI", "Kubernetes"],
            snippet=f"Build APIs {xss_script} {xss_img}",
            description=f"Detailed role {xss_script} and {xss_img} using Python and FastAPI.",
            apply_url=xss_js_url,
            job_url="javascript:void(0)",
            applicants_count=12,
            applicants_text=f"12 applicants {xss_script}",
            job_age_days=1,
            job_age_label=f"1 day ago {xss_img}",
            source="both",
            sources=["goozali", "linkedin"],
        )
        resume = ResumeProfile(
            source_file="resume.md",
            candidate_name=f"Noam {xss_script}",
            raw_text="Senior Python FastAPI Kubernetes Backend Engineer.",
            skills=["Python", "FastAPI"],
            titles=["Senior Python Engineer"],
            seniority="Senior",
            years_experience=6,
            domains=["Backend"],
            locations=["Tel Aviv"],
            work_modes=["Hybrid"],
            has_metrics=True,
            has_summary=True,
            has_links=True,
            word_count=300,
        )

        matched, _ = match_jobs([malicious_job], resume, SearchPreferences())
        insights = analyze_market(matched, resume, SearchPreferences())
        plans = generate_top_prep_plans(matched, resume, top_n=5)
        report = PipelineReport(
            generated_at="2026-12-23 10:00 UTC",
            mode="resume_only",
            is_demo=False,
            resume=resume,
            preferences=SearchPreferences(),
            dedup_stats=DedupStats(raw_total=1, unique_total=1, matched_both=1),
            matched_jobs=matched,
            market_insights=insights,
            prep_plans=plans,
            attribution="Jobs data: Goozali",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir)
            generate_reports(report, output_dir=out_dir)

            html_files = [
                out_dir / "index.html",
                out_dir / "market-insights.html",
                out_dir / plans[0].en_filename,
                out_dir / plans[0].he_filename,
            ]
            js_href_re = re.compile(r'href\s*=\s*["\']\s*javascript:', re.IGNORECASE)

            for html_file in html_files:
                content = html_file.read_text(encoding="utf-8")
                self.assertNotIn(
                    "<script>alert(1)</script>",
                    content,
                    f"Raw <script> payload found in {html_file.name}",
                )
                self.assertNotIn(
                    "<img src=x onerror=alert(1)>",
                    content,
                    f"Raw <img> XSS payload found in {html_file.name}",
                )
                self.assertIsNone(
                    js_href_re.search(content),
                    f"Executable javascript: href found in {html_file.name}",
                )

            # Confirm index.html safely HTML-escaped the injected angle brackets
            index_content = (out_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", index_content)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", index_content)

    def test_location_normalization_and_filter_dropdown(self) -> None:
        from job_finder.report_generator import _extract_location_keys, render_index_html

        keys_tlv_il = _extract_location_keys("Tel Aviv-Yafo, il", "Hybrid")
        self.assertIn("tel aviv", keys_tlv_il)
        self.assertIn("israel", keys_tlv_il)
        self.assertNotIn("united states", keys_tlv_il)

        keys_herz = _extract_location_keys("Herzliya, Tel Aviv District, Israel")
        self.assertIn("herzliya", keys_herz)
        self.assertIn("tel aviv", keys_herz)
        self.assertIn("israel", keys_herz)

        keys_he = _extract_location_keys("תל אביב")
        self.assertIn("tel aviv", keys_he)
        self.assertIn("israel", keys_he)

        keys_sf = _extract_location_keys("North America Remote / San Francisco, CA")
        self.assertIn("united states", keys_sf)
        self.assertIn("san francisco", keys_sf)
        self.assertIn("remote", keys_sf)

        self.assertEqual(_extract_location_keys(""), ["unspecified"])
        self.assertEqual(_extract_location_keys("", "Remote"), ["unspecified", "remote"])

        jobs = [
            JobPosting(id="l1", title="Backend Lead", company="Wiz", location="Tel Aviv-Yafo, il", work_mode="Hybrid"),
            JobPosting(id="l2", title="SWE", company="Gong", location="Herzliya, Israel", work_mode="On-site"),
            JobPosting(id="l3", title="Staff Eng", company="Acme", location="North America Remote / San Francisco, CA", work_mode="Remote"),
            JobPosting(id="l4", title="EM", company="UnknownCo", location="", work_mode="Unknown"),
        ]
        resume = ResumeProfile(source_file="r.md", candidate_name="Tester", skills=["Python"])
        matched, _ = match_jobs(jobs, resume, SearchPreferences())
        insights = analyze_market(matched, resume, SearchPreferences())
        report = PipelineReport(
            generated_at="2026-12-24 12:00 UTC",
            mode="resume_only",
            is_demo=False,
            resume=resume,
            preferences=SearchPreferences(),
            dedup_stats=DedupStats(raw_total=4, unique_total=4),
            matched_jobs=matched,
            market_insights=insights,
            prep_plans=[],
            attribution="Jobs data: Goozali",
        )
        html_out = render_index_html(report)
        self.assertIn('id="filter-location"', html_out)
        self.assertIn('<optgroup label="Regions">', html_out)
        self.assertIn('<optgroup label="Cities">', html_out)
        self.assertIn("Israel (All)", html_out)
        self.assertIn("Tel Aviv", html_out)
        self.assertIn("Herzliya", html_out)
        self.assertIn("data-location-keys=\"|tel aviv|israel|\"", html_out)


if __name__ == "__main__":
    unittest.main()
