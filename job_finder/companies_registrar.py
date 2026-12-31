"""Download and filter Israeli Companies Registrar open data (data.gov.il) for High-Tech companies."""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_PACKAGE_API = "https://data.gov.il/api/3/action/package_show?id=ica_companies"
DEFAULT_CSV_URL = (
    "https://data.gov.il/dataset/246d949c-a253-4811-8a11-41a137d3d613/"
    "resource/f004176c-b85f-4542-8901-7b3176f9a054/download/"
    "f004176c-b85f-4542-8901-7b3176f9a054.csv"
)

DEFAULT_FULL_CSV_PATH = Path("data") / "ica_companies_full.csv"
DEFAULT_HIGHTECH_CSV_PATH = Path("data") / "ica_hightech_companies.csv"
DEFAULT_SUMMARY_JSON_PATH = Path("data") / "ica_hightech_summary.json"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,*/*;q=0.9",
}

JSON_HEADERS = {
    "User-Agent": BROWSER_HEADERS["User-Agent"],
    "Accept": "application/json",
}

COL_NUMBER = "מספר חברה"
COL_NAME_HE = "שם חברה"
COL_NAME_EN = "שם באנגלית"
COL_STATUS = "סטטוס חברה"
COL_DESCRIPTION = "תאור חברה"
COL_PURPOSE = "מטרת החברה"
COL_VIOLATING = "מפרה"
COL_CITY = "שם עיר"

ADDED_COLUMNS = [
    "hightech_confidence",
    "hightech_categories",
    "hightech_matched_keywords",
]

BOILERPLATE_PURPOSES = (
    "לעסוק בכל עיסוק חוקי",
    "לעסוק בסוגי עיסוק שפורטו בתקנון",
)

# Boundary helpers (avoiding Hebrew suffix/prefix false positives like "דיסקוטק" or English "hair"->"ai")
_HE_PRE = r"(?<![\u0590-\u05FFa-zA-Z0-9])[בהלמוכש]?"
_HE_POST = r"(?![\u0590-\u05FFa-zA-Z0-9])"
_EN_PRE = r"(?<![a-zA-Z0-9])"
_EN_POST = r"(?![a-zA-Z0-9])"


def _compile_he_terms(terms: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for term in terms:
        pat = re.compile(f"{_HE_PRE}{re.escape(term)}{_HE_POST}", re.IGNORECASE)
        compiled.append((term, pat))
    return compiled


def _compile_en_terms(terms: list[str]) -> list[tuple[str, re.Pattern[str]]]:
    compiled: list[tuple[str, re.Pattern[str]]] = []
    for term in terms:
        if term == ".ai":
            pat = re.compile(r"(?<=[a-zA-Z0-9])\.ai(?![a-zA-Z0-9])", re.IGNORECASE)
        elif term == "r&d":
            pat = re.compile(f"{_EN_PRE}r\\s*&\\s*d{_EN_POST}", re.IGNORECASE)
        else:
            pat = re.compile(f"{_EN_PRE}{re.escape(term)}{_EN_POST}", re.IGNORECASE)
        compiled.append((term, pat))
    return compiled


# ---------------------------------------------------------------------------
# Strong High-Tech keywords by category
# ---------------------------------------------------------------------------
STRONG_CATEGORY_PATTERNS: dict[str, list[tuple[str, re.Pattern[str]]]] = {
    "Software & SaaS": _compile_he_terms(
        [
            "תוכנה",
            "פיתוח תוכנה",
            "הנדסת תוכנה",
            "אפליקציות",
            "אפליקציה",
            "יישומונים",
            "יישומון",
            "אלגוריתמים",
            "מערכות מידע",
            "אינטרנט",
            "קוד פתוח",
            "פיתוח אתרים",
        ]
    )
    + _compile_en_terms(
        [
            "software",
            "saas",
            "paas",
            "iaas",
            "devops",
            "backend",
            "frontend",
            "fullstack",
            "full-stack",
            "full stack",
            "algorithms",
            "algorithm",
            "mobile app",
            "mobile apps",
            "web app",
            "application development",
            "open source",
        ]
    ),
    "AI, Data & Analytics": _compile_he_terms(
        [
            "בינה מלאכותית",
            "למידת מכונה",
            "למידה עמוקה",
            "מדעי הנתונים",
            "עיבוד שפה",
            "ראייה ממוחשבת",
            "ראיה ממוחשבת",
            "ביג דאטה",
            "ניתוח נתונים",
        ]
    )
    + _compile_en_terms(
        [
            "artificial intelligence",
            "machine learning",
            "deep learning",
            "computer vision",
            "generative ai",
            "genai",
            "llm",
            "llms",
            "nlp",
            "data science",
            "big data",
            "mlops",
            "analytics",
            "ai",
            ".ai",
        ]
    ),
    "Cybersecurity": _compile_he_terms(
        [
            "סייבר",
            "אבטחת מידע",
            "הגנת סייבר",
            "הצפנה",
            "פירצות אבטחה",
            "פרצות אבטחה",
            "הגנה דיגיטלית",
        ]
    )
    + _compile_en_terms(
        [
            "cyber",
            "cybersecurity",
            "cyber security",
            "infosec",
            "information security",
            "encryption",
            "threat detection",
            "zero trust",
            "appsec",
            "cloudsec",
            "devsecops",
            "endpoint security",
        ]
    ),
    "Cloud, Infra & Telecom": _compile_he_terms(
        [
            "מחשוב ענן",
            "שירותי ענן",
            "תשתיות מחשוב",
            "אחסון אתרים",
            "וירטואליזציה",
            "תקשורת נתונים",
            "חוות שרתים",
        ]
    )
    + _compile_en_terms(
        [
            "cloud computing",
            "cloud platform",
            "cloud services",
            "kubernetes",
            "microservices",
            "networking",
            "telecom",
            "telecommunications",
            "5g",
            "iot",
            "internet of things",
            "data center",
            "datacenter",
        ]
    ),
    "Hardware, Semiconductors & DeepTech": _compile_he_terms(
        [
            "מוליכים למחצה",
            "שבבים",
            "מיקרואלקטרוניקה",
            "חומרה",
            "אלקטרואופטיקה",
            "רובוטיקה",
            "רחפנים",
            "רכב אוטונומי",
            "מחשוב קוונטי",
        ]
    )
    + _compile_en_terms(
        [
            "semiconductor",
            "semiconductors",
            "asic",
            "fpga",
            "vlsi",
            "microelectronics",
            "hardware",
            "robotics",
            "autonomous",
            "quantum",
            "photonics",
            "lidar",
            "radar",
            "embedded",
            "firmware",
            "aerospace",
            "electro-optics",
            "electro optics",
        ]
    ),
    "FinTech, Digital & Gaming": _compile_he_terms(
        [
            "פינטק",
            "בלוקצ'יין",
            "בלוקציין",
            "קריפטו",
            "מסחר אלקטרוני",
            "אדטק",
            "גיימינג",
            "משחקי מחשב",
        ]
    )
    + _compile_en_terms(
        [
            "fintech",
            "insurtech",
            "regtech",
            "blockchain",
            "web3",
            "crypto",
            "adtech",
            "martech",
            "ecommerce",
            "e-commerce",
            "gaming",
            "edtech",
            "proptech",
            "agritech",
            "foodtech",
            "climatetech",
            "cleantech",
            "cybertech",
            "autotech",
            "legaltech",
            "hrtech",
        ]
    ),
    "BioTech, MedTech & Digital Health": _compile_he_terms(
        [
            "ביוטק",
            "ביוטכנולוגיה",
            "מדטק",
            "מכשור רפואי",
            "בריאות דיגיטלית",
            "גנומיקה",
            "ביואינפורמטיקה",
        ]
    )
    + _compile_en_terms(
        [
            "biotech",
            "biotechnology",
            "medtech",
            "healthtech",
            "digital health",
            "medical device",
            "medical devices",
            "genomics",
            "bioinformatics",
        ]
    ),
    "High-Tech & R&D General": _compile_he_terms(
        [
            "הייטק",
            "היי-טק",
            "היי טק",
            "סטארטאפ",
            "סטארט-אפ",
            "סטארט אפ",
            "מחקר ופיתוח",
            "טכנולוגיה עילית",
            "פיתוח טכנולוגי",
        ]
    )
    + _compile_en_terms(
        [
            "hi-tech",
            "hightech",
            "high-tech",
            "high tech",
            "startup",
            "start-up",
            "r&d",
            "research and development",
            "deeptech",
            "deep tech",
        ]
    ),
}

# Medium/broad name terms — require non-tech exclusion guard when matched alone
MEDIUM_PATTERNS: list[tuple[str, re.Pattern[str]]] = _compile_he_terms(
    [
        "טכנולוגיות",
        "טכנולוגיה",
        "לאבס",
        "דיגיטל",
        "מערכות מחשב",
        "מחשבים",
    ]
) + _compile_en_terms(
    [
        "technologies",
        "technology",
        "tech",
        "labs",
        "digital",
    ]
)

NON_TECH_EXCLUSION_PATTERNS: list[re.Pattern[str]] = [
    p
    for _, p in _compile_he_terms(
        [
            "אינסטלציה",
            "שיפוצים",
            "בנייה",
            "בניה",
            'נדל"ן',
            "נדלן",
            "מיזוג אוויר",
            "הובלות",
            "ניקיון",
            "קייטרינג",
            "מסעדה",
            "מזון ומשקאות",
            "מוסך",
            "צמיגים",
            "רכב משומש",
            "נגרות",
            "אלומיניום",
            "זכוכית",
            "גינון",
            "חקלאות",
            "טקסטיל",
            "אופנה",
            "קוסמטיקה",
            "מספרה",
            "שיער",
            "אסתטיקה",
            "שמירה ואבטחה",
            "כוח אדם",
            "דפוס",
            "שילוט",
        ]
    )
    + _compile_en_terms(
        [
            "plumbing",
            "construction",
            "real estate",
            "cleaning",
            "catering",
            "restaurant",
            "garage",
            "carpentry",
            "cosmetics",
            "beauty",
            "hair",
            "printing",
            "signage",
        ]
    )
]


def _validate_http_url(url: str) -> str:
    cleaned = (url or "").strip()
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"Unsafe or invalid URL: {cleaned!r}")
    return cleaned


def discover_companies_csv_url(timeout: int = 20) -> str:
    """Discover the latest Companies Registrar CSV URL from data.gov.il CKAN API."""
    req = urllib.request.Request(DEFAULT_PACKAGE_API, headers=JSON_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        resources = payload.get("result", {}).get("resources", [])
        for res in resources:
            if not isinstance(res, dict):
                continue
            fmt = str(res.get("format") or "").strip().upper()
            url = str(res.get("url") or "").strip()
            if fmt == "CSV" and url:
                validated = _validate_http_url(url)
                # Prefer primary data.gov.il host over e.data.gov.il (which may return empty bodies)
                parsed = urllib.parse.urlsplit(validated)
                if parsed.netloc.lower() == "e.data.gov.il":
                    return urllib.parse.urlunsplit(parsed._replace(netloc="data.gov.il"))
                return validated
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, ValueError, OSError):
        pass
    return DEFAULT_CSV_URL


def download_companies_csv(
    output_path: Path | str = DEFAULT_FULL_CSV_PATH,
    url: str | None = None,
    force: bool = False,
    timeout: int = 60,
    chunk_size: int = 1024 * 1024,
) -> Path:
    """Stream-download the full Companies Registrar CSV to disk without sending a Range header."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if out_path.exists() and out_path.stat().st_size > 1_000_000 and not force:
        mb = out_path.stat().st_size / (1024 * 1024)
        print(f"Reusing existing full CSV: {out_path} ({mb:.1f} MB)")
        return out_path

    download_url = _validate_http_url(url) if url else discover_companies_csv_url(timeout=min(timeout, 30))
    part_path = out_path.with_suffix(out_path.suffix + ".part")
    req = urllib.request.Request(download_url, headers=BROWSER_HEADERS)

    print(f"Downloading Companies Registrar CSV from: {download_url}")
    bytes_written = 0
    last_reported_mb = -1

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            content_len_raw = resp.headers.get("Content-Length")
            total_bytes = int(content_len_raw) if content_len_raw and content_len_raw.isdigit() else 0
            total_mb = total_bytes / (1024 * 1024) if total_bytes else 0.0

            with part_path.open("wb") as fh:
                while True:
                    chunk = resp.read(chunk_size)
                    if not chunk:
                        break
                    fh.write(chunk)
                    bytes_written += len(chunk)
                    current_mb = bytes_written // (1024 * 1024)
                    if current_mb >= last_reported_mb + 25 or (total_bytes and bytes_written == total_bytes):
                        last_reported_mb = current_mb
                        if total_bytes:
                            pct = (bytes_written / total_bytes) * 100.0
                            print(f"  Progress: {bytes_written / (1024 * 1024):.1f} / {total_mb:.1f} MB ({pct:.0f}%)", flush=True)
                        else:
                            print(f"  Progress: {bytes_written / (1024 * 1024):.1f} MB", flush=True)
    except Exception:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass
        raise

    if bytes_written < 1000:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass
        raise ValueError(
            f"Downloaded CSV from {download_url} is unexpectedly small ({bytes_written} bytes)."
        )
    os.replace(part_path, out_path)
    print(f"Download complete: {out_path} ({bytes_written / (1024 * 1024):.1f} MB)")
    return out_path


def _clean_purpose_text(purpose: str) -> str:
    cleaned = purpose.strip()
    for boilerplate in BOILERPLATE_PURPOSES:
        cleaned = cleaned.replace(boilerplate, " ")
    return cleaned.strip()


def classify_hightech_company(
    row: dict[str, Any],
) -> tuple[bool, str, list[str], list[str]]:
    """Classify a single Companies Registrar row.

    Returns:
        (is_hightech, confidence, categories, matched_keywords)
        where confidence is "high", "medium", or "none".
    """
    name_he = str(row.get(COL_NAME_HE) or "")
    name_en = str(row.get(COL_NAME_EN) or "")
    desc = str(row.get(COL_DESCRIPTION) or "")
    purpose = _clean_purpose_text(str(row.get(COL_PURPOSE) or ""))

    combined_text = " | ".join(part for part in (name_he, name_en, desc, purpose) if part)
    if not combined_text.strip():
        return False, "none", [], []

    strong_categories: list[str] = []
    strong_keywords: list[str] = []
    seen_kw: set[str] = set()

    for category, patterns in STRONG_CATEGORY_PATTERNS.items():
        cat_matched = False
        for term, pat in patterns:
            if pat.search(combined_text):
                cat_matched = True
                if term not in seen_kw:
                    seen_kw.add(term)
                    strong_keywords.append(term)
        if cat_matched:
            strong_categories.append(category)

    if strong_categories:
        return True, "high", strong_categories, strong_keywords

    medium_keywords: list[str] = []
    for term, pat in MEDIUM_PATTERNS:
        if pat.search(combined_text) and term not in seen_kw:
            seen_kw.add(term)
            medium_keywords.append(term)

    if not medium_keywords:
        return False, "none", [], []

    # Guard: exclude non-tech trade companies that only match broad words like "Technologies" / "טכנולוגיות"
    for excl_pat in NON_TECH_EXCLUSION_PATTERNS:
        if excl_pat.search(combined_text):
            return False, "none", [], []

    # If the match came specifically from the description field (not just a broad name), elevate to high
    if desc.strip():
        for _, pat in MEDIUM_PATTERNS:
            if pat.search(desc):
                return True, "high", ["High-Tech & R&D General"], medium_keywords

    return True, "medium", ["High-Tech & R&D General"], medium_keywords


def filter_hightech_companies(
    input_csv: Path | str = DEFAULT_FULL_CSV_PATH,
    output_csv: Path | str = DEFAULT_HIGHTECH_CSV_PATH,
    summary_json: Path | str | None = DEFAULT_SUMMARY_JSON_PATH,
    *,
    active_only: bool = True,
    exclude_violating: bool = False,
    min_confidence: str = "medium",
) -> dict[str, Any]:
    """Stream-filter the full Companies Registrar CSV for High-Tech companies."""
    min_conf = min_confidence.strip().lower()
    if min_conf not in {"high", "medium"}:
        raise ValueError(f"Invalid min_confidence: {min_confidence!r} (expected 'high' or 'medium').")

    in_path = Path(input_csv)
    if not in_path.exists():
        raise FileNotFoundError(f"Input Companies Registrar CSV not found: {in_path}")

    out_path = Path(output_csv)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    total_rows = 0
    active_rows = 0
    skipped_inactive = 0
    skipped_violating = 0
    matched_total = 0
    high_conf_count = 0
    medium_conf_count = 0
    category_counts: Counter[str] = Counter()
    city_counts: Counter[str] = Counter()
    samples: list[dict[str, str]] = []

    with in_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fin:
        reader = csv.DictReader(fin)
        if not reader.fieldnames:
            raise ValueError(f"CSV file has no header row: {in_path}")

        fieldnames = list(reader.fieldnames)
        for col in ADDED_COLUMNS:
            if col not in fieldnames:
                fieldnames.append(col)

        with out_path.open("w", encoding="utf-8-sig", newline="") as fout:
            writer = csv.DictWriter(fout, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()

            for row in reader:
                total_rows += 1
                status = str(row.get(COL_STATUS) or "").strip()
                is_active = status == "פעילה"
                if is_active:
                    active_rows += 1

                if active_only and not is_active:
                    skipped_inactive += 1
                    continue

                if exclude_violating and str(row.get(COL_VIOLATING) or "").strip() == "מפרה":
                    skipped_violating += 1
                    continue

                is_ht, confidence, categories, matched_kws = classify_hightech_company(row)
                if not is_ht:
                    continue
                if min_conf == "high" and confidence != "high":
                    continue

                matched_total += 1
                if confidence == "high":
                    high_conf_count += 1
                else:
                    medium_conf_count += 1

                for cat in categories:
                    category_counts[cat] += 1

                city = str(row.get(COL_CITY) or "").strip()
                if city:
                    city_counts[city] += 1

                row["hightech_confidence"] = confidence
                row["hightech_categories"] = " | ".join(categories)
                row["hightech_matched_keywords"] = ", ".join(matched_kws[:12])
                writer.writerow(row)

                if len(samples) < 10:
                    samples.append(
                        {
                            "company_number": str(row.get(COL_NUMBER) or "").strip(),
                            "name_he": str(row.get(COL_NAME_HE) or "").strip(),
                            "name_en": str(row.get(COL_NAME_EN) or "").strip(),
                            "city": city,
                            "status": status,
                            "confidence": confidence,
                            "categories": row["hightech_categories"],
                            "matched_keywords": row["hightech_matched_keywords"],
                        }
                    )

    summary: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": "data.gov.il - Israeli Companies Registrar (ica_companies)",
        "input_csv": str(in_path),
        "output_csv": str(out_path),
        "filters": {
            "active_only": active_only,
            "exclude_violating": exclude_violating,
            "min_confidence": min_conf,
        },
        "stats": {
            "total_rows": total_rows,
            "active_rows": active_rows,
            "skipped_inactive": skipped_inactive,
            "skipped_violating": skipped_violating,
            "matched_total": matched_total,
            "high_confidence": high_conf_count,
            "medium_confidence": medium_conf_count,
            "pct_of_active": round((matched_total / active_rows) * 100.0, 2) if active_rows else 0.0,
        },
        "category_counts": dict(category_counts.most_common()),
        "top_cities": dict(city_counts.most_common(15)),
        "samples": samples,
    }

    if summary_json is not None:
        summary_path = Path(summary_json)
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return summary


def print_summary(summary: dict[str, Any]) -> None:
    """Print a concise summary report safely on UTF-8 or legacy consoles."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    stats = summary.get("stats", {})
    print(f"Companies Registrar High-Tech Filter Complete")
    print(f"  Input CSV         : {summary.get('input_csv')}")
    print(f"  Output CSV        : {summary.get('output_csv')}")
    print(f"  Total Companies   : {stats.get('total_rows', 0):,}")
    print(f"  Active Companies  : {stats.get('active_rows', 0):,}")
    print(f"  High-Tech Matched : {stats.get('matched_total', 0):,} ({stats.get('pct_of_active', 0)}% of active)")
    print(f"    High confidence : {stats.get('high_confidence', 0):,}")
    print(f"    Med confidence  : {stats.get('medium_confidence', 0):,}")
    cats = summary.get("category_counts", {})
    if cats:
        print("  Top Categories:")
        for k, v in list(cats.items())[:8]:
            print(f"    - {k}: {v:,}")
    cities = summary.get("top_cities", {})
    if cities:
        print("  Top Cities:")
        for k, v in list(cities.items())[:10]:
            print(f"    - {k}: {v:,}")
