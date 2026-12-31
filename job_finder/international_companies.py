"""Build a deduplicated US & International High-Tech Companies dataset from free public APIs.

Sources (100% free, open, no auth/scraping):
1. NASDAQ Official Stock Screener API (NASDAQ / NYSE / AMEX listed companies)
2. SEC EDGAR Official Exchange Tickers (CIK deduplication & official filing links)
3. Y Combinator Open Directory API (`yc-oss.github.io/api/companies/all.json`)
4. Local Israeli Companies Registrar CSV (`data/ica_companies_full.csv`) cross-reference
"""

from __future__ import annotations

import csv
import json
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

NASDAQ_SCREENER_URL = (
    "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25&download=true"
)
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers_exchange.json"
YC_ALL_COMPANIES_URL = "https://yc-oss.github.io/api/companies/all.json"

DEFAULT_ISRAEL_CSV_PATH = Path("data") / "ica_companies_full.csv"
DEFAULT_INTL_CSV_PATH = Path("data") / "international_hightech_companies.csv"
DEFAULT_INTL_SUMMARY_PATH = Path("data") / "international_hightech_summary.json"

DEFAULT_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}

SEC_HTTP_HEADERS = {
    "User-Agent": "AIJobFinder/1.0 (local-research; contact@local.dev)",
    "Accept": "application/json",
}

OUTPUT_COLUMNS = [
    "company_name",
    "source",
    "company_type",
    "ticker",
    "exchange",
    "cik",
    "country",
    "locations",
    "tech_category",
    "sector",
    "industry",
    "tags",
    "market_cap_usd",
    "team_size",
    "is_hiring",
    "ipo_or_batch",
    "website",
    "sec_edgar_url",
    "has_israel_entity",
    "israel_entity_name",
    "israel_company_number",
    "israel_entity_type",
    "israel_city",
    "description",
]

# Non-operating security types / SPAC shells to exclude
_EXCLUDED_SECURITY_RE = re.compile(
    r"\b(warrants?|rights?|units?|notes?|debentures?|preferred|preference|"
    r"depositary\s+shares?\s+representing|acquisition\s+corp|acquisition\s+company|"
    r"blank\s+check|subordinated)\b",
    re.IGNORECASE,
)

# Trailing share-class suffixes to strip for clean company display names
_SHARE_SUFFIX_RE = re.compile(
    r"\s+(?:"
    r"class\s+[a-z0-9]\s+common\s+stock|"
    r"class\s+[a-z0-9]\s+ordinary\s+shares?|"
    r"common\s+stock|"
    r"common\s+shares?|"
    r"ordinary\s+shares?|"
    r"american\s+depositary\s+shares?|"
    r"american\s+depositary\s+receipts?|"
    r"global\s+depositary\s+shares?|"
    r"capital\s+stock|"
    r"depositary\s+shares?|"
    r"voting\s+common\s+stock|"
    r"non-voting\s+common\s+stock|"
    r"registered\s+shares?|"
    r"\bads\b|\badr\b"
    r").*$",
    re.IGNORECASE,
)

_LEGAL_SUFFIX_RE = re.compile(
    r"\b("
    r"incorporated|inc|corporation|corp|company|co|limited|ltd|llc|llp|lp|"
    r"plc|holdings?|group|nv|n\.v|sa|s\.a|ag|se|bv|b\.v|gmbh|ab|oy|spa|s\.p\.a|"
    r"class\s+[a-z]|ordinary|shares|common|stock"
    r")\b",
    re.IGNORECASE,
)

_ISRAEL_ENTITY_STRIP_RE = re.compile(
    r"\b("
    r"israel|israeli|r\s*&\s*d|research\s+and\s+development|research|development|"
    r"center|centre|labs?|systems?|solutions?|software|technologies?|technology|"
    r"tech|services?|international|global|networks?|communications?|security|"
    r"electronics?|semi(?:conductors?)?|corp(?:oration)?|inc(?:orporated)?|"
    r"ltd|limited|llc|plc|co|company|holdings?|group|subsidiary|branch|"
    r"nv|sa|ag|se|bv|gmbh"
    r")\b",
    re.IGNORECASE,
)

