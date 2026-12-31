#!/usr/bin/env python3
"""Standalone script to scrape open positions from enriched company career pages."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from job_finder.career_scraper import (  # noqa: E402
    DEFAULT_CAREER_JOBS_PATH,
    DEFAULT_CAREER_JOBS_SUMMARY_PATH,
    print_career_jobs_summary,
    scrape_all_career_pages,
)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Scrape open positions from enriched company career URLs into data/career_page_jobs.json."
    )
    parser.add_argument("--csv", default=None, help="Explicit enriched CSV path (auto-discovers best local file if omitted).")
    parser.add_argument("--out", default=str(DEFAULT_CAREER_JOBS_PATH), help="Output jobs JSON path.")
    parser.add_argument("--summary-json", default=str(DEFAULT_CAREER_JOBS_SUMMARY_PATH), help="Summary JSON path.")
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--max-per-company", type=int, default=50)
    parser.add_argument("--global-all", action="store_true", help="Do not filter large global boards to Israel/Remote.")
    args = parser.parse_args(argv)

    summary = scrape_all_career_pages(
        csv_path=args.csv,
        output_json=args.out,
        summary_json=args.summary_json,
        workers=args.workers,
        limit=args.limit,
        max_per_company=args.max_per_company,
        israel_only=not args.global_all,
    )
    print_career_jobs_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
