"""Tests for job_finder.matcher and job_finder.preferences."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from job_finder.matcher import match_jobs
from job_finder.models import JobPosting, ResumeProfile, SearchPreferences
from job_finder.preferences import (
    load_preferences,
    reset_preferences,
    save_preferences,
    validate_preferences_dict,
)


def _sample_resume() -> ResumeProfile:
    return ResumeProfile(
        source_file="resume.md",
        candidate_name="Noam Ben-David",
        raw_text=(
            "Senior Backend & AI Platform Engineer in Tel Aviv building Python FastAPI "
            "PostgreSQL Kafka Kubernetes AWS LLMs RAG microservices distributed systems."
        ),
        skills=["Python", "FastAPI", "PostgreSQL", "Apache Kafka", "Kubernetes", "AWS", "LLMs", "RAG"],
        titles=["Senior Backend & AI Platform Engineer", "Backend Engineer"],
        seniority="Senior",
        years_experience=7,
        domains=["Backend", "AI / ML", "Data"],
        locations=["Tel Aviv"],
        work_modes=["Hybrid", "Remote"],
        has_metrics=True,
        has_summary=True,
        has_links=True,
        word_count=450,
    )


def _sample_jobs() -> list[JobPosting]:
    return [
        JobPosting(
            id="j1",
            title="Senior Backend AI Platform Engineer",
            company="Wiz",
            location="Tel Aviv",
            work_mode="Hybrid",
            seniority="Senior",
            field="Backend",
            tech_stack=["Python", "FastAPI", "PostgreSQL", "Apache Kafka", "Kubernetes", "AWS", "LLMs"],
            description="Build Python FastAPI microservices and Kafka LLM pipelines on AWS Kubernetes.",
            job_age_days=1,
            applicants_count=20,
            is_ai=True,
            is_managerial=False,
        ),
        JobPosting(
            id="j2",
            title="Backend Engineering Manager",
            company="BlockedCorp",
            location="Tel Aviv",
            work_mode="Remote",
            seniority="Lead",
            field="Backend",
            tech_stack=["Python", "AWS", "PostgreSQL"],
            description="Lead backend teams building cloud services on AWS with crypto blockchain integrations.",
            job_age_days=5,
            applicants_count=120,
            is_ai=False,
            is_managerial=True,
        ),
        JobPosting(
            id="j3",
            title="Junior Frontend Developer",
            company="PixelUI",
            location="Haifa",
            work_mode="On-site",
            seniority="Junior",
            field="Frontend",
            tech_stack=["JavaScript", "React", "CSS"],
            description="Build web UI components in React and CSS.",
            job_age_days=20,
            applicants_count=250,
            is_ai=False,
            is_managerial=False,
        ),
        JobPosting(
            id="j4",
            title="Engineering Team Lead - AI Platform",
            company="AI21",
            location="Tel Aviv",
            work_mode="Hybrid",
            seniority="Lead",
            field="AI / ML",
            tech_stack=["Python", "LLMs", "RAG", "Kubernetes", "AWS"],
            description="Lead an AI Platform engineering team deploying LLMs and RAG pipelines on Kubernetes.",
            job_age_days=2,
            applicants_count=15,
            is_ai=True,
            is_managerial=True,
        ),
    ]


class TestMatcherAndPreferences(unittest.TestCase):
    """Tests for Resume-Only fallback, UTF-8 preferences persistence, filters, and ranking."""

    def test_absent_and_empty_preferences_trigger_resume_only_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            missing = Path(tmpdir) / "nonexistent.json"
            prefs_missing = load_preferences(missing)
            self.assertTrue(prefs_missing.is_resume_only())

            empty_file = Path(tmpdir) / "empty.json"
            empty_file.write_text("", encoding="utf-8")
            self.assertTrue(load_preferences(empty_file).is_resume_only())

            empty_obj = Path(tmpdir) / "empty_obj.json"
            empty_obj.write_text("{}", encoding="utf-8")
            self.assertTrue(load_preferences(empty_obj).is_resume_only())

        jobs = _sample_jobs()
        matched, filtered = match_jobs(jobs, _sample_resume(), prefs_missing)
        self.assertEqual(filtered, 0)
        self.assertEqual(len(matched), len(jobs))

    def test_preferences_save_load_reset_roundtrip_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pref_path = Path(tmpdir) / "config" / "preferences.json"
            prefs = SearchPreferences(
                target_roles=["Senior Backend Engineer", "מהנדס בקאנד בכיר"],
                must_have_skills=["Python", "Kubernetes"],
                exclude_companies=["BlockedCorp"],
                exclude_keywords=["crypto"],
                locations=["Tel Aviv", "תל אביב"],
                work_modes=["Hybrid", "Remote"],
                seniority_levels=["Senior", "Lead"],
                ai_only=True,
                max_job_age_days=7,
                max_applicants=80,
                min_match_score=60,
            )
            self.assertFalse(prefs.is_resume_only())

            saved_path = save_preferences(prefs, pref_path)
            self.assertEqual(saved_path, pref_path)
            self.assertTrue(pref_path.exists())
            raw_json = pref_path.read_text(encoding="utf-8")
            self.assertIn("תל אביב", raw_json)
            self.assertIn("מהנדס בקאנד בכיר", raw_json)

            loaded = load_preferences(pref_path)
            self.assertFalse(loaded.is_resume_only())
            self.assertEqual(loaded.target_roles, prefs.target_roles)
            self.assertEqual(loaded.locations, prefs.locations)
            self.assertEqual(loaded.must_have_skills, ["Python", "Kubernetes"])
            self.assertEqual(loaded.max_job_age_days, 7)
            self.assertEqual(loaded.max_applicants, 80)
            self.assertEqual(loaded.min_match_score, 60)

            reset = reset_preferences(pref_path)
            self.assertFalse(pref_path.exists())
            self.assertTrue(reset.is_resume_only())

    def test_validate_preferences_rejects_bad_bounds(self) -> None:
        with self.assertRaises(ValueError):
            validate_preferences_dict({"max_applicants": -5})
        with self.assertRaises(ValueError):
            validate_preferences_dict({"min_match_score": 150})
        with self.assertRaises(ValueError):
            validate_preferences_dict({"scoring_weights": {"skills": 0, "title": 0, "seniority": 0, "keywords": 0, "location_mode": 0}})

    def test_fine_tuned_filters_all_constraints(self) -> None:
        resume = _sample_resume()
        jobs = _sample_jobs()

        # exclude_companies
        m, f = match_jobs(jobs, resume, SearchPreferences(exclude_companies=["BlockedCorp"]))
        self.assertEqual(f, 1)
        self.assertNotIn("j2", {x.job.id for x in m})

        # exclude_keywords
        m, f = match_jobs(jobs, resume, SearchPreferences(exclude_keywords=["blockchain"]))
        self.assertEqual(f, 1)
        self.assertNotIn("j2", {x.job.id for x in m})

        # must_have_skills (with alias normalization: k8s -> Kubernetes)
        m, f = match_jobs(jobs, resume, SearchPreferences(must_have_skills=["k8s", "Python"]))
        self.assertEqual({x.job.id for x in m}, {"j1", "j4"})
        self.assertEqual(f, 2)

        # locations
        m, f = match_jobs(jobs, resume, SearchPreferences(locations=["Haifa"]))
        self.assertEqual({x.job.id for x in m}, {"j3"})

        # work_modes
        m, f = match_jobs(jobs, resume, SearchPreferences(work_modes=["Remote"]))
        self.assertEqual({x.job.id for x in m}, {"j2"})

        # seniority_levels
        m, f = match_jobs(jobs, resume, SearchPreferences(seniority_levels=["Senior"]))
        self.assertEqual({x.job.id for x in m}, {"j1"})

        # max_job_age_days
        m, f = match_jobs(jobs, resume, SearchPreferences(max_job_age_days=2))
        self.assertEqual({x.job.id for x in m}, {"j1", "j4"})

        # max_applicants
        m, f = match_jobs(jobs, resume, SearchPreferences(max_applicants=50))
        self.assertEqual({x.job.id for x in m}, {"j1", "j4"})

        # ai_only
        m, f = match_jobs(jobs, resume, SearchPreferences(ai_only=True))
        self.assertEqual({x.job.id for x in m}, {"j1", "j4"})

        # managerial_only
        m, f = match_jobs(jobs, resume, SearchPreferences(managerial_only=True))
        self.assertEqual({x.job.id for x in m}, {"j2", "j4"})

        # min_match_score
        m, f = match_jobs(jobs, resume, SearchPreferences(min_match_score=70))
        self.assertTrue(all(x.match_score >= 70 for x in m))
        self.assertNotIn("j3", {x.job.id for x in m})
        self.assertGreaterEqual(f, 1)

    def test_scores_within_0_100_and_deterministic_ranking_with_tie_breakers(self) -> None:
        resume = _sample_resume()
        # Create identical jobs except for tie-breaker attributes (applicants, age, company)
        common = dict(
            title="Senior Backend Engineer",
            location="Tel Aviv",
            work_mode="Hybrid",
            seniority="Senior",
            field="Backend",
            tech_stack=["Python", "FastAPI", "PostgreSQL", "AWS"],
            description="Python FastAPI PostgreSQL AWS backend microservices.",
        )
        tie_jobs = [
            JobPosting(id="t1", company="Zeta", applicants_count=50, job_age_days=1, **common),
            JobPosting(id="t2", company="Beta", applicants_count=10, job_age_days=3, **common),
            JobPosting(id="t3", company="Alpha", applicants_count=10, job_age_days=1, **common),
            JobPosting(id="t4", company="Aardvark", applicants_count=10, job_age_days=1, **common),
        ]

        matched, filtered = match_jobs(tie_jobs, resume, SearchPreferences())
        self.assertEqual(filtered, 0)
        self.assertEqual(len(matched), 4)
        for idx, item in enumerate(matched, start=1):
            self.assertEqual(item.rank, idx)
            self.assertGreaterEqual(item.match_score, 0)
            self.assertLessEqual(item.match_score, 100)

        # Verify scores descending
        scores = [m.match_score for m in matched]
        self.assertEqual(scores, sorted(scores, reverse=True))

        # All 4 have equal score -> tie-break order: fewest applicants, freshest age, alphabetical company
        self.assertEqual([m.job.id for m in matched], ["t4", "t3", "t2", "t1"])


if __name__ == "__main__":
    unittest.main()