# Single generic tokens that must never trigger Israel Registrar cross-ref alone
_GENERIC_BRAND_STOPWORDS = {
    "tech",
    "technology",
    "technologies",
    "data",
    "cloud",
    "labs",
    "group",
    "global",
    "digital",
    "smart",
    "media",
    "mobile",
    "cyber",
    "alpha",
    "delta",
    "prime",
    "first",
    "next",
    "core",
    "open",
    "blue",
    "green",
    "white",
    "black",
    "silver",
    "gold",
    "star",
    "info",
    "systems",
    "system",
    "solutions",
    "solution",
    "software",
    "network",
    "networks",
    "online",
    "internet",
    "capital",
    "ventures",
    "venture",
    "health",
    "medical",
    "bio",
    "energy",
    "power",
    "link",
    "connect",
    "edge",
    "scale",
    "flow",
    "wave",
    "grid",
    "peak",
    "mind",
    "logic",
    "pulse",
    "vision",
    "insight",
    "direct",
    "express",
    "general",
    "united",
    "pacific",
    "atlantic",
    "national",
    "american",
    "international",
    "israel",
    "israeli",
    "home",
    "work",
    "live",
    "life",
    "care",
    "fund",
    "labs",
    "studio",
    "studios",
    "games",
    "gaming",
    "pay",
    "bank",
    "cash",
    "coin",
    "fin",
    "nano",
    "micro",
    "mega",
    "omni",
    "apex",
    "nova",
    "vera",
    "aqua",
    "agro",
    "auto",
    "aero",
    "space",
    "time",
    "true",
    "real",
    "pure",
    "safe",
    "fast",
    "easy",
    "best",
    "more",
    "plus",
    "pro",
    "max",
    "one",
    "two",
    "six",
    "ten",
    "zero",
    "meta",
    "apple",
    "union",
    "trust",
    "point",
    "line",
    "bridge",
    "cloud",
    "matrix",
    "fusion",
    "signal",
    "vector",
    "tensor",
    "atlas",
    "orbit",
    "spark",
    "prism",
    "vertex",
    "nexus",
    "horizon",
    "summit",
    "quest",
    "focus",
    "scope",
    "guide",
    "scout",
    "radar",
    "shield",
    "guard",
    "vault",
    "layer",
    "stack",
    "frame",
    "craft",
    "forge",
    "build",
    "house",
    "field",
    "front",
    "light",
    "clear",
    "round",
    "cubic",
    "solar",
    "terra",
    "cyber",
    "robot",
    "drone",
    "audio",
    "video",
    "voice",
    "pixel",
    "print",
    "learn",
    "teach",
    "trade",
    "fleet",
    "shift",
    "match",
    "share",
    "cloud",
    "search",
    "agent",
    "magic",
    "turbo",
    "super",
    "hyper",
    "ultra",
    "multi",
    "cross",
    "inter",
    "trans",
}

_HARDWARE_INDUSTRIES = {
    "Semiconductors",
    "Computer Manufacturing",
    "Computer peripheral equipment",
    "Electronic Components",
    "Electrical Products",
    "Consumer Electronics/Appliances",
    "Industrial Machinery/Components",
}

_TELECOM_INDUSTRIES = {
    "Telecommunications Equipment",
    "Computer Communications Equipment",
}

_MEDTECH_NON_PHARMA_INDUSTRIES = {
    "Biotechnology: Biological Products (No Diagnostic Substances)",
    "Biotechnology: Electromedical & Electrotherapeutic Apparatus",
    "Biotechnology: In Vitro & In Vivo Diagnostic Substances",
    "Biotechnology: Commercial Physical & Biological Resarch",
    "Biotechnology: Laboratory Analytical Instruments",
    "Medical/Dental Instruments",
    "Misc Health and Biotechnology Services",
}

