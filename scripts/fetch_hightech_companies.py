#!/usr/bin/env python3
"""Standalone script to download the Israeli Companies Registrar CSV from data.gov.il
and automatically filter it for High-Tech companies.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running directly via `python scripts/fetch_hightech_companies.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from job_finder.companies_registrar import (  # noqa: E402
    DEFAULT_FULL_CSV_PATH,
    DEFAULT_HIGHTECH_CSV_PATH,
    DEFAULT_SUMMARY_JSON_PATH,
    download_companies_csv,
    filter_hightech_companies,
    print_summary,
)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Download data.gov.il Israeli Companies Registrar CSV and filter High-Tech companies."
    )
    parser.add_argument("--force", action="store_true", help="Re-download full CSV even if it already exists locally.")
    parser.add_argument("--skip-download", action="store_true", help="Skip download and filter existing local CSV.")
    parser.add_argument("--include-inactive", action="store_true", help="Include inactive/dissolved companies.")
    parser.add_argument("--exclude-violating", action="store_true", help="Exclude violating ('מפרה') companies.")
    parser.add_argument(
        "--min-confidence",
        choices=["high", "medium"],
        default="medium",
        help="Minimum classification confidence (default: medium).",
    )
    parser.add_argument("--full-csv", default=str(DEFAULT_FULL_CSV_PATH), help="Path for full downloaded CSV.")
    parser.add_argument("--output-csv", default=str(DEFAULT_HIGHTECH_CSV_PATH), help="Path for filtered High-Tech CSV.")
    parser.add_argument("--summary-json", default=str(DEFAULT_SUMMARY_JSON_PATH), help="Path for JSON summary.")
    args = parser.parse_args(argv)

    full_path = Path(args.full_csv)
    if not args.skip_download:
        full_path = download_companies_csv(output_path=full_path, force=args.force)

    summary = filter_hightech_companies(
        input_csv=full_path,
        output_csv=args.output_csv,
        summary_json=args.summary_json,
        active_only=not args.include_inactive,
        exclude_violating=args.exclude_violating,
        min_confidence=args.min_confidence,
    )
    print_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
