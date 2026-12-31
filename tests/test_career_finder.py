"""Offline unit tests for job_finder.career_finder."""

from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_finder.career_finder import (
    CAREER_URL_COLUMN,
    COL_CONFIDENCE,
    COL_LAST_REPORT_YEAR,
    COL_NAME_EN,
    COL_NAME_HE,
    COL_NUMBER,
    COL_VIOLATING,
    BrandCandidate,
    CareerLookupResult,
    _ats_root_career_url,
    _dns_resolves,
    _parse_html,
    clean_url,
    discover_career_url_from_website,
    enrich_ica_careers,
    extract_career_links,
    generate_brand_candidates,
    is_high_signal_row,
    is_parked_or_error_page,
    probe_ats_boards,
    verify_homepage_matches_company,
)


class TestCareerFinder(unittest.TestCase):
    """Tests for filtering, slug generation, verification, link extraction, ATS probes, and CSV roundtrip."""

    def test_high_signal_row_filter(self) -> None:
        good = {
            COL_CONFIDENCE: "high",
            COL_VIOLATING: "",
            COL_LAST_REPORT_YEAR: "2025",
        }
        self.assertTrue(is_high_signal_row(good, min_report_year=2024))

        medium = dict(good, **{COL_CONFIDENCE: "medium"})
        self.assertFalse(is_high_signal_row(medium, min_report_year=2024))

        violating = dict(good, **{COL_VIOLATING: "מפרה"})
        self.assertFalse(is_high_signal_row(violating, min_report_year=2024))
        self.assertTrue(is_high_signal_row(violating, min_report_year=2024, include_violating=True))

        old_report = dict(good, **{COL_LAST_REPORT_YEAR: "2020"})
        self.assertFalse(is_high_signal_row(old_report, min_report_year=2024))

        missing_report = dict(good, **{COL_LAST_REPORT_YEAR: ""})
        self.assertFalse(is_high_signal_row(missing_report, min_report_year=2024))

    def test_slug_generation_and_blocklist(self) -> None:
        wix = generate_brand_candidates("WIX.COM LTD.")
        self.assertTrue(wix)
        self.assertEqual(wix[0].embedded_domain, "wix.com")
        self.assertEqual(wix[0].slug, "wix")

        logon = generate_brand_candidates("LOG-ON SOFTWARE LTD.")
        slugs = [c.slug for c in logon]
        self.assertIn("log-on", slugs)
        self.assertIn("logon", slugs)

        shf = generate_brand_candidates("ACME CYBER TECHNOLOGIES (2015) LTD.")
        self.assertTrue(shf)
        self.assertEqual(shf[0].slug, "acmecybertechnologies")
        self.assertFalse(shf[0].is_shortened)
        self.assertTrue(any(c.slug == "acme" and c.is_shortened for c in shf))

        # Generic / short words must be blocked
        self.assertEqual(generate_brand_candidates("TECH LTD."), [])
        self.assertEqual(generate_brand_candidates("AI LABS LTD."), [])
        self.assertEqual(generate_brand_candidates("DATA SYSTEMS LTD"), [])
        self.assertEqual(generate_brand_candidates("AB LTD"), [])

        # Overly long DNS labels (>60/63 chars) must be skipped safely
        very_long_name = ("HYPERIONQUANTUMSYNTHESIS" * 4) + " LTD"
        self.assertEqual(generate_brand_candidates(very_long_name), [])
        self.assertFalse(_dns_resolves("a" * 70 + ".com"))

    def test_parked_page_detection_and_homepage_verification(self) -> None:
        self.assertTrue(is_parked_or_error_page("Domain is for sale | GoDaddy", "Buy this domain now"))
        self.assertTrue(is_parked_or_error_page("Just a moment...", "Cloudflare verification"))
        self.assertTrue(is_parked_or_error_page("404 Not Found", "The page does not exist"))
        self.assertFalse(is_parked_or_error_page("Yael Group - IT & Software", "Enterprise solutions in Tel Aviv"))

        parked_page = _parse_html(
            "<html><title>Buy this domain - HugeDomains</title><body>For sale</body></html>",
            "https://example.com",
            200,
        )
        self.assertFalse(
            verify_homepage_matches_company(parked_page, "EXAMPLE SOFTWARE LTD", "אקסמפל", "example", True, "example.com")
        )

        # Shortened slug on unrelated US site (no Israel signal, no full phrase) -> reject
        unrelated = _parse_html(
            "<html><title>River Bakery</title><body>Fresh artisan bread in Portland Oregon.</body></html>",
            "https://river.com",
            200,
        )
        self.assertFalse(
            verify_homepage_matches_company(unrelated, "RIVER CYBER TECHNOLOGIES LTD", "ריבר סייבר", "river", True, "river.com")
        )

        # Shortened slug with Israel signal + brand in title -> accept
        il_match = _parse_html(
            "<html><title>River Security</title><body>Cybersecurity platform built in Tel Aviv, Israel.</body></html>",
            "https://river.com",
            200,
        )
        self.assertTrue(
            verify_homepage_matches_company(il_match, "RIVER CYBER TECHNOLOGIES LTD", "ריבר סייבר", "river", True, "river.com")
        )

        # Full brand slug matching title -> accept
        full_match = _parse_html(
            "<html><title>KoolTech Systems</title><body>Modern SaaS platform for teams.</body></html>",
            "https://kooltechsystems.com",
            200,
        )
        self.assertTrue(
            verify_homepage_matches_company(
                full_match, "KOOLTECH SYSTEMS LTD", "קולטק", "kooltechsystems", False, "kooltechsystems.com"
            )
        )

        # Parked placeholder pages (cPanel / domain-only title) -> reject
        self.assertTrue(
            is_parked_or_error_page("yael.co.il", "Welcome to the home of yael.co.il", "https://yael.co.il")
        )
        self.assertTrue(
            is_parked_or_error_page("www.example.com", "This domain is registered.", "https://www.example.com")
        )

        # Cross-domain redirect to unrelated product page -> reject
        redirect_mismatch = _parse_html(
            "<html><title>CostPerform Solutions</title><body>Technology business management software.</body></html>",
            "https://www.costperform.com/solutions/technology-business-management/",
            200,
        )
        self.assertFalse(
            verify_homepage_matches_company(
                redirect_mismatch, "TBM SOFTWARE LTD.", "טי.בי.אם", "tbmsoftware", False, "tbmsoftware.com"
            )
        )

        # Domain marketplace (atom.com / squadhelp) -> reject
        self.assertTrue(
            is_parked_or_error_page("Careers at Atom", "Join our team", "https://careers.atom.com")
        )
        self.assertTrue(
            is_parked_or_error_page("Buy premium domain", "Available on Squadhelp", "https://example.com")
        )

        # Substring 'il-' in 'email-address' / 'detail-view' must NOT trigger Israel signal
        email_page = _parse_html(
            "<html><title>Quaxo Labs</title><body>Contact our email-address for detail-view info.</body></html>",
            "https://quaxo.com",
            200,
        )
        self.assertFalse(
            verify_homepage_matches_company(
                email_page, "QUAXO SOFTWARE LTD", "קוואקסו", "quaxo", True, "quaxo.com"
            )
        )

    def test_career_probe_rejects_about_us_redirect_and_generic_ats(self) -> None:
        def fake_fetch(url: str, timeout: int = 6):
            if url == "https://acme.io/careers":
                return 200, "https://acme.io/about-us", "<html><title>About Us</title><body>Our careers and team</body></html>"
            return 404, url, ""

        hp = _parse_html("<html><title>Acme</title><body>Home</body></html>", "https://acme.io/", 200)
        with patch("job_finder.career_finder._fetch_html", side_effect=fake_fetch):
            with patch("job_finder.career_finder._dns_resolves", return_value=False):
                cu, _site, _src = discover_career_url_from_website("https://acme.io/", homepage_page=hp)
        self.assertEqual(cu, "")

        # Shortened generic ATS slugs ('secure', 'unique') must be blocked
        called_urls: list[str] = []

        def track_json(url: str, timeout: int = 6):
            called_urls.append(url)
            return 200, {"name": "Secure Inc", "jobs": [{"id": 1}]}

        with patch("job_finder.career_finder._fetch_json", side_effect=track_json):
            u1, s1 = probe_ats_boards(
                [BrandCandidate(slug="secure", is_shortened=True), BrandCandidate(slug="unique", is_shortened=True)],
                "SECURE SYSTEMS LTD",
                "סקיור",
            )
        self.assertEqual((u1, s1), ("", ""))
        self.assertEqual(called_urls, [])

    def test_extract_career_link_prioritizes_ats_and_careers_path(self) -> None:
        html = """
        <html><body>
          <a href="/privacy">Privacy Policy</a>
          <a href="https://twitter.com/acme">Twitter</a>
          <a href="https://www.linkedin.com/company/acme">LinkedIn</a>
          <a href="/careers?utm_source=nav&fbclid=123">Careers</a>
          <a href="https://www.comeet.com/jobs/acme/AB.123">Open Roles</a>
          <a href="/he/jobs">דרושים</a>
        </body></html>
        """
        page = _parse_html(html, "https://acme.io/", 200)
        links = extract_career_links(page)
        self.assertGreaterEqual(len(links), 3)
        # ATS link must rank first
        self.assertEqual(links[0][0], 100)
        self.assertEqual(links[0][1], "https://www.comeet.com/jobs/acme/AB.123")
        urls = [u for _, u in links]
        self.assertIn("https://acme.io/careers", urls)
        self.assertIn("https://acme.io/he/jobs", urls)
        self.assertFalse(any("twitter.com" in u or "privacy" in u or "linkedin.com" in u for u in urls))

        # ATS root stripping helper
        self.assertEqual(
            _ats_root_career_url("https://www.comeet.com/jobs/rylo/D8.007/exec-assistant/93.575"),
            "https://www.comeet.com/jobs/rylo/D8.007",
        )
        self.assertEqual(
            _ats_root_career_url("https://boards.greenhouse.io/appsflyer/jobs/123456?gh_src=abc"),
            "https://job-boards.greenhouse.io/appsflyer",
        )
        self.assertEqual(
            _ats_root_career_url("https://www.linkedin.com/jobs/view/123456"),
            "",
        )
        self.assertEqual(clean_url("https://acme.io/careers?utm_source=x&lang=en"), "https://acme.io/careers?lang=en")

    def test_ats_board_probes_validate_company_name(self) -> None:
        cands = [BrandCandidate(slug="zortech", is_shortened=False)]

        def fake_fetch_json(url: str, timeout: int = 6):
            if url == "https://boards-api.greenhouse.io/v1/boards/zortech":
                return 200, {"name": "ZorTech Labs"}
            if url == "https://boards-api.greenhouse.io/v1/boards/zortech/jobs":
                return 200, {"jobs": [{"id": 1, "title": "Backend Engineer"}]}
            return 404, None

        with patch("job_finder.career_finder._fetch_json", side_effect=fake_fetch_json):
            url, src = probe_ats_boards(cands, "ZORTECH SOFTWARE LTD", "זורטק")
        self.assertEqual(url, "https://job-boards.greenhouse.io/zortech")
        self.assertEqual(src, "ats_greenhouse")

        # Mismatched board name must be rejected
        def fake_mismatch(url: str, timeout: int = 6):
            if url == "https://boards-api.greenhouse.io/v1/boards/zortech":
                return 200, {"name": "Completely Unrelated Bakery"}
            return 404, None

        with patch("job_finder.career_finder._fetch_json", side_effect=fake_mismatch):
            url2, src2 = probe_ats_boards(cands, "ZORTECH SOFTWARE LTD", "זורטק")
        self.assertEqual((url2, src2), ("", ""))

    def test_csv_roundtrip_preserves_bom_empty_column_and_idempotency(self) -> None:
        # Exact 33-column structure with blank header '' at index 29
        header_33 = [
            COL_NUMBER, COL_NAME_HE, COL_NAME_EN, "col3", "col4", "col5", "col6", "col7",
            "col8", "col9", COL_VIOLATING, COL_LAST_REPORT_YEAR, "col12", "col13", "col14",
            "col15", "col16", "col17", "col18", "col19", "col20", "col21", "col22", "col23",
            "col24", "col25", "col26", "col27", "col28", "", COL_CONFIDENCE, "hightech_categories",
            "hightech_matched_keywords",
        ]
        self.assertEqual(len(header_33), 33)
        self.assertEqual(header_33[29], "")

        def make_row(num: str, he: str, en: str, viol: str, yr: str, conf: str) -> list[str]:
            r = [""] * 33
            r[0] = num
            r[1] = he
            r[2] = en
            r[10] = viol
            r[11] = yr
            r[30] = conf
            r[31] = "Software & SaaS"
            return r

        rows = [
            make_row("510000001", "חברה א בע~מ", "ALPHA SOFT LTD", "", "2025", "high"),
            make_row("510000002", "חברה ב בע~מ", "BETA TECH LTD", "", "2025", "medium"),
            make_row("510000003", "חברה ג בע~מ", "GAMMA AI LTD", "מפרה", "2025", "high"),
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            csv_path = tmp / "ica_hightech_companies.csv"
            cache_path = tmp / "cache.jsonl"
            summary_path = tmp / "summary.json"
            wd_cache = tmp / "wd.json"
            wd_cache.write_text(
                json.dumps({"by_en_key": {}, "by_he_key": {}, "by_cik": {}, "stats": {}}),
                encoding="utf-8",
            )

            with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(header_33)
                w.writerows(rows)

            call_count = 0

            def fake_resolve(num: str, he: str, en: str, *, local_indexes, wikidata_index):
                nonlocal call_count
                call_count += 1
                return CareerLookupResult(
                    company_number=num,
                    name_he=he,
                    name_en=en,
                    career_page_url="https://alphasoft.io/careers",
                    company_website="https://alphasoft.io/",
                    source="domain_homepage_link",
                    confidence="high",
                    checked_at="2026-12-24T00:00:00+00:00",
                )

            with patch("job_finder.career_finder.resolve_company_career_page", side_effect=fake_resolve):
                summary1 = enrich_ica_careers(
                    csv_path=csv_path,
                    cache_path=cache_path,
                    summary_json=summary_path,
                    wikidata_cache_path=wd_cache,
                    intl_csv_path=tmp / "missing.csv",
                    goozali_jobs_path=tmp / "missing_gz.json",
                    linkedin_jobs_path=tmp / "missing_li.json",
                    workers=2,
                )

            self.assertEqual(call_count, 1)
            self.assertEqual(summary1["target_subset_size"], 1)
            self.assertEqual(summary1["career_urls_found"], 1)

            # Verify UTF-8-SIG BOM & 34 columns with '' at index 29
            self.assertTrue(csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))
            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                r = csv.reader(f)
                out_header = next(r)
                out_rows = list(r)
            self.assertEqual(len(out_header), 34)
            self.assertEqual(out_header[29], "")
            self.assertEqual(out_header[33], CAREER_URL_COLUMN)
            self.assertEqual(len(out_rows), 3)
            self.assertTrue(all(len(row) == 34 for row in out_rows))
            self.assertEqual(out_rows[0][33], "https://alphasoft.io/careers")
            self.assertEqual(out_rows[1][33], "")
            self.assertEqual(out_rows[2][33], "")

            # Re-run must resume from cache (0 new calls) and NOT duplicate column
            with patch("job_finder.career_finder.resolve_company_career_page", side_effect=fake_resolve):
                summary2 = enrich_ica_careers(
                    csv_path=csv_path,
                    cache_path=cache_path,
                    summary_json=summary_path,
                    wikidata_cache_path=wd_cache,
                    intl_csv_path=tmp / "missing.csv",
                    goozali_jobs_path=tmp / "missing_gz.json",
                    linkedin_jobs_path=tmp / "missing_li.json",
                    workers=2,
                )
            self.assertEqual(call_count, 1)
            self.assertEqual(summary2["career_urls_found"], 1)
            with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                out_header2 = next(csv.reader(f))
            self.assertEqual(len(out_header2), 34)
            self.assertEqual(out_header2[33], CAREER_URL_COLUMN)


if __name__ == "__main__":
    unittest.main()