_AEROSPACE_INDUSTRIES = {
    "Aerospace",
    "Military/Government/Technical",
}

# High-profile public tech/platform companies classified outside "Technology" by NASDAQ/ICB
CURATED_TECH_TICKERS = {
    "AMZN", "TSLA", "NFLX", "UBER", "LYFT", "ABNB", "DASH", "SHOP", "MELI",
    "BKNG", "SPOT", "RBLX", "EA", "TTWO", "PYPL", "XYZ", "SQ", "COIN", "HOOD",
    "AFRM", "HON", "ISRG", "CART", "RDDT", "DUOL", "PINS", "SNAP", "ROKU",
    "ZM", "DOCU", "CRWD", "PANW", "NET", "DDOG", "SNOW", "PLTR", "MNDY",
    "WIX", "CHKP", "CYBR", "MBLY", "META", "GOOGL", "GOOG", "MSFT", "NVDA",
    "AAPL", "ORCL", "CRM", "ADBE", "INTC", "AMD", "QCOM", "AVGO", "TXN",
    "CSCO", "IBM", "NOW", "INTU", "WDAY", "ZS", "FTNT", "OKTA", "TEAM",
    "HUBS", "TWLO", "MDB", "ESTC", "GTLB", "PATH", "DBX", "BOX", "EXPE",
    "ETSY", "EBAY", "SE", "GRAB", "CPNG", "NU", "SOFI", "ADYEY", "GPN",
}

_US_STATE_CODES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA",
    "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD",
    "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC",
    "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
    "DC",
}

_KNOWN_COUNTRIES = (
    "United States", "Israel", "United Kingdom", "Canada", "Germany", "France",
    "India", "Singapore", "Australia", "Netherlands", "Ireland", "Switzerland",
    "Sweden", "Spain", "Italy", "Poland", "Brazil", "Mexico", "Argentina",
    "Colombia", "Chile", "Japan", "South Korea", "China", "Hong Kong", "Taiwan",
    "Nigeria", "Kenya", "South Africa", "Egypt", "United Arab Emirates", "UAE",
    "Finland", "Denmark", "Norway", "Belgium", "Austria", "Portugal", "Czechia",
    "Estonia", "Latvia", "Lithuania", "Romania", "Ukraine", "Indonesia",
    "Vietnam", "Philippines", "Thailand", "Malaysia", "Pakistan", "Bangladesh",
    "New Zealand", "Turkey",
)


