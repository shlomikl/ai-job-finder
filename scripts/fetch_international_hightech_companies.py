#!/usr/bin/env python3
"""Standalone script to build a deduplicated US & International High-Tech Companies CSV
from free public APIs (NASDAQ/NYSE + SEC EDGAR + Y Combinator) and cross-reference
against the local Israeli Companies Registrar CSV.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from job_finder.international_companies import (  # noqa: E402
    DEFAULT_INTL_CSV_PATH,
    DEFAULT_INTL_SUMMARY_PATH,
    DEFAULT_ISRAEL_CSV_PATH,
    build_international_hightech_dataset,
    print_international_summary,
)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

    parser = argparse.ArgumentParser(
        description="Build US & International High-Tech Companies CSV (NASDAQ + SEC EDGAR + YC)."
    )
    parser.add_argument("--us-only", action="store_true", help="Keep United States companies only.")
    parser.add_argument("--public-only", action="store_true", help="Include US exchange-listed public companies only.")
    parser.add_argument("--yc-only", action="store_true", help="Include Y Combinator startups only.")
    parser.add_argument("--hiring-only", action="store_true", help="Keep companies marked is_hiring=yes only.")
    parser.add_argument("--include-biopharma", action="store_true", help="Include pure BioPharma companies.")
    parser.add_argument("--include-inactive-yc", action="store_true", help="Include inactive/acquired YC startups.")
    parser.add_argument("--israel-csv", default=str(DEFAULT_ISRAEL_CSV_PATH), help="Path to local Israeli Registrar CSV.")
    parser.add_argument("--no-israel-crossref", action="store_true", help="Skip Israel Registrar cross-reference.")
    parser.add_argument("--output-csv", default=str(DEFAULT_INTL_CSV_PATH), help="Output CSV path.")
    parser.add_argument("--summary-json", default=str(DEFAULT_INTL_SUMMARY_PATH), help="Output summary JSON path.")
    args = parser.parse_args(argv)

    summary = build_international_hightech_dataset(
        output_csv=args.output_csv,
        summary_json=args.summary_json,
        israel_csv=None if args.no_israel_crossref else args.israel_csv,
        us_only=args.us_only,
        public_only=args.public_only,
        yc_only=args.yc_only,
        hiring_only=args.hiring_only,
        include_biopharma=args.include_biopharma,
        include_inactive_yc=args.include_inactive_yc,
    )
    print_international_summary(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
