"""Tests for job_finder.international_companies."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from job_finder.international_companies import (
    OUTPUT_COLUMNS,
    build_international_hightech_dataset,
    classify_public_tech,
    clean_security_name,
    infer_country_from_location,
    is_excluded_security,
    merge_international_companies,
    process_public_tech_rows,
    process_yc_rows,
)


class TestInternationalCompanies(unittest.TestCase):
    """Tests for public US exchange + YC normalization, dedup, and Israel cross-reference."""

    def test_security_name_cleaning_and_exclusion(self) -> None:
        self.assertEqual(clean_security_name("Apple Inc. Common Stock"), "Apple Inc.")
        self.assertEqual(clean_security_name("Alphabet Inc. Class A Common Stock"), "Alphabet Inc.")
        self.assertEqual(clean_security_name("Monday.com Ltd. Ordinary Shares"), "Monday.com Ltd.")
        self.assertTrue(is_excluded_security("Acme Acquisition Corp. Units"))
        self.assertTrue(is_excluded_security("Foo Tech Warrants"))
        self.assertTrue(is_excluded_security("Bar Corp. Series A Preferred Stock"))
        self.assertFalse(is_excluded_security("NVIDIA Corporation Common Stock"))

    def test_public_tech_classification(self) -> None:
        self.assertEqual(classify_public_tech({"symbol": "MSFT", "sector": "Technology", "industry": "Computer Software: Prepackaged Software"}), (True, "Core Technology & Software"))
        self.assertEqual(classify_public_tech({"symbol": "NVDA", "sector": "Technology", "industry": "Semiconductors"}), (True, "Semiconductors & Hardware"))
        self.assertEqual(classify_public_tech({"symbol": "CSCO", "sector": "Telecommunications", "industry": "Telecommunications Equipment"}), (True, "Telecommunications & Networking"))
        self.assertEqual(classify_public_tech({"symbol": "ISRG", "sector": "Health Care", "industry": "Medical/Dental Instruments"}), (True, "MedTech & Biotech"))
        self.assertEqual(classify_public_tech({"symbol": "AMZN", "sector": "Consumer Discretionary", "industry": "Catalog/Specialty Distribution"}), (True, "Digital Platforms & FinTech"))
        self.assertEqual(classify_public_tech({"symbol": "JPM", "sector": "Finance", "industry": "Major Banks"}), (False, ""))
        self.assertEqual(classify_public_tech({"symbol": "MCD", "sector": "Consumer Discretionary", "industry": "Restaurants"}), (False, ""))
        self.assertFalse(classify_public_tech({"symbol": "PFE", "sector": "Health Care", "industry": "Biotechnology: Pharmaceutical Preparations"}, include_biopharma=False)[0])
        self.assertTrue(classify_public_tech({"symbol": "PFE", "sector": "Health Care", "industry": "Biotechnology: Pharmaceutical Preparations"}, include_biopharma=True)[0])

    def test_cik_deduplication_keeps_higher_market_cap(self) -> None:
        rows = [
            {"symbol": "GOOG", "name": "Alphabet Inc. Class C Capital Stock", "sector": "Technology", "industry": "Computer Software: Programming Data Processing", "marketCap": "2000000000", "country": "United States", "ipoyear": "2004", "url": "/market-activity/stocks/goog"},
            {"symbol": "GOOGL", "name": "Alphabet Inc. Class A Common Stock", "sector": "Technology", "industry": "Computer Software: Programming Data Processing", "marketCap": "2100000000", "country": "United States", "ipoyear": "2004", "url": "/market-activity/stocks/googl"},
        ]
        sec_map = {
            "GOOG": {"cik": "0001652044", "name": "Alphabet Inc.", "exchange": "Nasdaq"},
            "GOOGL": {"cik": "0001652044", "name": "Alphabet Inc.", "exchange": "Nasdaq"},
        }
        deduped = process_public_tech_rows(rows, sec_map=sec_map)
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]["ticker"], "GOOGL")
        self.assertEqual(deduped[0]["cik"], "0001652044")
        self.assertIn("0001652044", deduped[0]["sec_edgar_url"])

    def test_infer_country_from_yc_location(self) -> None:
        self.assertEqual(infer_country_from_location("San Francisco, CA"), "United States")
        self.assertEqual(infer_country_from_location("Tel Aviv, Israel; New York, NY"), "Israel")
        self.assertEqual(infer_country_from_location("London, United Kingdom"), "United Kingdom")
        self.assertEqual(infer_country_from_location("", ["United States of America"]), "United States")

    def test_merge_and_israel_cross_reference_end_to_end(self) -> None:
        pub = process_public_tech_rows(
            [
                {"symbol": "ABNB", "name": "Airbnb, Inc. Class A Common Stock", "sector": "Consumer Discretionary", "industry": "Diversified Commercial Services", "marketCap": "80000000000", "country": "United States", "ipoyear": "2020"},
                {"symbol": "NVDA", "name": "NVIDIA Corporation Common Stock", "sector": "Technology", "industry": "Semiconductors", "marketCap": "3000000000000", "country": "United States", "ipoyear": "1999"},
            ]
        )
        yc = process_yc_rows(
            [
                {"name": "Airbnb", "status": "Public", "all_locations": "San Francisco, CA", "industry": "Consumer", "subindustry": "Travel", "tags": ["Marketplace"], "team_size": 6800, "isHiring": True, "batch": "W09", "website": "https://www.airbnb.com", "one_liner": "Book unique homes."},
                {"name": "Acme Robotics", "status": "Active", "all_locations": "Austin, TX", "industry": "Industrials", "subindustry": "Robotics", "tags": ["Robotics", "AI"], "team_size": 40, "isHiring": True, "batch": "S24", "website": "https://acmerobotics.example", "one_liner": "Autonomous warehouse bots."},
                {"name": "Dead Startup", "status": "Inactive", "all_locations": "SF, CA"},
            ]
        )
        merged = merge_international_companies(pub, yc)
        self.assertEqual(len(merged), 3)
        by_ticker_or_name = {(r["ticker"] or r["company_name"]): r for r in merged}
        self.assertEqual(by_ticker_or_name["ABNB"]["source"], "both")
        self.assertEqual(by_ticker_or_name["ABNB"]["website"], "https://www.airbnb.com")
        self.assertEqual(by_ticker_or_name["ABNB"]["is_hiring"], "yes")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            israel_csv = tmp / "ica.csv"
            out_csv = tmp / "intl.csv"
            summary_json = tmp / "intl_summary.json"

            with israel_csv.open("w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.DictWriter(fh, fieldnames=["מספר חברה", "שם חברה", "שם באנגלית", "סוג תאגיד", "סטטוס חברה", "שם עיר"])
                writer.writeheader()
                writer.writerow({"מספר חברה": "511234567", "שם חברה": "אנבידיה ישראל", "שם באנגלית": "NVIDIA ISRAEL LTD", "סוג תאגיד": "ישראלית חברה פרטית", "סטטוס חברה": "פעילה", "שם עיר": "יקנעם עילית"})
                writer.writerow({"מספר חברה": "519999999", "שם חברה": "טק בע~מ", "שם באנגלית": "TECH LTD", "סוג תאגיד": "ישראלית חברה פרטית", "סטטוס חברה": "פעילה", "שם עיר": "תל אביב - יפו"})

            summary = build_international_hightech_dataset(
                output_csv=out_csv,
                summary_json=summary_json,
                israel_csv=israel_csv,
                public_rows_override=pub,
                yc_rows_override=yc,
            )
            self.assertEqual(summary["stats"]["total_companies"], 3)
            self.assertEqual(summary["stats"]["with_israel_entity"], 1)

            raw = out_csv.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            rows = list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
            self.assertEqual(list(rows[0].keys()), OUTPUT_COLUMNS)
            self.assertEqual(rows[0]["ticker"], "NVDA")
            self.assertEqual(rows[0]["has_israel_entity"], "yes")

            loaded = json.loads(summary_json.read_text(encoding="utf-8"))
            self.assertEqual(loaded["stats"]["with_israel_entity"], 1)


if __name__ == "__main__":
    unittest.main()