def _fetch_json(url: str, headers: dict[str, str], timeout: int = 45, retries: int = 2) -> Any:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (TimeoutError, urllib.error.URLError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                import time

                time.sleep(1.5 * (attempt + 1))
    assert last_err is not None
    raise last_err


def clean_security_name(raw_name: str) -> str:
    """Strip share-class descriptors from exchange-listed company names."""
    name = re.sub(r"\s+", " ", (raw_name or "")).strip()
    name = _SHARE_SUFFIX_RE.sub("", name).strip()
    name = name.rstrip(" ,-")
    return name


def is_excluded_security(raw_name: str) -> bool:
    """Return True for warrants, rights, units, notes, preferred shares, and SPAC shells."""
    if not raw_name or not raw_name.strip():
        return True
    return bool(_EXCLUDED_SECURITY_RE.search(raw_name))


def normalize_brand_name(name: str) -> str:
    """Normalize a company name into a stable lowercase brand key for deduplication."""
    cleaned = clean_security_name(name)
    cleaned = cleaned.replace("&", " and ")
    cleaned = _LEGAL_SUFFIX_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def _parse_market_cap(raw: Any) -> int:
    if raw is None:
        return 0
    s = str(raw).replace(",", "").replace("$", "").strip()
    if not s:
        return 0
    try:
        return int(float(s))
    except ValueError:
        return 0


def classify_public_tech(
    row: dict[str, Any],
    *,
    include_biopharma: bool = False,
) -> tuple[bool, str]:
    """Classify a NASDAQ/NYSE/AMEX screener row as High-Tech and return its category."""
    symbol = str(row.get("symbol") or "").strip().upper()
    sector = str(row.get("sector") or "").strip()
    industry = str(row.get("industry") or "").strip()

    if sector == "Technology":
        if industry in _HARDWARE_INDUSTRIES:
            return True, "Semiconductors & Hardware"
        return True, "Core Technology & Software"

    if sector == "Telecommunications" and industry in _TELECOM_INDUSTRIES:
        return True, "Telecommunications & Networking"

    if industry in _MEDTECH_NON_PHARMA_INDUSTRIES:
        return True, "MedTech & Biotech"

    if include_biopharma and industry == "Biotechnology: Pharmaceutical Preparations":
        return True, "BioPharma"

    if industry in _AEROSPACE_INDUSTRIES:
        return True, "Aerospace & Defense Tech"

    if symbol in CURATED_TECH_TICKERS:
        return True, "Digital Platforms & FinTech"

    return False, ""


def infer_country_from_location(all_locations: str, regions: list[str] | None = None) -> str:
    """Infer primary country from Y Combinator `all_locations` / `regions` metadata."""
    text = (all_locations or "").strip()
    if text:
        # Check exact country names first (first location segment preferred)
        first_loc = text.split(";")[0].strip()
        for candidate in (first_loc, text):
            lower = candidate.lower()
            if "usa" in lower or "united states" in lower or "u.s." in lower:
                return "United States"
            for country in _KNOWN_COUNTRIES:
                if country.lower() in lower:
                    return "United Arab Emirates" if country == "UAE" else country
            # Check US state abbreviation pattern like "San Francisco, CA"
            parts = [p.strip().upper() for p in candidate.split(",")]
            if len(parts) >= 2:
                last_token = parts[-1].split()[0] if parts[-1] else ""
                if last_token in _US_STATE_CODES:
                    return "United States"

    if regions:
        joined = " ".join(str(r) for r in regions).lower()
        if "united states" in joined or "america / canada" in joined:
            return "United States"
        if "israel" in joined or "middle east" in joined:
            if "israel" in joined:
                return "Israel"
    return "Global / Unspecified"


def map_yc_tech_category(industry: str, subindustry: str, tags: list[str]) -> str:
    """Map YC industry/subindustry/tags into a consistent tech_category label."""
    blob = " ".join([industry or "", subindustry or "", " ".join(tags or [])]).lower()
    if any(k in blob for k in ("artificial intelligence", "generative ai", "machine learning", "developer tools", "ai ")):
        return "AI & Developer Tools"
    if any(k in blob for k in ("cyber", "security", "infosec")):
        return "Cybersecurity"
    if any(k in blob for k in ("fintech", "payments", "banking", "crypto", "blockchain", "insurance")):
        return "FinTech & Crypto"
    if any(k in blob for k in ("biotech", "healthcare", "medical", "digital health", "therapeutics")):
        return "MedTech & Biotech"
    if any(k in blob for k in ("semiconductor", "robotics", "hardware", "aerospace", "drone", "autonomous")):
        return "Semiconductors & Hardware"
    if "b2b" in blob or "saas" in blob or "software" in blob or "enterprise" in blob:
        return "B2B Software & SaaS"
    if "consumer" in blob or "marketplace" in blob or "social" in blob or "media" in blob:
        return "Consumer & Digital"
    return industry.strip() or "Technology Startup"


def fetch_sec_ticker_map(timeout: int = 30) -> dict[str, dict[str, str]]:
    """Fetch SEC EDGAR ticker -> {cik, name, exchange} mapping."""
    payload = _fetch_json(SEC_TICKERS_URL, SEC_HTTP_HEADERS, timeout=timeout)
    fields = payload.get("fields", [])
    rows = payload.get("data", [])
    idx = {f: i for i, f in enumerate(fields)}
    mapping: dict[str, dict[str, str]] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) < 4:
            continue
        ticker = str(row[idx.get("ticker", 2)] or "").strip().upper()
        cik_raw = row[idx.get("cik", 0)]
        cik_str = str(cik_raw).zfill(10) if cik_raw is not None else ""
        if ticker and ticker not in mapping:
            mapping[ticker] = {
                "cik": cik_str,
                "name": str(row[idx.get("name", 1)] or "").strip(),
                "exchange": str(row[idx.get("exchange", 3)] or "").strip(),
            }
    return mapping


