"""Tests for job_finder.companies_registrar."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from job_finder.companies_registrar import (
    ADDED_COLUMNS,
    COL_CITY,
    COL_DESCRIPTION,
    COL_NAME_EN,
    COL_NAME_HE,
    COL_NUMBER,
    COL_PURPOSE,
    COL_STATUS,
    COL_VIOLATING,
    DEFAULT_CSV_URL,
    classify_hightech_company,
    discover_companies_csv_url,
    filter_hightech_companies,
)


class _FakeURLResponse:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeURLResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None


class TestCompaniesRegistrar(unittest.TestCase):
    """Tests for data.gov.il discovery, bilingual High-Tech classification, and CSV filtering."""

    def test_positive_hightech_classification_across_categories(self) -> None:
        cases = [
            (
                {COL_NAME_HE: "נויהטק בע~מ", COL_NAME_EN: "NOYATEC LTD", COL_DESCRIPTION: "פיתוח מערכות ופתרונות תוכנה"},
                "high",
                "Software & SaaS",
            ),
            (
                {COL_NAME_HE: "אלפא בינה בע~מ", COL_NAME_EN: "ALPHA AI LABS LTD", COL_DESCRIPTION: "למידת מכונה"},
                "high",
                "AI, Data & Analytics",
            ),
            (
                {COL_NAME_HE: "אן סי אס סייבר בע~מ", COL_NAME_EN: "NCS CYBER LTD", COL_DESCRIPTION: "CYBER PROTECTION"},
                "high",
                "Cybersecurity",
            ),
            (
                {COL_NAME_HE: "ענן בע~מ", COL_NAME_EN: "CLOUDSYS LTD", COL_DESCRIPTION: "שירותי ענן וירטואליזציה"},
                "high",
                "Cloud, Infra & Telecom",
            ),
            (
                {COL_NAME_HE: "שבבים פלוס בע~מ", COL_NAME_EN: "CHIPCO LTD", COL_DESCRIPTION: "פיתוח שבבים ו-ASIC"},
                "high",
                "Hardware, Semiconductors & DeepTech",
            ),
            (
                {COL_NAME_HE: "פינטק ישראלי בע~מ", COL_NAME_EN: "ISRAFINT LTD", COL_DESCRIPTION: ""},
                "high",
                "FinTech, Digital & Gaming",
            ),
            (
                {COL_NAME_HE: "בריאות דיגיטלית בע~מ", COL_NAME_EN: "MEDCORE LTD", COL_DESCRIPTION: "מכשור רפואי"},
                "high",
                "BioTech, MedTech & Digital Health",
            ),
            (
                {COL_NAME_HE: "כפר הייטק בע~מ", COL_NAME_EN: "KFAR HI-TECH LTD", COL_DESCRIPTION: ""},
                "high",
                "High-Tech & R&D General",
            ),
            (
                {COL_NAME_HE: "פלטפורמות וטכנולוגיות בע~מ", COL_NAME_EN: "APEX TECHNOLOGIES LTD", COL_DESCRIPTION: ""},
                "medium",
                "High-Tech & R&D General",
            ),
        ]
        for row, expected_conf, expected_cat in cases:
            with self.subTest(name=row[COL_NAME_EN]):
                is_ht, conf, cats, kws = classify_hightech_company(row)
                self.assertTrue(is_ht)
                self.assertEqual(conf, expected_conf)
                self.assertIn(expected_cat, cats)
                self.assertGreater(len(kws), 0)

    def test_false_positive_rejection(self) -> None:
        non_tech_rows = [
            {COL_NAME_HE: "אולימפיה אוטו בע~מ", COL_NAME_EN: "", COL_PURPOSE: "לעסוק בכל עיסוק חוקי"},
            {COL_NAME_HE: "דוד שיפוצים וטכנולוגיות בניה בע~מ", COL_NAME_EN: "DAVID RENOVATIONS TECH LTD", COL_DESCRIPTION: ""},
            {COL_NAME_HE: "הייר סטודיו בע~מ", COL_NAME_EN: "HAIR STUDIO LTD", COL_DESCRIPTION: ""},
            {COL_NAME_HE: "דיסקוטק תל אביב בע~מ", COL_NAME_EN: "TEL AVIV CLUB LTD", COL_DESCRIPTION: ""},
            {COL_NAME_HE: "מיזוג אוויר וטכנולוגיות בע~מ", COL_NAME_EN: "AC TECHNOLOGIES LTD", COL_DESCRIPTION: ""},
        ]
        for row in non_tech_rows:
            with self.subTest(name=row[COL_NAME_HE]):
                is_ht, conf, cats, kws = classify_hightech_company(row)
                self.assertFalse(is_ht, f"Unexpected match for {row}: {conf} {cats} {kws}")
                self.assertEqual(conf, "none")

    def test_filter_csv_active_violating_confidence_and_utf8_bom(self) -> None:
        headers = [
            COL_NUMBER,
            COL_NAME_HE,
            COL_NAME_EN,
            COL_STATUS,
            COL_DESCRIPTION,
            COL_PURPOSE,
            COL_VIOLATING,
            COL_CITY,
        ]
        rows = [
            {
                COL_NUMBER: "510000001",
                COL_NAME_HE: "אלפא סייבר בע~מ",
                COL_NAME_EN: "ALPHA CYBER LTD",
                COL_STATUS: "פעילה",
                COL_DESCRIPTION: "הגנת סייבר ואבטחת מידע",
                COL_PURPOSE: "לעסוק בכל עיסוק חוקי",
                COL_VIOLATING: "",
                COL_CITY: "תל אביב - יפו",
            },
            {
                COL_NUMBER: "510000002",
                COL_NAME_HE: "בטא טכנולוגיות בע~מ",
                COL_NAME_EN: "BETA TECHNOLOGIES LTD",
                COL_STATUS: "פעילה",
                COL_DESCRIPTION: "",
                COL_PURPOSE: "לעסוק בכל עיסוק חוקי",
                COL_VIOLATING: "מפרה",
                COL_CITY: "הרצליה",
            },
            {
                COL_NUMBER: "510000003",
                COL_NAME_HE: "גמא תוכנה בע~מ",
                COL_NAME_EN: "GAMMA SOFTWARE LTD",
                COL_STATUS: "מחוסלת מרצון",
                COL_DESCRIPTION: "פיתוח תוכנה",
                COL_PURPOSE: "",
                COL_VIOLATING: "",
                COL_CITY: "חיפה",
            },
            {
                COL_NUMBER: "510000004",
                COL_NAME_HE: "אולימפיה אוטו בע~מ",
                COL_NAME_EN: "",
                COL_STATUS: "פעילה",
                COL_DESCRIPTION: "",
                COL_PURPOSE: "לעסוק בכל עיסוק חוקי",
                COL_VIOLATING: "",
                COL_CITY: "תל אביב - יפו",
            },
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            in_csv = tmp / "full.csv"
            out_med = tmp / "ht_med.csv"
            out_strict = tmp / "ht_strict.csv"
            summary_path = tmp / "summary.json"

            with in_csv.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=headers)
                writer.writeheader()
                writer.writerows(rows)

            summary_med = filter_hightech_companies(
                input_csv=in_csv,
                output_csv=out_med,
                summary_json=summary_path,
                active_only=True,
                exclude_violating=False,
                min_confidence="medium",
            )
            self.assertEqual(summary_med["stats"]["total_rows"], 4)
            self.assertEqual(summary_med["stats"]["active_rows"], 3)
            self.assertEqual(summary_med["stats"]["matched_total"], 2)
            self.assertEqual(summary_med["stats"]["high_confidence"], 1)
            self.assertEqual(summary_med["stats"]["medium_confidence"], 1)

            # Verify UTF-8 BOM for Excel & added columns
            raw_bytes = out_med.read_bytes()
            self.assertTrue(raw_bytes.startswith(b"\xef\xbb\xbf"))
            parsed_rows = list(csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig"))))
            self.assertEqual(len(parsed_rows), 2)
            for col in ADDED_COLUMNS:
                self.assertIn(col, parsed_rows[0])

            # Strict: high confidence + exclude violating
            summary_strict = filter_hightech_companies(
                input_csv=in_csv,
                output_csv=out_strict,
                summary_json=None,
                active_only=True,
                exclude_violating=True,
                min_confidence="high",
            )
            self.assertEqual(summary_strict["stats"]["matched_total"], 1)
            self.assertEqual(summary_strict["stats"]["skipped_violating"], 1)

            # Summary JSON persisted cleanly
            loaded_summary = json.loads(summary_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded_summary["stats"]["matched_total"], 2)

    def test_discover_companies_csv_url_and_fallback(self) -> None:
        mock_payload = {
            "result": {
                "resources": [
                    {"format": "PDF", "url": "https://data.gov.il/guide.pdf"},
                    {"format": "CSV", "url": "https://data.gov.il/latest/companies.csv"},
                ]
            }
        }
        with patch("urllib.request.urlopen", return_value=_FakeURLResponse(mock_payload)):
            self.assertEqual(discover_companies_csv_url(), "https://data.gov.il/latest/companies.csv")

        with patch("urllib.request.urlopen", side_effect=OSError("network down")):
            self.assertEqual(discover_companies_csv_url(), DEFAULT_CSV_URL)


if __name__ == "__main__":
    unittest.main()
