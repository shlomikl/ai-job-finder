"""Allow running the package via `python -m job_finder ...`."""

from __future__ import annotations

import sys

from job_finder.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