def fetch_public_tech_companies(
    *,
    include_biopharma: bool = False,
    timeout: int = 30,
) -> list[dict[str, Any]]:
    """Fetch NASDAQ/NYSE/AMEX screener companies, join SEC CIKs, filter High-Tech, dedup share classes."""
    nasdaq_data = _fetch_json(NASDAQ_SCREENER_URL, DEFAULT_HTTP_HEADERS, timeout=timeout)
    rows = nasdaq_data.get("data", {}).get("rows", []) or []

    try:
        sec_map = fetch_sec_ticker_map(timeout=timeout)
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError):
        sec_map = {}

    return process_public_tech_rows(rows, sec_map=sec_map, include_biopharma=include_biopharma)


def process_public_tech_rows(
    rows: list[dict[str, Any]],
    sec_map: dict[str, dict[str, str]] | None = None,
    *,
    include_biopharma: bool = False,
) -> list[dict[str, Any]]:
    """Filter and CIK-deduplicate public exchange screener rows."""
    sec_lookup = sec_map or {}
    deduped: dict[str, dict[str, Any]] = {}

    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_name = str(row.get("name") or "").strip()
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol or is_excluded_security(raw_name):
            continue

        is_tech, category = classify_public_tech(row, include_biopharma=include_biopharma)
        if not is_tech:
            continue

        clean_name = clean_security_name(raw_name)
        sec_info = sec_lookup.get(symbol, {})
        cik = sec_info.get("cik", "")
        exchange = sec_info.get("exchange", "")
        market_cap = _parse_market_cap(row.get("marketCap"))
        country = str(row.get("country") or "").strip() or "United States"
        ipo_year = str(row.get("ipoyear") or "").strip()

        record: dict[str, Any] = {
            "company_name": clean_name or sec_info.get("name") or symbol,
            "source": "public_us_exchange",
            "company_type": "Public",
            "ticker": symbol,
            "exchange": exchange,
            "cik": cik,
            "country": country,
            "locations": country,
            "tech_category": category,
            "sector": str(row.get("sector") or "").strip(),
            "industry": str(row.get("industry") or "").strip(),
            "tags": "",
            "market_cap_usd": market_cap,
            "team_size": 0,
            "is_hiring": "",
            "ipo_or_batch": f"IPO {ipo_year}" if ipo_year else "",
            "website": f"https://www.nasdaq.com{row.get('url')}" if str(row.get("url") or "").startswith("/") else "",
            "sec_edgar_url": f"https://www.sec.gov/edgar/browse/?CIK={cik}" if cik else "",
            "has_israel_entity": "no",
            "israel_entity_name": "",
            "israel_company_number": "",
            "israel_entity_type": "",
            "israel_city": "",
            "description": "",
        }

        dedup_key = f"cik:{cik}" if cik else f"name:{normalize_brand_name(record['company_name'])}"
        existing = deduped.get(dedup_key)
        if existing is None or market_cap > existing["market_cap_usd"]:
            deduped[dedup_key] = record

    return list(deduped.values())


def fetch_yc_companies(
    *,
    include_inactive: bool = False,
    timeout: int = 30,
) -> list[dict[str, Any]]:
    """Fetch Y Combinator open directory companies and normalize them."""
    raw_list = _fetch_json(YC_ALL_COMPANIES_URL, DEFAULT_HTTP_HEADERS, timeout=timeout)
    if not isinstance(raw_list, list):
        raise ValueError("Unexpected YC API payload format (expected list).")
    return process_yc_rows(raw_list, include_inactive=include_inactive)


