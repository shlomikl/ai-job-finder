"""Tests for job_finder.market_analyzer."""

from __future__ import annotations

import unittest

from job_finder.market_analyzer import analyze_market
from job_finder.models import JobPosting, MatchedJob, ResumeProfile, SearchPreferences


class TestMarketAnalyzer(unittest.TestCase):
    """Tests for skill demand stats, competition/freshness metrics, and Resume Advisor proposals."""

    def test_skill_demand_high_roi_gaps_and_distributions(self) -> None:
        resume = ResumeProfile(
            source_file="weak_resume.txt",
            candidate_name="Test Candidate",
            skills=["Python", "PostgreSQL"],
            seniority="Senior",
            has_metrics=False,
            has_summary=False,
            has_links=False,
            word_count=150,
        )

        matched_jobs = [
            MatchedJob(
                rank=1,
                job=JobPosting(
                    id="m1",
                    title="Senior Backend Engineer",
                    company="Wiz",
                    location="Tel Aviv-Yafo, Israel",
                    work_mode="Hybrid",
                    seniority="Senior",
                    field="Backend",
                    applicants_count=20,
                    job_age_days=1,
                ),
                match_score=82,
                matched_skills=["Python", "PostgreSQL"],
                missing_skills=["Terraform", "Kubernetes"],
            ),
            MatchedJob(
                rank=2,
                job=JobPosting(
                    id="m2",
                    title="Senior AI Engineer",
                    company="Wiz",
                    location="Tel Aviv",
                    work_mode="Hybrid",
                    seniority="Senior",
                    field="AI / ML",
                    applicants_count=40,
                    job_age_days=2,
                ),
                match_score=76,
                matched_skills=["Python"],
                missing_skills=["Terraform", "LLMs"],
            ),
            MatchedJob(
                rank=3,
                job=JobPosting(
                    id="m3",
                    title="Staff Platform Engineer",
                    company="Coralogix",
                    location="Herzliya",
                    work_mode="Remote",
                    seniority="Staff",
                    field="Platform",
                    applicants_count=90,
                    job_age_days=10,
                ),
                match_score=64,
                matched_skills=["Python"],
                missing_skills=["Terraform", "Rust"],
            ),
        ]

        insights = analyze_market(matched_jobs, resume, SearchPreferences())
        self.assertEqual(insights.total_jobs_analyzed, 3)

        # Skill demand frequencies & matched_by_candidate flag
        by_skill = {s.skill: s for s in insights.top_skills}
        self.assertEqual(by_skill["Python"].count, 3)
        self.assertEqual(by_skill["Python"].pct_of_jobs, 100.0)
        self.assertTrue(by_skill["Python"].matched_by_candidate)

        self.assertEqual(by_skill["Terraform"].count, 3)
        self.assertFalse(by_skill["Terraform"].matched_by_candidate)

        # High-ROI missing skills led by Terraform
        self.assertTrue(insights.high_roi_missing_skills)
        self.assertEqual(insights.high_roi_missing_skills[0].skill, "Terraform")
        self.assertEqual(insights.high_roi_missing_skills[0].count, 3)
        self.assertFalse(insights.high_roi_missing_skills[0].matched_by_candidate)

        # Work mode, seniority, location, and hiring company distributions
        self.assertEqual(insights.work_mode_distribution, {"Hybrid": 2, "Remote": 1})
        self.assertEqual(insights.seniority_distribution, {"Senior": 2, "Staff": 1})
        self.assertEqual(insights.location_distribution, {"Tel Aviv": 2, "Herzliya": 1})
        self.assertEqual(insights.top_hiring_companies[0], {"company": "Wiz", "openings": 2})

        # Competition & freshness metrics
        self.assertEqual(insights.avg_applicants, 50.0)
        self.assertEqual(insights.median_applicants, 40.0)
        self.assertEqual(insights.low_competition_count, 1)  # <= 25
        self.assertEqual(insights.fresh_jobs_count, 2)  # <= 3 days

        # Concrete Resume Improvement proposals for missing metrics, summary, links, and high-demand skills
        categories = {p.category: p for p in insights.resume_improvements}
        self.assertIn("Keyword Gaps", categories)
        self.assertIn("Terraform", categories["Keyword Gaps"].title)
        self.assertEqual(categories["Keyword Gaps"].priority, "High")

        self.assertIn("Impact & Metrics", categories)
        self.assertEqual(categories["Impact & Metrics"].priority, "High")

        self.assertIn("Structure & ATS", categories)
        ats_joined = " ".join(categories["Structure & ATS"].action_items)
        self.assertIn("Executive Summary", ats_joined)
        self.assertIn("GitHub", ats_joined)
        self.assertIn("150 words", ats_joined)

        self.assertIn("Positioning & Search Strategy", categories)

    def test_empty_matched_jobs_returns_actionable_proposal(self) -> None:
        resume = ResumeProfile(source_file="r.md", skills=["Python"])
        insights = analyze_market([], resume)
        self.assertEqual(insights.total_jobs_analyzed, 0)
        self.assertEqual(len(insights.resume_improvements), 1)
        self.assertEqual(insights.resume_improvements[0].category, "Search Strategy")


if __name__ == "__main__":
    unittest.main()
