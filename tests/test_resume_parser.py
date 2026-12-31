"""Tests for job_finder.resume_parser."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from job_finder.resume_parser import (
    discover_latest_resume,
    extract_skills_from_text,
    normalize_skill_name,
    parse_resume_file,
    parse_resume_text,
    read_resume_text,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_RESUME_PATH = REPO_ROOT / "samples" / "sample_resume.md"


def _create_minimal_docx(path: Path, paragraphs: list[str], table_cells: list[str]) -> Path:
    """Build a valid minimal .docx archive containing paragraphs and a table using stdlib zipfile."""
    w_ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    p_xml = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    tc_xml = "".join(
        f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in table_cells
    )
    table_xml = f"<w:tbl><w:tr>{tc_xml}</w:tr></w:tbl>" if table_cells else ""
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{w_ns}">'
        f"<w:body>{p_xml}{table_xml}</w:body>"
        f"</w:document>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return path


class TestResumeParser(unittest.TestCase):
    """Comprehensive tests for resume discovery, file reading, and structured extraction."""

    def test_parse_sample_resume_md(self) -> None:
        profile = parse_resume_file(SAMPLE_RESUME_PATH)
        self.assertEqual(profile.candidate_name, "Noam Ben-David")
        self.assertEqual(profile.seniority, "Senior")
        self.assertEqual(profile.years_experience, 7)
        self.assertTrue(profile.has_metrics)
        self.assertTrue(profile.has_summary)
        self.assertTrue(profile.has_links)
        self.assertGreater(profile.word_count, 200)
        self.assertIn("Tel Aviv", profile.locations)
        self.assertIn("Hybrid", profile.work_modes)
        self.assertIn("Remote", profile.work_modes)
        for expected_skill in (
            "Python",
            "FastAPI",
            "PostgreSQL",
            "Apache Kafka",
            "Kubernetes",
            "AWS",
            "LLMs",
            "RAG",
            "Vector Databases",
            "PyTorch",
        ):
            self.assertIn(expected_skill, profile.skills)
        self.assertTrue(any("Backend" in t for t in profile.titles))

    def test_parse_txt_resume_utf8(self) -> None:
        txt_content = (
            "Dana Cohen\n"
            "Staff Software Engineer\n"
            "Tel Aviv, Israel | Remote\n"
            "https://github.com/danacohen\n\n"
            "Summary\n"
            "9+ years of experience building distributed backend services in Python, Go, and Kubernetes.\n"
            "Cut P99 latency by 35% and saved $200K annually.\n"
            "עברית / English bilingual communication.\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            txt_path = Path(tmpdir) / "resume.txt"
            txt_path.write_text(txt_content, encoding="utf-8")

            profile = parse_resume_file(txt_path)
            self.assertEqual(profile.candidate_name, "Dana Cohen")
            self.assertEqual(profile.seniority, "Staff")
            self.assertEqual(profile.years_experience, 9)
            self.assertTrue(profile.has_metrics)
            self.assertTrue(profile.has_summary)
            self.assertTrue(profile.has_links)
            self.assertIn("Python", profile.skills)
            self.assertIn("Go", profile.skills)
            self.assertIn("Kubernetes", profile.skills)
            self.assertIn("עברית", profile.raw_text)

    def test_parse_dynamically_generated_docx_paragraphs_and_table_cells(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            docx_path = Path(tmpdir) / "candidate.docx"
            _create_minimal_docx(
                docx_path,
                paragraphs=[
                    "Yael Levi",
                    "Lead Data Engineer",
                    "Herzliya, Israel | Hybrid",
                    "Profile",
                    "6 years of experience with ETL pipelines and distributed systems. Reduced cost by 40%.",
                    "https://www.linkedin.com/in/yael-levi",
                ],
                table_cells=[
                    "Python, PostgreSQL, Snowflake",
                    "Apache Airflow, k8s, Terraform",
                    "C++, C#, .NET, Node.js",
                ],
            )

            raw_text = read_resume_text(docx_path)
            self.assertIn("Yael Levi", raw_text)
            self.assertIn("Snowflake", raw_text)
            self.assertIn(".NET", raw_text)

            profile = parse_resume_file(docx_path)
            self.assertEqual(profile.candidate_name, "Yael Levi")
            self.assertEqual(profile.seniority, "Lead")
            self.assertEqual(profile.years_experience, 6)
            self.assertTrue(profile.has_metrics)
            self.assertTrue(profile.has_summary)
            self.assertTrue(profile.has_links)
            for skill in (
                "Python",
                "PostgreSQL",
                "Snowflake",
                "Apache Airflow",
                "Kubernetes",
                "Terraform",
                "C++",
                "C#",
                ".NET",
                "Node.js",
            ):
                self.assertIn(skill, profile.skills)

    def test_skill_alias_normalization_and_tricky_tokens(self) -> None:
        alias_expectations = {
            "k8s": "Kubernetes",
            "K8S": "Kubernetes",
            "js": "JavaScript",
            "ts": "TypeScript",
            "postgres": "PostgreSQL",
            "golang": "Go",
            "ml": "Machine Learning",
            "llm": "LLMs",
            "genai": "LLMs",
            "c++": "C++",
            "cpp": "C++",
            "c#": "C#",
            "csharp": "C#",
            ".net": ".NET",
            "dotnet": ".NET",
            "node.js": "Node.js",
            "nodejs": "Node.js",
        }
        for raw, expected in alias_expectations.items():
            self.assertEqual(
                normalize_skill_name(raw),
                expected,
                f"Expected normalize_skill_name({raw!r}) == {expected!r}",
            )

        text = (
            "Core stack: k8s, JS, TS, postgres, golang, ML, LLM, GenAI, "
            "C++, C#, .NET, Node.js, CI/CD."
        )
        extracted = extract_skills_from_text(text)
        for expected in (
            "Kubernetes",
            "JavaScript",
            "TypeScript",
            "PostgreSQL",
            "Go",
            "Machine Learning",
            "LLMs",
            "C++",
            "C#",
            ".NET",
            "Node.js",
            "CI/CD",
        ):
            self.assertIn(expected, extracted, f"Expected {expected!r} in {extracted!r}")

        # Ensure lowercase English word "go" does not falsely trigger Go language
        no_false_positive = extract_skills_from_text("We go to great lengths to ship reliable software.")
        self.assertNotIn("Go", no_false_positive)

    def test_discover_latest_resume_ignores_readme_and_picks_newest(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            readme = root / "README.md"
            older = root / "older_resume.md"
            newer = root / "newer_resume.txt"
            ignored = root / "notes.csv"

            older.write_text("# Old Candidate\nPython", encoding="utf-8")
            newer.write_text("New Candidate\nPython", encoding="utf-8")
            readme.write_text("# Resumes Folder\nDrop your resume here.", encoding="utf-8")
            ignored.write_text("col1,col2\n1,2", encoding="utf-8")

            # Make README.md the newest file on disk to prove it is still ignored,
            # and newer_resume.txt newer than older_resume.md.
            os.utime(older, (1_700_000_000, 1_700_000_000))
            os.utime(newer, (1_700_005_000, 1_700_005_000))
            os.utime(readme, (1_700_010_000, 1_700_010_000))

            discovered = discover_latest_resume(root)
            self.assertIsNotNone(discovered)
            self.assertEqual(discovered.name, "newer_resume.txt")

    def test_discover_latest_resume_returns_none_when_only_readme(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "README.md").write_text("# Readme only", encoding="utf-8")
            self.assertIsNone(discover_latest_resume(root))

    def test_seniority_years_metrics_summary_links_detection(self) -> None:
        minimal_text = (
            "Avi Mizrahi\n"
            "Backend Engineer\n"
            "Worked at Acme Corp (2021 - 2025)\n"
            "Built Python services and PostgreSQL databases.\n"
        )
        profile = parse_resume_text(minimal_text)
        self.assertEqual(profile.candidate_name, "Avi Mizrahi")
        self.assertEqual(profile.years_experience, 4)
        self.assertEqual(profile.seniority, "Mid")
        self.assertFalse(profile.has_metrics)
        self.assertFalse(profile.has_summary)
        self.assertFalse(profile.has_links)

        principal_text = (
            "Tamar Shapira\n"
            "Principal Platform Architect\n"
            "https://github.com/tamar\n"
            "## Executive Summary\n"
            "12+ years of hands-on experience. Delivered 99.99% uptime and 3.5x throughput.\n"
        )
        p_profile = parse_resume_text(principal_text)
        self.assertEqual(p_profile.seniority, "Principal")
        self.assertEqual(p_profile.years_experience, 12)
        self.assertTrue(p_profile.has_metrics)
        self.assertTrue(p_profile.has_summary)
        self.assertTrue(p_profile.has_links)

    def test_missing_pypdf_dependency_gives_clean_actionable_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_pdf = Path(tmpdir) / "cv.pdf"
            fake_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

            with patch.dict(sys.modules, {"pypdf": None}):
                with self.assertRaises(RuntimeError) as ctx:
                    read_resume_text(fake_pdf)

            msg = str(ctx.exception)
            self.assertIn("pypdf", msg)
            self.assertIn("pip install pypdf", msg)
            self.assertIn(".docx", msg)

    def test_discover_ignores_cover_letters_and_name_skips_salutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cv = root / "candidate_cv.txt"
            cover = root / "cover letter - AITAN.docx"
            cv.write_text("Dana Levi\nSenior Software Engineer\nPython, React", encoding="utf-8")
            cover.write_text("Dear AITAN Hiring Team,\nI am excited to apply.", encoding="utf-8")
            os.utime(cv, (1_700_000_000, 1_700_000_000))
            os.utime(cover, (1_700_010_000, 1_700_010_000))

            discovered = discover_latest_resume(root)
            self.assertIsNotNone(discovered)
            self.assertEqual(discovered.name, "candidate_cv.txt")

        profile = parse_resume_text("Dear AITAN Hiring Team,\nDana Levi\nSenior Python Engineer\n")
        self.assertEqual(profile.candidate_name, "Dana Levi")


if __name__ == "__main__":
    unittest.main()