def process_yc_rows(
    raw_list: list[dict[str, Any]],
    *,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    """Normalize and filter Y Combinator company rows."""
    results: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status") or "").strip()
        if not include_inactive and status not in {"Active", "Public"}:
            continue

        name = str(item.get("name") or "").strip()
        if not name:
            continue

        all_locations = str(item.get("all_locations") or "").strip()
        regions = item.get("regions") if isinstance(item.get("regions"), list) else []
        country = infer_country_from_location(all_locations, regions)
        industry = str(item.get("industry") or "").strip()
        subindustry = str(item.get("subindustry") or "").strip()
        tags_raw = item.get("tags") if isinstance(item.get("tags"), list) else []
        tags = [str(t).strip() for t in tags_raw if str(t).strip()]
        team_size_raw = item.get("team_size")
        try:
            team_size = int(team_size_raw) if team_size_raw is not None else 0
        except (ValueError, TypeError):
            team_size = 0
        is_hiring = bool(item.get("isHiring"))
        batch = str(item.get("batch") or "").strip()
        website = str(item.get("website") or "").strip()
        if website and not website.lower().startswith(("http://", "https://")):
            website = ""
        one_liner = str(item.get("one_liner") or "").strip()

        results.append(
            {
                "company_name": name,
                "source": "y_combinator",
                "company_type": "Public" if status == "Public" else "Private Startup",
                "ticker": "",
                "exchange": "",
                "cik": "",
                "country": country,
                "locations": all_locations or country,
                "tech_category": map_yc_tech_category(industry, subindustry, tags),
                "sector": industry,
                "industry": subindustry,
                "tags": ", ".join(tags[:10]),
                "market_cap_usd": 0,
                "team_size": team_size,
                "is_hiring": "yes" if is_hiring else "no",
                "ipo_or_batch": f"YC {batch}" if batch else "YC",
                "website": website,
                "sec_edgar_url": "",
                "has_israel_entity": "no",
                "israel_entity_name": "",
                "israel_company_number": "",
                "israel_entity_type": "",
                "israel_city": "",
                "description": one_liner,
            }
        )
    return results


def merge_international_companies(
    public_rows: list[dict[str, Any]],
    yc_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Deduplicate and merge public exchange companies with Y Combinator startups."""
    merged: dict[str, dict[str, Any]] = {}

    for row in public_rows:
        key = normalize_brand_name(row["company_name"])
        if not key:
            continue
        merged[key] = dict(row)

    for yc in yc_rows:
        key = normalize_brand_name(yc["company_name"])
        if not key:
            continue
        existing = merged.get(key)
        if existing is None:
            merged[key] = dict(yc)
            continue

        # Merge YC enrichment into public company record
        existing["source"] = "both"
        if yc.get("website"):
            existing["website"] = yc["website"]
        if yc.get("description"):
            existing["description"] = yc["description"]
        if yc.get("tags"):
            existing["tags"] = yc["tags"]
        if yc.get("team_size", 0) > existing.get("team_size", 0):
            existing["team_size"] = yc["team_size"]
        if yc.get("is_hiring"):
            existing["is_hiring"] = yc["is_hiring"]
        if yc.get("locations") and existing.get("locations") == existing.get("country"):
            existing["locations"] = yc["locations"]
        if yc.get("ipo_or_batch"):
            if existing.get("ipo_or_batch"):
                existing["ipo_or_batch"] = f"{existing['ipo_or_batch']} | {yc['ipo_or_batch']}"
            else:
                existing["ipo_or_batch"] = yc["ipo_or_batch"]

    rows = list(merged.values())
    rows.sort(
        key=lambda r: (
            0 if r["company_type"] == "Public" else 1,
            -int(r.get("market_cap_usd") or 0),
            0 if r.get("is_hiring") == "yes" else 1,
            -int(r.get("team_size") or 0),
            str(r.get("company_name") or "").lower(),
        )
    )
    return rows


def _extract_israel_brand_keys(name_en: str) -> list[str]:
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", (name_en or "").replace("&", " and "))
    stripped = _ISRAEL_ENTITY_STRIP_RE.sub(" ", cleaned)
    key = re.sub(r"\s+", " ", stripped).strip().lower()
    if not key or len(key) < 4:
        return []
    if key in _GENERIC_BRAND_STOPWORDS:
        return []
    return [key]


def build_israel_registrar_index(israel_csv: Path | str) -> dict[str, dict[str, str]]:
    """Build brand_key -> active Israeli entity metadata index from `ica_companies_full.csv`."""
    path = Path(israel_csv)
    if not path.exists():
        return {}

    index: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            if str(row.get("סטטוס חברה") or "").strip() != "פעילה":
                continue
            name_en = str(row.get("שם באנגלית") or "").strip()
            if not name_en:
                continue
            entity_type = str(row.get("סוג תאגיד") or "").strip()
            is_foreign = "חוץ" in entity_type
            has_israel_tag = "israel" in name_en.lower()
            entry = {
                "israel_entity_name": name_en,
                "israel_company_number": str(row.get("מספר חברה") or "").strip(),
                "israel_entity_type": entity_type,
                "israel_city": str(row.get("שם עיר") or "").strip(),
                "_priority": "2" if is_foreign else ("1" if has_israel_tag else "0"),
            }
            for key in _extract_israel_brand_keys(name_en):
                existing = index.get(key)
                if existing is None or int(entry["_priority"]) > int(existing["_priority"]):
                    index[key] = entry
    return index


def enrich_with_israel_registrar(
    companies: list[dict[str, Any]],
    israel_csv: Path | str = DEFAULT_ISRAEL_CSV_PATH,
) -> int:
    """Cross-reference international companies against active Israeli Registrar entities."""
    index = build_israel_registrar_index(israel_csv)
    if not index:
        return 0

    matched = 0
    for company in companies:
        brand = normalize_brand_name(company.get("company_name", ""))
        if not brand or len(brand) < 4 or brand in _GENERIC_BRAND_STOPWORDS:
            continue
        hit = index.get(brand)
        if hit is None:
            continue
        # For private startups (higher false-collision risk on single common words),
        # require multi-word brand OR explicit foreign/Israel-tagged entity.
        if (
            company.get("company_type") != "Public"
            and " " not in brand
            and int(hit["_priority"]) == 0
        ):
            continue
        company["has_israel_entity"] = "yes"
        company["israel_entity_name"] = hit["israel_entity_name"]
        company["israel_company_number"] = hit["israel_company_number"]
        company["israel_entity_type"] = hit["israel_entity_type"]
        company["israel_city"] = hit["israel_city"]
        matched += 1
    return matched


def build_international_hightech_dataset(
    *,
    output_csv: Path | str = DEFAULT_INTL_CSV_PATH,
    summary_json: Path | str | None = DEFAULT_INTL_SUMMARY_PATH,
    israel_csv: Path | str | None = DEFAULT_ISRAEL_CSV_PATH,
    us_only: bool = False,
    public_only: bool = False,
    yc_only: bool = False,
    hiring_only: bool = False,
    include_biopharma: bool = False,
    include_inactive_yc: bool = False,
    public_rows_override: list[dict[str, Any]] | None = None,
    yc_rows_override: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fetch, filter, merge, optionally cross-reference with Israel, and write CSV + summary."""
    public_rows: list[dict[str, Any]] = []
    yc_rows: list[dict[str, Any]] = []

    if not yc_only:
        public_rows = (
            public_rows_override
            if public_rows_override is not None
            else fetch_public_tech_companies(include_biopharma=include_biopharma)
        )
    if not public_only:
        yc_rows = (
            yc_rows_override
            if yc_rows_override is not None
            else fetch_yc_companies(include_inactive=include_inactive_yc)
        )

    merged = merge_international_companies(public_rows, yc_rows)

    if us_only:
        merged = [r for r in merged if r.get("country") == "United States"]
    if hiring_only:
        merged = [r for r in merged if r.get("is_hiring") == "yes"]

    israel_matches = 0
    if israel_csv is not None and Path(israel_csv).exists():
        israel_matches = enrich_with_israel_registrar(merged, israel_csv=israel_csv)

    out_path = Path(output_csv)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=OUTPUT_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(merged)

    source_counts = Counter(r.get("source", "") for r in merged)
    type_counts = Counter(r.get("company_type", "") for r in merged)
    country_counts = Counter(r.get("country", "") for r in merged)
    category_counts = Counter(r.get("tech_category", "") for r in merged)
    hiring_count = sum(1 for r in merged if r.get("is_hiring") == "yes")

    top_public = [
        {
            "company_name": r["company_name"],
            "ticker": r["ticker"],
            "country": r["country"],
            "tech_category": r["tech_category"],
            "market_cap_usd": r["market_cap_usd"],
            "has_israel_entity": r["has_israel_entity"],
            "israel_entity_name": r["israel_entity_name"],
        }
        for r in merged
        if r.get("company_type") == "Public" and r.get("market_cap_usd", 0) > 0
    ][:15]

    israel_samples = [
        {
            "company_name": r["company_name"],
            "company_type": r["company_type"],
            "ticker": r["ticker"],
            "country": r["country"],
            "israel_entity_name": r["israel_entity_name"],
            "israel_entity_type": r["israel_entity_type"],
            "israel_city": r["israel_city"],
        }
        for r in merged
        if r.get("has_israel_entity") == "yes"
    ][:20]

    summary: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": [
            "NASDAQ Official Stock Screener API",
            "SEC EDGAR company_tickers_exchange.json",
            "Y Combinator Open Directory API (yc-oss)",
            "data.gov.il Israeli Companies Registrar (cross-reference)",
        ],
        "output_csv": str(out_path),
        "filters": {
            "us_only": us_only,
            "public_only": public_only,
            "yc_only": yc_only,
            "hiring_only": hiring_only,
            "include_biopharma": include_biopharma,
            "include_inactive_yc": include_inactive_yc,
            "israel_crossref": bool(israel_csv and Path(israel_csv).exists()),
        },
        "stats": {
            "total_companies": len(merged),
            "public_raw_deduped": len(public_rows),
            "yc_raw": len(yc_rows),
            "by_source": dict(source_counts.most_common()),
            "by_type": dict(type_counts.most_common()),
            "hiring_count": hiring_count,
            "with_israel_entity": israel_matches,
        },
        "top_countries": dict(country_counts.most_common(15)),
        "tech_categories": dict(category_counts.most_common()),
        "top_public_companies": top_public,
        "israel_entity_samples": israel_samples,
    }

    if summary_json is not None:
        s_path = Path(summary_json)
        s_path.parent.mkdir(parents=True, exist_ok=True)
        s_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return summary


def print_international_summary(summary: dict[str, Any]) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    stats = summary.get("stats", {})
    print("International & US High-Tech Companies Dataset Complete")
    print(f"  Output CSV         : {summary.get('output_csv')}")
    print(f"  Total Unique       : {stats.get('total_companies', 0):,}")
    print(f"  By Source          : {stats.get('by_source', {})}")
    print(f"  By Type            : {stats.get('by_type', {})}")
    print(f"  Actively Hiring    : {stats.get('hiring_count', 0):,}")
    print(f"  With Israel Entity : {stats.get('with_israel_entity', 0):,}")
    print("  Top Countries:")
    for k, v in list(summary.get("top_countries", {}).items())[:8]:
        print(f"    - {k}: {v:,}")
    print("  Tech Categories:")
    for k, v in list(summary.get("tech_categories", {}).items())[:10]:
        print(f"    - {k}: {v:,}")
