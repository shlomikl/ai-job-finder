#!/usr/bin/env python3
"""Standalone script to enrich data/ica_hightech_companies.csv with career page URLs."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running directly via `python scripts/enrich_ica_careers.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from job_finder.career_finder import (  # noqa: E402
    DEFAULT_CAREERS_CACHE_PATH,
    DEFAULT_CAREERS_SUMMARY_PATH,
    DEFAULT_ICA_CSV_PATH,
    enrich_ica_careers,
    print_careers_summary,
)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Discover career page URLs for Israeli High-Tech companies via free public sources."
    )
    parser.add_argument("--csv", default=str(DEFAULT_ICA_CSV_PATH), help="Target ICA High-Tech CSV path.")
    parser.add_argument("--cache", default=str(DEFAULT_CAREERS_CACHE_PATH), help="Checkpoint JSONL cache path.")
    parser.add_argument("--summary-json", default=str(DEFAULT_CAREERS_SUMMARY_PATH), help="Summary JSON path.")
    parser.add_argument("--all", action="store_true", help="Process all CSV rows instead of high-signal subset.")
    parser.add_argument("--min-confidence", choices=["high", "medium"], default="high")
    parser.add_argument("--min-report-year", type=int, default=2024)
    parser.add_argument("--include-violating", action="store_true")
    parser.add_argument("--workers", type=int, default=24)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--force", action="store_true", help="Ignore existing cache and re-check.")
    parser.add_argument("--refresh-wikidata", action="store_true", help="Re-fetch Wikidata cache.")
    args = parser.parse_args(argv)

    summary = enrich_ica_careers(
        csv_path=args.csv,
        cache_path=args.cache,
        summary_json=args.summary_json,
        all_rows=args.all,
        min_confidence=args.min_confidence,
        min_report_year=args.min_report_year,
        include_violating=args.include_violating,
        workers=args.workers,
        limit=args.limit,
        force=args.force,
        refresh_wikidata=args.refresh_wikidata,
    )
    print_careers_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
