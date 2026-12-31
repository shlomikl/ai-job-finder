"""Free multi-source career page discovery pipeline for Israeli Companies Registrar CSV.

Sources (100% stdlib-only, free, no API keys, no CAPTCHA/anti-bot bypass):
1. Local jobs cross-reference (`data/goozali_jobs.json`, `data/linkedin_jobs.json`)
2. Local international dataset cross-reference (`data/international_hightech_companies.csv`)
3. Wikidata SPARQL bulk official website index (Israeli orgs + multinational CIK links)
4. Direct DNS/homepage verification + career link extraction & standard path probing
5. Public ATS board API fallback (Greenhouse, Ashby, Lever, Workable, SmartRecruiters)

Always preserves all original CSV columns (including empty header column '') and UTF-8-SIG BOM.
"""

from __future__ import annotations

import concurrent.futures
import csv
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants & Default Paths
# ---------------------------------------------------------------------------

DEFAULT_ICA_CSV_PATH = Path("data") / "ica_hightech_companies.csv"
DEFAULT_CAREERS_CACHE_PATH = Path("data") / "ica_careers_cache.jsonl"
DEFAULT_WIKIDATA_CACHE_PATH = Path("data") / "wikidata_companies_cache.json"
DEFAULT_CAREERS_SUMMARY_PATH = Path("data") / "ica_careers_summary.json"
DEFAULT_INTL_CSV_PATH = Path("data") / "international_hightech_companies.csv"
DEFAULT_GOOZALI_JOBS_PATH = Path("data") / "goozali_jobs.json"
DEFAULT_LINKEDIN_JOBS_PATH = Path("data") / "linkedin_jobs.json"

CAREER_URL_COLUMN = "career_page_url"

COL_NUMBER = "מספר חברה"
COL_NAME_HE = "שם חברה"
COL_NAME_EN = "שם באנגלית"
COL_VIOLATING = "מפרה"
COL_LAST_REPORT_YEAR = "שנה אחרונה של דוח שנתי (שהוגש)"
COL_CONFIDENCE = "hightech_confidence"
COL_CATEGORIES = "hightech_categories"

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
WIKIDATA_CACHE_MAX_AGE_SECONDS = 7 * 24 * 3600

HTTP_TIMEOUT_SECONDS = 6
MAX_HTML_BYTES = 524_288
MAX_BODY_TEXT_CHARS = 16_000

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,he;q=0.8",
}

API_HEADERS = {
    "User-Agent": "AIJobFinder/1.0 (https://localhost)",
    "Accept": "application/json",
}

EXCLUDED_WEBSITE_DOMAINS = frozenset(
    {
        "facebook.com",
        "linkedin.com",
        "twitter.com",
        "x.com",
        "instagram.com",
        "youtube.com",
        "youtu.be",
        "tiktok.com",
        "wikipedia.org",
        "wikidata.org",
        "nasdaq.com",
        "goozali.com",
        "crunchbase.com",
        "glassdoor.com",
        "indeed.com",
        "zoominfo.com",
        "dnb.com",
        "bloomberg.com",
        "reuters.com",
        "sec.gov",
        "github.com",
    }
)

SOCIAL_ONLY_DOMAINS = frozenset(
    {
        "facebook.com",
        "twitter.com",
        "x.com",
        "instagram.com",
        "youtube.com",
        "youtu.be",
        "tiktok.com",
        "pinterest.com",
        "threads.net",
        "t.me",
        "whatsapp.com",
    }
)

GENERIC_SLUG_BLOCKLIST = frozenset(
    {
        "israel",
        "software",
        "systems",
        "tech",
        "technology",
        "technologies",
        "digital",
        "cyber",
        "cloud",
        "data",
        "smart",
        "global",
        "group",
        "labs",
        "media",
        "mobile",
        "net",
        "web",
        "code",
        "dev",
        "app",
        "apps",
        "soft",
        "info",
        "logic",
        "vision",
        "matrix",
        "alpha",
        "omega",
        "prime",
        "next",
        "core",
        "edge",
        "link",
        "star",
        "plus",
        "pro",
        "bio",
        "med",
        "health",
        "capital",
        "ventures",
        "holdings",
        "industrial",
        "robotics",
        "security",
        "networks",
        "solutions",
        "services",
        "consulting",
        "analytics",
        "telecom",
        "electronics",
        "instruments",
        "medical",
        "energy",
        "solar",
        "green",
        "blue",
        "red",
        "gold",
        "silver",
        "first",
        "best",
        "top",
        "new",
        "one",
        "two",
        "abc",
        "meta",
        "open",
        "ai",
        "ml",
        "iot",
        "saas",
        "paas",
        "iaas",
        "home",
        "online",
        "world",
        "union",
        "united",
        "inter",
        "micro",
        "nano",
        "cybersec",
        "fintech",
        "medtech",
        "biotech",
        "agtech",
        "edtech",
        "hightech",
        "games",
        "gaming",
        "network",
        "system",
        "solution",
        "service",
        "company",
        "corp",
        "info",
        "team",
        "work",
        "jobs",
        "test",
        "demo",
        "mail",
        "search",
        "market",
        "power",
        "point",
        "wave",
        "line",
        "flow",
        "mind",
        "trust",
        "safe",
        "shield",
        "guard",
        "spark",
        "swift",
        "scale",
        "stack",
        "block",
        "chain",
        "crypto",
        "quantum",
        "neural",
        "vector",
        "vertex",
        "pixel",
        "pulse",
        "nova",
        "apex",
        "aura",
        "axis",
        "base",
        "bridge",
        "clear",
        "connect",
        "direct",
        "focus",
        "force",
        "fusion",
        "future",
        "genius",
        "grid",
        "insight",
        "matrix",
        "nexus",
        "orbit",
        "pilot",
        "radar",
        "rapid",
        "sense",
        "shift",
        "signal",
        "solid",
        "space",
        "speed",
        "sphere",
        "studio",
        "super",
        "target",
        "terra",
        "trade",
        "ultra",
        "unity",
        "value",
        "virtual",
        "voice",
        "zero",
        "secure",
        "unique",
        "impact",
        "blockchain",
        "stability",
        "eagle",
        "neuron",
        "algorithm",
        "skyline",
        "panorama",
        "beam",
        "lavi",
        "daniel",
        "triton",
        "sonar",
        "ivory",
        "millennium",
        "horizon",
        "beacon",
        "catalyst",
        "compass",
        "crest",
        "crown",
        "echo",
        "ember",
        "forge",
        "genesis",
        "harbor",
        "helix",
        "icon",
        "ignite",
        "kinetic",
        "legend",
        "lumen",
        "meridian",
        "mosaic",
        "nimbus",
        "origin",
        "paragon",
        "peak",
        "phoenix",
        "pinnacle",
        "prism",
        "quest",
        "radiant",
        "ridge",
        "sage",
        "summit",
        "synergy",
        "titan",
        "vanguard",
        "velocity",
        "vivid",
        "zenith",
        "israeltech",
        "advanced",
        "innovative",
        "innovation",
        "integrated",
        "international",
        "management",
        "research",
        "development",
        "engineering",
        "scientific",
        "interactive",
        "communications",
        "communication",
        "information",
        "applications",
        "application",
        "computing",
        "computers",
        "computer",
        "automation",
        "robotics",
        "semiconductors",
        "semiconductor",
        "optics",
        "electrooptics",
        "israel",
    }
)

TRAILING_INDUSTRY_WORDS = frozenset(
    {
        "israel",
        "israeli",
        "r&d",
        "research",
        "and",
        "development",
        "software",
        "technologies",
        "technology",
        "tech",
        "systems",
        "system",
        "solutions",
        "solution",
        "labs",
        "lab",
        "cyber",
        "cybersecurity",
        "security",
        "data",
        "robotics",
        "medical",
        "telecom",
        "telecommunications",
        "networks",
        "network",
        "semiconductors",
        "semiconductor",
        "digital",
        "cloud",
        "games",
        "gaming",
        "interactive",
        "ventures",
        "group",
        "holdings",
        "holding",
        "services",
        "service",
        "consulting",
        "analytics",
        "electronics",
        "electronic",
        "instruments",
        "computers",
        "computer",
        "information",
        "applications",
        "application",
        "industry",
        "industries",
        "international",
        "global",
        "communications",
        "communication",
        "engineering",
        "automation",
        "center",
        "centre",
        "company",
        "israel",
        "products",
        "devices",
        "device",
        "diagnostics",
        "bio",
        "biotech",
        "medtech",
        "ai",
        "online",
        "media",
        "mobile",
        "web",
        "internet",
        "platform",
        "platforms",
        "enterprises",
        "enterprise",
        "innovation",
        "innovations",
        "scientific",
        "science",
        "sciences",
        "optical",
        "optics",
        "energy",
        "power",
        "management",
        "investments",
        "investment",
        "capital",
        "trading",
        "marketing",
        "projects",
        "advanced",
        "integrated",
    }
)

NAME_STOPWORDS = frozenset(
    {
        "ltd",
        "limited",
        "inc",
        "incorporated",
        "corp",
        "corporation",
        "llc",
        "llp",
        "lp",
        "plc",
        "co",
        "company",
        "bm",
        "the",
        "and",
        "of",
        "for",
        "in",
        "israel",
        "israeli",
        "r&d",
        "rd",
        "research",
        "development",
        "group",
        "holdings",
        "holding",
        "international",
        "global",
        "technologies",
        "technology",
        "tech",
        "software",
        "systems",
        "system",
        "solutions",
        "solution",
        "services",
        "service",
        "labs",
        "lab",
        "digital",
        "data",
        "cyber",
        "security",
        "networks",
        "network",
        "communications",
        "communication",
        "information",
        "applications",
        "application",
        "computers",
        "computer",
        "electronics",
        "electronic",
        "instruments",
        "medical",
        "robotics",
        "automation",
        "engineering",
        "consulting",
        "analytics",
        "industry",
        "industries",
        "industrial",
        "semiconductors",
        "semiconductor",
        "cloud",
        "telecom",
        "telecommunications",
        "ventures",
        "capital",
        "investments",
        "interactive",
        "media",
        "mobile",
        "web",
        "online",
        "games",
        "gaming",
        "advanced",
        "integrated",
        "scientific",
        "center",
        "centre",
        "בעמ",
        "חלצ",
        "ישראל",
        "טכנולוגיות",
        "טכנולוגיה",
        "תוכנה",
        "מערכות",
        "מידע",
        "פיתוח",
        "מחקר",
        "פתרונות",
        "שירותים",
        "שרותים",
        "מחשבים",
        "תקשורת",
        "סייבר",
        "דיגיטל",
        "קבוצת",
        "חברה",
        "אחזקות",
        "השקעות",
    }
)

ISRAEL_SIGNALS = (
    "israel",
    "tel aviv",
    "tel-aviv",
    "herzliya",
    "haifa",
    "jerusalem",
    "ramat gan",
    "ramat-gan",
    "petah tikva",
    "petah-tikva",
    "ra'anana",
    "raanana",
    "netanya",
    "kfar saba",
    "yokneam",
    "rehovot",
    "beer sheva",
    "be'er sheva",
    "caesarea",
    "hod hasharon",
    "modiin",
    "modi'in",
    "holon",
    "bnei brak",
    "rishon lezion",
    "yavne",
    "nes ziona",
    "ness ziona",
    "rosh haayin",
    "migdal haemek",
    "karmiel",
    "ramat hasharon",
    "givatayim",
    "airport city",
    "+972",
)

TECH_CONTEXT_WORDS = (
    "software",
    "technology",
    "technologies",
    "platform",
    "saas",
    "cloud",
    "cyber",
    "security",
    "data",
    "analytics",
    "enterprise",
    "api",
    "developer",
    "developers",
    "solution",
    "solutions",
    "system",
    "systems",
    "ai",
    "machine learning",
    "robotics",
    "hardware",
    "semiconductor",
    "medical device",
    "medtech",
    "biotech",
    "fintech",
    "telecom",
    "network",
    "automation",
    "engineering",
    "r&d",
    "company",
    "about us",
    "careers",
    "products",
    "תוכנה",
    "טכנולוגיה",
    "מערכות",
    "פתרונות",
)

PARKED_MARKERS = (
    "godaddy",
    "sedo",
    "hugedomains",
    "dan.com",
    "afternic",
    "domain is for sale",
    "buy this domain",
    "this domain may be for sale",
    "this domain is for sale",
    "parked free",
    "domain parking",
    "parked domain",
    "under construction",
    "default web site page",
    "index of /",
    "apache2 ubuntu default",
    "welcome to nginx",
    "just a moment...",
    "attention required! | cloudflare",
    "access denied",
    "403 forbidden",
    "404 not found",
    "page not found",
    "site not found",
    "expired domain",
    "domain has expired",
    "renew your domain",
    "account suspended",
    "website coming soon",
    "this site can’t be reached",
    "this site can't be reached",
    "error 404",
    "error 403",
    "error 500",
    "bad gateway",
    "welcome to the home of",
    "upload your website into the public_html",
    "this domain is registered",
    "domain is registered",
    "atom.com",
    "squadhelp",
    "brandbucket",
    "brandpa",
    "this domain is available",
)

PARKED_HOST_DOMAINS = frozenset(
    {
        "sedoparking.com",
        "hugedomains.com",
        "dan.com",
        "afternic.com",
        "bodis.com",
        "parkingcrew.net",
        "atom.com",
        "squadhelp.com",
        "brandbucket.com",
        "brandpa.com",
        "sav.com",
        "porkbun.com",
        "dynadot.com",
        "epik.com",
    }
)

_CAREER_URL_KEYWORD_RE = re.compile(
    r"(?:career|job|join|hiring|vacanc|position|employ|talent|work[-_]?with|open[-_]?role|קריירה|דרושים|משרות)",
    re.IGNORECASE,
)

ATS_DOMAIN_PATTERNS = (
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "boards.eu.greenhouse.io",
    "job-boards.eu.greenhouse.io",
    "jobs.lever.co",
    "jobs.eu.lever.co",
    "comeet.com/jobs",
    "comeet.co/jobs",
    "jobs.ashbyhq.com",
    "apply.workable.com",
    "breezy.hr",
    "recruitee.com",
    "careers.smartrecruiters.com",
    "myworkdayjobs.com",
    "careers.hibob.com",
    "bamboohr.com/careers",
    "icims.com",
    "jobs.jobvite.com",
    "applytojob.com",
    "pinpointhq.com",
    "ats.rippling.com",
    "personio.de",
    "personio.com",
    "teamtailor.com",
    "sparkhire.com",
    "talentlyft.com",
    "jobs.eu.ashbyhq.com",
    "jobylon.com",
    "careerpuck.com",
    "homerun.co",
)

CAREER_PATH_SEGMENTS = frozenset(
    {
        "careers",
        "career",
        "jobs",
        "job",
        "join-us",
        "join_us",
        "joinus",
        "work-with-us",
        "work_with_us",
        "open-positions",
        "open_positions",
        "open-roles",
        "open_roles",
        "vacancies",
        "hiring",
        "we-are-hiring",
        "opportunities",
        "positions",
        "דרושים",
        "קריירה",
        "משרות",
    }
)

CAREER_ANCHOR_RE = re.compile(
    r"(?:^|\b)(?:careers?|jobs?|join\s+us|join\s+our\s+team|we['’]?re\s+hiring|"
    r"open\s+positions?|open\s+roles?|work\s+with\s+us|vacancies|job\s+openings?|"
    r"see\s+open\s+roles?|view\s+jobs?|current\s+openings?)(?:\b|$)|"
    r"(?:קריירה|דרושים|משרות(?:\s+פתוחות)?|הצטרפו\s+אלינו)",
    re.IGNORECASE,
)

CAREER_PAGE_CONTENT_SIGNALS = (
    "career",
    "careers",
    "open positions",
    "open roles",
    "join our team",
    "join us",
    "apply now",
    "vacancies",
    "we're hiring",
    "we are hiring",
    "job openings",
    "current openings",
    "send your cv",
    "submit your cv",
    "resume",
    "קריירה",
    "דרושים",
    "משרות",
    "שלח קורות חיים",
    "קורות חיים",
)

BAD_LINK_PATH_RE = re.compile(
    r"/(?:blog|news|press|articles?|privacy|terms|legal|cookies?|gdpr|"
    r"login|signin|sign-in|signup|sign-up|cart|checkout|support|help|faq|"
    r"docs|documentation|pricing|investors?|events?|webinars?|whitepapers?)(?:/|$)",
    re.IGNORECASE,
)

TRACKING_QUERY_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "source",
        "gh_src",
    }
)

_EMBEDDED_DOMAIN_RE = re.compile(
    r"(?<![a-zA-Z0-9-])([a-zA-Z0-9][a-zA-Z0-9-]{1,40}\.(?:com|io|ai|co\.il|net|org|dev|app|tech|cloud|co))(?![a-zA-Z0-9])",
    re.IGNORECASE,
)
_HE_LEGAL_RE = re.compile(r'(?:בע"מ|בע~מ|בע״מ|בע\'מ|בעמ|חל"צ|חל~צ|חל״צ|חלצ)(?=\s|$|[.,])')
_EN_LEGAL_RE = re.compile(
    r"\b(?:ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|llc\.?|llp\.?|lp\.?|"
    r"plc\.?|b\.m\.?|l\.t\.d\.?|p\.b\.c\.?|co\.?|holdings?\s+ltd\.?|group\s+ltd\.?)\b",
    re.IGNORECASE,
)
_PAREN_RE = re.compile(r"\([^)]*\)")
_HEBREW_CHAR_RE = re.compile(r"[\u0590-\u05ff]")
_MULTI_PART_TLDS = (".co.il", ".org.il", ".ac.il", ".gov.il", ".co.uk", ".org.uk", ".com.au", ".co.jp")

_TLS_CONTEXT = ssl.create_default_context()


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class CareerLookupResult:
    company_number: str
    name_he: str
    name_en: str
    career_page_url: str
    company_website: str
    source: str
    confidence: str
    checked_at: str
    note: str = ""


@dataclass(frozen=True)
class BrandCandidate:
    slug: str
    is_shortened: bool
    embedded_domain: str = ""


# ---------------------------------------------------------------------------
# Helpers: Dates, URLs, Domains
# ---------------------------------------------------------------------------

def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_host(url: str) -> str:
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url if "://" in url else f"https://{url}")
        host = (parsed.hostname or "").lower().strip(".")
        return host
    except ValueError:
        return ""


def _root_domain(host: str) -> str:
    host = (host or "").lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return ""
    for suffix in _MULTI_PART_TLDS:
        if host.endswith(suffix):
            base = host[: -len(suffix)]
            parts = base.split(".")
            if parts:
                return parts[-1] + suffix
            return host
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def _is_domain_in_set(host: str, domain_set: frozenset[str]) -> bool:
    host = (host or "").lower().strip(".")
    if not host:
        return False
    for d in domain_set:
        if host == d or host.endswith("." + d):
            return True
    return False


def _is_valid_http_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme in ("http", "https") and bool(parsed.netloc) and "." in parsed.netloc


def clean_url(url: str) -> str:
    """Normalize URL and strip common tracking query parameters."""
    if not url:
        return ""
    url = url.strip()
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    query_items = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
    filtered_q = [
        (k, v)
        for k, v in query_items
        if k.lower() not in TRACKING_QUERY_PARAMS and not k.lower().startswith("utm_")
    ]
    new_query = urllib.parse.urlencode(filtered_q, doseq=True)
    # Keep hash only for SPA career routes like #/careers
    fragment = parsed.fragment if any(seg in parsed.fragment.lower() for seg in ("career", "job", "position", "role")) else ""
    cleaned = urllib.parse.urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, fragment)
    )
    return cleaned


def _normalize_website_seed(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    if not _is_valid_http_url(url):
        return ""
    host = _extract_host(url)
    if _is_domain_in_set(host, EXCLUDED_WEBSITE_DOMAINS):
        return ""
    return clean_url(url)


def _ats_root_career_url(url: str) -> str:
    """Strip single job posting suffixes from ATS apply_urls to get the company career board URL."""
    url = clean_url(url)
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return ""
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    parts = [p for p in path.split("/") if p]

    # Ignore non-company aggregator URLs
    if _is_domain_in_set(host, frozenset({"linkedin.com", "goozali.com", "indeed.com", "glassdoor.com"})):
        return ""

    # Comeet: /jobs/{company}/{uid}[/{title}/{job_id}]
    if host.endswith(("comeet.com", "comeet.co")) and len(parts) >= 2 and parts[0].lower() == "jobs":
        keep = parts[:3] if len(parts) >= 3 and re.fullmatch(r"[A-Za-z0-9]{1,4}\.[A-Za-z0-9]{2,5}", parts[2]) else parts[:2]
        return f"https://www.comeet.com/{'/'.join(keep)}"

    # Greenhouse: /company/jobs/12345 -> /company
    if host.endswith("greenhouse.io") and parts:
        return f"https://job-boards.greenhouse.io/{parts[0]}"

    # Lever: /company/uuid -> /company
    if host.endswith("lever.co") and parts:
        return f"https://{host}/{parts[0]}"

    # Ashby: /company/uuid -> /company
    if host.endswith("ashbyhq.com") and parts:
        return f"https://jobs.ashbyhq.com/{parts[0]}"

    # Workable: /company/j/ID -> /company/
    if host == "apply.workable.com" and parts:
        return f"https://apply.workable.com/{parts[0]}/"

    # SmartRecruiters: /Company/12345 -> /Company
    if host == "careers.smartrecruiters.com" and parts:
        return f"https://careers.smartrecruiters.com/{parts[0]}"

    # HiBob: company.careers.hibob.com/jobs/... -> company.careers.hibob.com/
    if host.endswith("careers.hibob.com"):
        return f"https://{host}/"

    # Workday: company.wdX.myworkdayjobs.com/.../job/... -> root board
    if host.endswith("myworkdayjobs.com"):
        if "job" in [p.lower() for p in parts]:
            idx = [p.lower() for p in parts].index("job")
            base_path = "/".join(parts[:idx])
            return f"https://{host}/{base_path}" if base_path else f"https://{host}/"
        return f"https://{host}{path}"

    # Generic company careers subdomain or /careers path
    if host.startswith(("careers.", "jobs.")):
        return f"https://{host}/"
    for idx, p in enumerate(parts):
        if p.lower() in CAREER_PATH_SEGMENTS:
            return f"{parsed.scheme}://{parsed.netloc}/{'/'.join(parts[: idx + 1])}"

    return ""


# ---------------------------------------------------------------------------
# Row Filtering & Name Normalization
# ---------------------------------------------------------------------------

def is_high_signal_row(
    row: dict[str, str],
    *,
    min_confidence: str = "high",
    min_report_year: int = 2024,
    include_violating: bool = False,
) -> bool:
    """Return True if a row passes the target enrichment filter."""
    conf = (row.get(COL_CONFIDENCE) or "").strip().lower()
    if min_confidence == "high" and conf != "high":
        return False
    if min_confidence == "medium" and conf not in ("high", "medium"):
        return False

    if not include_violating and (row.get(COL_VIOLATING) or "").strip():
        return False

    if min_report_year > 0:
        yr_str = (row.get(COL_LAST_REPORT_YEAR) or "").strip()
        if not yr_str.isdigit() or int(yr_str) < min_report_year:
            return False

    return True


def normalize_company_name_en(name: str) -> str:
    """Normalize an English company name for exact cross-referencing."""
    if not name:
        return ""
    s = name.strip().lower()
    s = _PAREN_RE.sub(" ", s)
    s = s.replace("&", " and ")
    s = _EN_LEGAL_RE.sub(" ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def normalize_company_name_he(name: str) -> str:
    """Normalize a Hebrew company name for exact cross-referencing."""
    if not name:
        return ""
    s = name.strip()
    s = _PAREN_RE.sub(" ", s)
    s = _HE_LEGAL_RE.sub(" ", s)
    s = re.sub(r"[~\"'״׳`.,()\[\]/\\\-]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def _normalize_lookup_key_en(name: str) -> str:
    """Tight alphanumeric lookup key for matching company names across datasets."""
    s = normalize_company_name_en(name)
    tokens = [t for t in s.split() if t not in {"the", "and", "israel", "israeli"}]
    return "".join(tokens)


def extract_distinctive_tokens(name_en: str, name_he: str = "") -> list[str]:
    """Extract distinctive brand tokens from English and Hebrew company names."""
    tokens: list[str] = []
    seen: set[str] = set()

    if name_en:
        cleaned = _PAREN_RE.sub(" ", name_en.lower())
        cleaned = _EN_LEGAL_RE.sub(" ", cleaned)
        for tok in re.split(r"[^a-z0-9]+", cleaned):
            if len(tok) >= 3 and tok not in NAME_STOPWORDS and not tok.isdigit() and tok not in seen:
                seen.add(tok)
                tokens.append(tok)

    if name_he:
        cleaned_he = _PAREN_RE.sub(" ", name_he)
        cleaned_he = _HE_LEGAL_RE.sub(" ", cleaned_he)
        for tok in re.split(r"[^\u0590-\u05ff0-9]+", cleaned_he):
            tok_l = tok.lower()
            if len(tok_l) >= 3 and tok_l not in NAME_STOPWORDS and not tok_l.isdigit() and tok_l not in seen:
                seen.add(tok_l)
                tokens.append(tok_l)

    return tokens


def generate_brand_candidates(name_en: str, max_candidates: int = 3) -> list[BrandCandidate]:
    """Generate up to `max_candidates` prioritized BrandCandidates from an English company name.

    Enforces the strict generic-slug and minimum-length blocklist.
    """
    if not name_en or not name_en.strip():
        return []

    raw = name_en.strip()
    candidates: list[BrandCandidate] = []
    seen_slugs: set[str] = set()
    seen_domains: set[str] = set()

    # 1. Detect embedded domain first (e.g., WIX.COM LTD, MONDAY.COM, ANY.DO, FOO.AI)
    dom_match = _EMBEDDED_DOMAIN_RE.search(raw)
    if dom_match:
        dom = dom_match.group(1).lower()
        slug = dom.split(".")[0]
        if dom not in seen_domains and len(slug) >= 2:
            seen_domains.add(dom)
            seen_slugs.add(slug)
            candidates.append(BrandCandidate(slug=slug, is_shortened=False, embedded_domain=dom))

    # Strip parenthetical notes & legal suffixes
    cleaned = _PAREN_RE.sub(" ", raw)
    cleaned = _EN_LEGAL_RE.sub(" ", cleaned)
    # Remove trailing embedded TLD if already captured
    if dom_match:
        cleaned = re.sub(re.escape(dom_match.group(1)), dom_match.group(1).split(".")[0], cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.replace("&", " ")
    # Normalize punctuation while preserving hyphens between alphanums
    cleaned = re.sub(r"[^a-zA-Z0-9\s-]", " ", cleaned)
    raw_words = [w.lower() for w in cleaned.split() if w.strip("-")]

    def _add(slug: str, is_shortened: bool, parts: list[str] | None = None) -> None:
        slug = slug.strip("-").lower()
        if not slug or slug in seen_slugs:
            return
        compact = slug.replace("-", "")
        if len(compact) < 4 or len(slug) > 60:
            return
        if compact in GENERIC_SLUG_BLOCKLIST or slug in GENERIC_SLUG_BLOCKLIST:
            return
        if compact.isdigit():
            return
        if parts and all(
            p.replace("-", "") in GENERIC_SLUG_BLOCKLIST or p.replace("-", "") in TRAILING_INDUSTRY_WORDS
            for p in parts
        ):
            return
        seen_slugs.add(slug)
        candidates.append(BrandCandidate(slug=slug, is_shortened=is_shortened))

    # 2. Compute full brand & core brand (stripping trailing industry words / "ISRAEL" / "R&D")
    has_real_word = any(len(w.replace("-", "")) >= 3 for w in raw_words)
    core_words = list(raw_words)
    while core_words and (core_words[-1].replace("-", "") in TRAILING_INDUSTRY_WORDS or core_words[-1] in ("r", "d")):
        core_words.pop()
    while core_words and core_words[0] == "the":
        core_words.pop(0)

    if core_words and core_words != raw_words and any("-" in w for w in core_words):
        # For hyphenated core brands like "LOG-ON SOFTWARE LTD.", prefer "log-on" and "logon" first
        _add("-".join(core_words), is_shortened=True, parts=core_words)
        _add("".join(w.replace("-", "") for w in core_words), is_shortened=True, parts=core_words)
        if has_real_word:
            _add("".join(w.replace("-", "") for w in raw_words), is_shortened=False, parts=raw_words)
    else:
        if has_real_word:
            joined_full = "".join(w.replace("-", "") for w in raw_words)
            if any("-" in w for w in raw_words):
                _add("-".join(raw_words), is_shortened=False, parts=raw_words)
            _add(joined_full, is_shortened=False, parts=raw_words)
        if core_words and core_words != raw_words:
            core_joined = "".join(w.replace("-", "") for w in core_words)
            _add(core_joined, is_shortened=True, parts=core_words)
            if len(core_words) == 2 and all(len(w) >= 2 for w in core_words):
                _add("-".join(core_words), is_shortened=True, parts=core_words)

    return candidates[:max_candidates]


# ---------------------------------------------------------------------------
# Stage 1: Local Cross-Reference Indexes
# ---------------------------------------------------------------------------

def _load_jobs_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        for key in ("jobs", "data", "items"):
            val = data.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
    return []


def build_local_indexes(
    *,
    goozali_jobs_path: Path = DEFAULT_GOOZALI_JOBS_PATH,
    linkedin_jobs_path: Path = DEFAULT_LINKEDIN_JOBS_PATH,
    intl_csv_path: Path = DEFAULT_INTL_CSV_PATH,
) -> dict[str, Any]:
    """Load local jobs and international companies cross-reference maps."""
    local_careers_by_key: dict[str, str] = {}
    for jobs_path in (goozali_jobs_path, linkedin_jobs_path):
        for job in _load_jobs_list(jobs_path):
            company = str(job.get("company") or job.get("company_name") or "").strip()
            apply_url = str(job.get("apply_url") or job.get("career_url") or "").strip()
            if not company or not apply_url:
                continue
            career_root = _ats_root_career_url(apply_url)
            if not career_root:
                continue
            key = _normalize_lookup_key_en(company)
            if key and key not in local_careers_by_key:
                local_careers_by_key[key] = career_root

    intl_by_number: dict[str, dict[str, str]] = {}
    intl_ciks: list[str] = []
    seen_ciks: set[str] = set()
    if intl_csv_path.exists():
        try:
            with intl_csv_path.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    if (row.get("has_israel_entity") or "").strip().lower() != "yes":
                        continue
                    num = (row.get("israel_company_number") or "").strip()
                    if not num:
                        continue
                    cik_raw = (row.get("cik") or "").strip()
                    cik_padded = cik_raw.zfill(10) if cik_raw.isdigit() else ""
                    website_seed = _normalize_website_seed(row.get("website") or "")
                    intl_by_number[num] = {
                        "company_name": (row.get("company_name") or "").strip(),
                        "cik": cik_padded,
                        "website": website_seed,
                    }
                    if cik_padded and not website_seed and cik_padded not in seen_ciks:
                        seen_ciks.add(cik_padded)
                        intl_ciks.append(cik_padded)
        except OSError:
            pass

    return {
        "local_careers_by_key": local_careers_by_key,
        "intl_by_number": intl_by_number,
        "intl_ciks": intl_ciks,
    }


# ---------------------------------------------------------------------------
# Stage 2: Wikidata Official Website Bulk Index
# ---------------------------------------------------------------------------

def _sparql_query(query: str, timeout: int = 30) -> list[dict[str, Any]]:
    url = f"{WIKIDATA_SPARQL_URL}?format=json&query={urllib.parse.quote(query)}"
    req = urllib.request.Request(url, headers=API_HEADERS)
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                bindings = payload.get("results", {}).get("bindings", [])
                return bindings if isinstance(bindings, list) else []
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            if attempt == 0:
                time.sleep(1.5)
                continue
            return []
    return []


def load_or_fetch_wikidata_index(
    *,
    cache_path: Path = DEFAULT_WIKIDATA_CACHE_PATH,
    intl_ciks: list[str] | None = None,
    refresh: bool = False,
) -> dict[str, dict[str, str]]:
    """Fetch and cache Wikidata official websites for Israeli companies and matched US CIKs."""
    if not refresh and cache_path.exists():
        age = time.time() - cache_path.stat().st_mtime
        if age < WIKIDATA_CACHE_MAX_AGE_SECONDS:
            try:
                cached = json.loads(cache_path.read_text(encoding="utf-8"))
                if isinstance(cached, dict) and "by_en_key" in cached and "by_cik" in cached:
                    return cached
            except (OSError, json.JSONDecodeError):
                pass

    by_en_key: dict[str, str] = {}
    by_he_key: dict[str, str] = {}
    by_cik: dict[str, str] = {}

    # Query 1: Israeli organizations/companies with official website P856
    q_il = """SELECT ?item ?itemLabel ?heLabel ?website WHERE {
  VALUES ?type { wd:Q4830453 wd:Q6881511 wd:Q891723 wd:Q783794 wd:Q161726 wd:Q134161 }
  ?item wdt:P31 ?type ;
        wdt:P17 wd:Q801 ;
        wdt:P856 ?website .
  OPTIONAL { ?item rdfs:label ?itemLabel . FILTER(LANG(?itemLabel) = "en") }
  OPTIONAL { ?item rdfs:label ?heLabel . FILTER(LANG(?heLabel) = "he") }
}"""
    rows_il = _sparql_query(q_il, timeout=35)
    for row in rows_il:
        website = _normalize_website_seed(row.get("website", {}).get("value", ""))
        if not website:
            continue
        en_label = row.get("itemLabel", {}).get("value", "")
        he_label = row.get("heLabel", {}).get("value", "")
        if en_label:
            en_key = _normalize_lookup_key_en(en_label)
            if en_key and en_key not in by_en_key:
                by_en_key[en_key] = website
        if he_label:
            he_key = normalize_company_name_he(he_label)
            if he_key and he_key not in by_he_key:
                by_he_key[he_key] = website

    # Query 2: Multinational parents matched by SEC CIK (wdt:P5531)
    ciks = [c.zfill(10) for c in (intl_ciks or []) if c.isdigit()]
    for i in range(0, len(ciks), 80):
        chunk = ciks[i : i + 80]
        values_str = " ".join(f'"{c}"' for c in chunk)
        q_cik = f"""SELECT ?cik ?website WHERE {{
  VALUES ?cik {{ {values_str} }}
  ?item wdt:P5531 ?cik ;
        wdt:P856 ?website .
}}"""
        rows_cik = _sparql_query(q_cik, timeout=30)
        for row in rows_cik:
            cik = row.get("cik", {}).get("value", "").strip().zfill(10)
            website = _normalize_website_seed(row.get("website", {}).get("value", ""))
            if cik and website and cik not in by_cik:
                by_cik[cik] = website

    index_data: dict[str, Any] = {
        "fetched_at": _utc_now_iso(),
        "by_en_key": by_en_key,
        "by_he_key": by_he_key,
        "by_cik": by_cik,
        "stats": {
            "il_rows": len(rows_il),
            "en_keys": len(by_en_key),
            "he_keys": len(by_he_key),
            "ciks": len(by_cik),
        },
    }
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps(index_data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return index_data


# ---------------------------------------------------------------------------
# Stage 3: HTML Parsing, HTTP Fetching & Verification
# ---------------------------------------------------------------------------

@dataclass
class ParsedPage:
    url: str
    status: int
    title: str
    og_site_name: str
    og_title: str
    meta_description: str
    h1_text: str
    body_text: str
    links: list[tuple[str, str]]  # (href, anchor_text)


class _PageParser(HTMLParser):
    """Lightweight stdlib HTML parser extracting metadata, body snippet, and links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._ignore_depth = 0
        self._in_title = False
        self._in_h1 = False
        self._in_a = False
        self._current_href = ""
        self._current_a_parts: list[str] = []
        self._title_parts: list[str] = []
        self._h1_parts: list[str] = []
        self._body_parts: list[str] = []
        self._body_len = 0
        self.og_site_name = ""
        self.og_title = ""
        self.meta_description = ""
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg"):
            self._ignore_depth += 1
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self._in_title = True
        elif t == "h1":
            self._in_h1 = True
        elif t == "meta":
            prop = attr_map.get("property", "").lower()
            name = attr_map.get("name", "").lower()
            content = attr_map.get("content", "").strip()
            if content:
                if prop == "og:site_name" and not self.og_site_name:
                    self.og_site_name = content
                elif prop == "og:title" and not self.og_title:
                    self.og_title = content
                elif name == "description" and not self.meta_description:
                    self.meta_description = content
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href:
                self._in_a = True
                self._current_href = href
                self._current_a_parts = []
                # Also check aria-label / title as anchor text fallback
                aria = attr_map.get("aria-label", "").strip()
                if aria:
                    self._current_a_parts.append(aria)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg") and self._ignore_depth > 0:
            self._ignore_depth -= 1
            return
        if t == "title":
            self._in_title = False
        elif t == "h1":
            self._in_h1 = False
        elif t == "a" and self._in_a:
            anchor = " ".join("".join(self._current_a_parts).split())
            self.links.append((self._current_href, anchor))
            self._in_a = False
            self._current_href = ""
            self._current_a_parts = []

    def handle_data(self, data: str) -> None:
        if self._ignore_depth > 0 or not data:
            return
        if self._in_title:
            self._title_parts.append(data)
        if self._in_h1:
            self._h1_parts.append(data)
        if self._in_a:
            self._current_a_parts.append(data)
        if self._body_len < MAX_BODY_TEXT_CHARS:
            chunk = data[: MAX_BODY_TEXT_CHARS - self._body_len]
            self._body_parts.append(chunk)
            self._body_len += len(chunk)

    def to_parsed_page(self, url: str, status: int) -> ParsedPage:
        return ParsedPage(
            url=url,
            status=status,
            title=" ".join("".join(self._title_parts).split()),
            og_site_name=" ".join(self.og_site_name.split()),
            og_title=" ".join(self.og_title.split()),
            meta_description=" ".join(self.meta_description.split()),
            h1_text=" ".join("".join(self._h1_parts).split()),
            body_text=" ".join("".join(self._body_parts).split()),
            links=self.links,
        )


def _fetch_html(url: str, *, timeout: int = HTTP_TIMEOUT_SECONDS) -> tuple[int, str, str]:
    """Fetch a URL and return (status_code, final_url, html_text).

    Returns (0, url, '') on network/DNS/TLS errors.
    """
    req = urllib.request.Request(url, headers=BROWSER_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            status = getattr(resp, "status", 200) or 200
            final_url = resp.geturl() or url
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if content_type and ("html" not in content_type and "xhtml" not in content_type):
                return status, final_url, ""
            raw = resp.read(MAX_HTML_BYTES)
            charset = resp.headers.get_content_charset() or "utf-8"
            try:
                text = raw.decode(charset, errors="replace")
            except (LookupError, UnicodeDecodeError):
                text = raw.decode("utf-8", errors="replace")
            return status, final_url, text
    except urllib.error.HTTPError as exc:
        final_url = exc.geturl() or url
        return int(exc.code), final_url, ""
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError, UnicodeDecodeError, ValueError):
        return 0, url, ""


def _fetch_json(url: str, *, timeout: int = HTTP_TIMEOUT_SECONDS) -> tuple[int, Any]:
    req = urllib.request.Request(url, headers=API_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            status = getattr(resp, "status", 200) or 200
            raw = resp.read(MAX_HTML_BYTES)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            return status, data
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError, json.JSONDecodeError, ValueError):
        return 0, None


def _parse_html(html_text: str, final_url: str, status: int) -> ParsedPage:
    parser = _PageParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass
    return parser.to_parsed_page(url=final_url, status=status)


def _dns_resolves(domain: str) -> bool:
    domain = (domain or "").strip().strip(".")
    if not domain or len(domain) > 253:
        return False
    if any(not label or len(label) > 63 for label in domain.split(".")):
        return False
    try:
        socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
        return True
    except (OSError, UnicodeError, ValueError):
        return False


def is_parked_or_error_page(title: str, text: str, final_url: str = "") -> bool:
    """Detect parked, for-sale, Cloudflare challenge, or generic error pages."""
    combined_head = f"{title} {text[:2500]}".lower()
    if any(marker in combined_head for marker in PARKED_MARKERS):
        return True
    if final_url:
        host = _extract_host(final_url)
        if _is_domain_in_set(host, PARKED_HOST_DOMAINS):
            return True
        # Minimal placeholder page whose title is literally just the hostname
        bare_host = host[4:] if host.startswith("www.") else host
        t_low = (title or "").strip().lower()
        if t_low and bare_host and t_low in (host, bare_host) and len((text or "").strip()) < 250:
            return True
    return False


def _token_in_text(token: str, text: str) -> bool:
    if not token or not text:
        return False
    if _HEBREW_CHAR_RE.search(token):
        return token in text
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", text))


def verify_homepage_matches_company(
    page: ParsedPage,
    name_en: str,
    name_he: str,
    slug: str,
    is_shortened: bool,
    domain: str,
) -> bool:
    """Verify a DNS-guessed homepage actually belongs to the target company."""
    if is_parked_or_error_page(page.title, page.body_text, page.url):
        return False

    meta_blob = f"{page.title} {page.og_site_name} {page.og_title} {page.h1_text}".lower()
    full_blob = f"{meta_blob} {page.meta_description.lower()} {page.body_text[:6000].lower()}"
    if not full_blob.strip():
        return False

    distinctive = extract_distinctive_tokens(name_en, name_he)
    slug_compact = slug.replace("-", "").lower()

    meta_hits = sum(1 for t in distinctive if _token_in_text(t, meta_blob))
    full_hits = sum(1 for t in distinctive if _token_in_text(t, full_blob))

    meta_compact = re.sub(r"[^a-z0-9\u0590-\u05ff]+", "", meta_blob)
    slug_in_meta = len(slug_compact) >= 4 and (slug.lower() in meta_blob or slug_compact in meta_compact)

    # Guard against cross-domain redirects to unrelated marketing/solution pages
    # (e.g., tbmsoftware.com -> costperform.com/solutions/technology-business-management/)
    final_parsed = urllib.parse.urlparse(page.url or "")
    final_root = _root_domain(_extract_host(page.url))
    origin_root = _root_domain(domain)
    if final_root and origin_root and final_root != origin_root:
        final_segs = [s for s in (final_parsed.path or "").lower().split("/") if s]
        # Reject deep product/article landing pages on a different domain
        if len(final_segs) > 2:
            return False
        title_site = f"{page.title} {page.og_site_name}".lower()
        title_site_compact = re.sub(r"[^a-z0-9\u0590-\u05ff]+", "", title_site)
        slug_in_title = len(slug_compact) >= 4 and (slug.lower() in title_site or slug_compact in title_site_compact)
        long_tok_in_title = any(len(t) >= 4 and _token_in_text(t, title_site) for t in distinctive)
        if not (slug_in_title or long_tok_in_title):
            return False

    has_israel_signal = (
        domain.endswith(".co.il")
        or bool(_HEBREW_CHAR_RE.search(full_blob))
        or any(
            (sig in full_blob) if sig.startswith("+") else _token_in_text(sig, full_blob)
            for sig in ISRAEL_SIGNALS
        )
    )
    has_tech_context = any(w in full_blob for w in TECH_CONTEXT_WORDS)

    # 1. .co.il domain with at least one distinctive token or slug match
    if domain.endswith(".co.il"):
        return slug_in_meta or meta_hits >= 1 or (full_hits >= 1 and len(distinctive) >= 1)

    # 2. Full (non-shortened) brand slug
    if not is_shortened:
        if slug_in_meta:
            return True
        if meta_hits >= 1 and (len(distinctive) == 1 or has_tech_context or has_israel_signal):
            return True
        if full_hits >= 2:
            return True
        return False

    # 3. Shortened brand slug -> stricter verification to avoid unrelated global companies
    if has_israel_signal and (slug_in_meta or meta_hits >= 1):
        return True

    full_phrase = normalize_company_name_en(name_en)
    if full_phrase and len(full_phrase.split()) >= 2 and full_phrase in full_blob:
        return True

    if (
        len(slug_compact) >= 8
        and (not final_root or not origin_root or final_root == origin_root)
        and slug_in_meta
        and has_tech_context
    ):
        return True

    return False


# ---------------------------------------------------------------------------
# Stage 4: Career Link Extraction & Path Probing
# ---------------------------------------------------------------------------

def _is_ats_url(url: str) -> bool:
    low = url.lower()
    host = _extract_host(low)
    for pat in ATS_DOMAIN_PATTERNS:
        if "/" in pat:
            if pat in low:
                return True
        elif host == pat or host.endswith("." + pat):
            return True
    return False


def _score_career_link(abs_url: str, anchor: str, site_root: str) -> int:
    """Score a candidate <a href> link as a career page. Higher is better; 0 = ignore."""
    if not _is_valid_http_url(abs_url):
        return 0
    low_url = abs_url.lower()
    parsed = urllib.parse.urlparse(abs_url)
    host = (parsed.hostname or "").lower()
    path = urllib.parse.unquote(parsed.path or "").lower()
    fragment = urllib.parse.unquote(parsed.fragment or "").lower()
    link_root = _root_domain(host)

    # Reject social networks and irrelevant site sections
    if _is_domain_in_set(host, SOCIAL_ONLY_DOMAINS):
        return 0
    if _is_domain_in_set(host, frozenset({"linkedin.com", "wikipedia.org", "github.com", "glassdoor.com", "indeed.com"})):
        return 0
    if BAD_LINK_PATH_RE.search(path) and not _is_ats_url(abs_url):
        return 0

    # Score 100: Direct known ATS domain
    if _is_ats_url(abs_url):
        return 100

    # Same domain or subdomain
    same_org = bool(site_root and link_root == site_root)
    if not same_org:
        return 0

    # Career subdomain (careers.example.com / jobs.example.com)
    if host.startswith(("careers.", "jobs.")):
        return 92

    # Exact path segment match (/careers, /jobs, /join-us, /דרושים, /קריירה)
    path_segments = [s for s in re.split(r"[/]+", path) if s]
    if any(seg in CAREER_PATH_SEGMENTS for seg in path_segments):
        # Penalize very deep individual blog/job posting pages slightly
        return 88 if len(path_segments) <= 3 else 78

    if any(seg in fragment for seg in ("careers", "career", "jobs", "join-us", "קריירה", "דרושים")):
        return 82

    # Clear anchor text match on same domain
    if anchor and CAREER_ANCHOR_RE.search(anchor):
        return 85

    return 0


def extract_career_links(page: ParsedPage) -> list[tuple[int, str]]:
    """Extract and rank candidate career page URLs from a parsed HTML page."""
    site_root = _root_domain(_extract_host(page.url))
    scored: dict[str, int] = {}
    for raw_href, anchor in page.links:
        href = raw_href.strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:", "data:")):
            continue
        if href.startswith("#") and not any(seg in href.lower() for seg in ("career", "job", "position", "role")):
            continue
        abs_url = urllib.parse.urljoin(page.url, href)
        score = _score_career_link(abs_url, anchor, site_root)
        if score <= 0:
            continue
        cleaned = clean_url(abs_url)
        if not cleaned:
            continue
        # Prefer ATS URLs or shorter clean paths
        prev = scored.get(cleaned, 0)
        if score > prev:
            scored[cleaned] = score

    # Sort by score desc, then URL length asc (prefer root /careers over deep posting links)
    ranked = sorted(scored.items(), key=lambda item: (-item[1], len(item[0])))
    return [(score, url) for url, score in ranked]


def _page_has_career_signal(page: ParsedPage) -> bool:
    if is_parked_or_error_page(page.title, page.body_text, page.url):
        return False
    blob = f"{page.title} {page.og_title} {page.h1_text} {page.body_text[:6000]}".lower()
    return any(sig in blob for sig in CAREER_PAGE_CONTENT_SIGNALS)


def discover_career_url_from_website(
    website_url: str,
    *,
    homepage_page: ParsedPage | None = None,
    source_prefix: str = "domain",
) -> tuple[str, str, str]:
    """Given a website URL (and optional already-parsed homepage), find its career URL.

    Returns (career_page_url, verified_website_url, source_label).
    """
    verified_site = clean_url(website_url)
    page = homepage_page
    if page is None:
        status, final_url, html_text = _fetch_html(website_url)
        if status == 0:
            return "", "", ""
        verified_site = clean_url(final_url) or verified_site
        if status == 200 and html_text:
            page = _parse_html(html_text, final_url, status)
            if is_parked_or_error_page(page.title, page.body_text, page.url):
                return "", "", ""
        elif status in (403, 405, 429):
            # Site exists but blocks automated HTML reads — still try careers subdomain/paths?
            pass
        else:
            return "", "", ""

    # 4a. Check links extracted from homepage
    if page is not None:
        candidates = extract_career_links(page)
        for _score, cand_url in candidates[:5]:
            if _is_domain_in_set(_extract_host(cand_url), PARKED_HOST_DOMAINS):
                continue
            status, final_url, html_text = _fetch_html(cand_url)
            if _is_domain_in_set(_extract_host(final_url), PARKED_HOST_DOMAINS):
                continue
            if status == 200:
                if html_text:
                    cpage = _parse_html(html_text, final_url, status)
                    if is_parked_or_error_page(cpage.title, cpage.body_text, cpage.url):
                        continue
                return clean_url(final_url) or cand_url, verified_site, f"{source_prefix}_homepage_link"
            if status in (403, 405, 429):
                # Real link explicitly present on verified homepage (often Cloudflare/Workday)
                return cand_url, verified_site, f"{source_prefix}_homepage_link"
            # On 404/410/0 try next candidate

    # 4b. Direct standard path probing (for JS-rendered navs or blocked homepage)
    parsed = urllib.parse.urlparse(verified_site)
    host = parsed.hostname or ""
    root = _root_domain(host)
    if not host:
        return "", verified_site, ""

    probe_urls = [
        f"https://{host}/careers",
        f"https://{host}/jobs",
    ]
    if root and not host.startswith("careers."):
        probe_urls.append(f"https://careers.{root}")
    probe_urls.append(f"https://{host}/join-us")

    for probe_url in probe_urls:
        probe_host = _extract_host(probe_url)
        if probe_host != host and not _dns_resolves(probe_host):
            continue
        status, final_url, html_text = _fetch_html(probe_url)
        if status != 200 or not html_text:
            continue
        final_parsed = urllib.parse.urlparse(final_url)
        final_path = (final_parsed.path or "").strip("/")
        final_host = (final_parsed.hostname or "").lower()
        if _is_domain_in_set(final_host, PARKED_HOST_DOMAINS):
            continue
        # Reject silent redirect back to homepage "/"
        if not final_path and not final_host.startswith(("careers.", "jobs.")):
            continue
        # Reject redirects to non-career pages like /about-us or ?p=482
        decoded_path = urllib.parse.unquote(final_path)
        if not (_CAREER_URL_KEYWORD_RE.search(decoded_path) or _CAREER_URL_KEYWORD_RE.search(final_host)):
            continue
        cpage = _parse_html(html_text, final_url, status)
        if _page_has_career_signal(cpage):
            return clean_url(final_url), verified_site, f"{source_prefix}_careers_probe"

    return "", verified_site, ""


# ---------------------------------------------------------------------------
# Stage 5: Public ATS API Fallback Probes
# ---------------------------------------------------------------------------

def _ats_name_matches_company(board_name: str, name_en: str, name_he: str, slug: str) -> bool:
    """Verify an ATS board's reported company name matches our target company."""
    if not board_name:
        return False
    b_low = board_name.lower()
    distinctive = extract_distinctive_tokens(name_en, name_he)
    if distinctive and any(_token_in_text(t, b_low) for t in distinctive):
        return True
    b_compact = re.sub(r"[^a-z0-9]+", "", b_low)
    slug_compact = slug.replace("-", "").lower()
    return len(slug_compact) >= 5 and slug_compact in b_compact


def probe_ats_boards(
    candidates: list[BrandCandidate],
    name_en: str,
    name_he: str,
) -> tuple[str, str]:
    """Probe public ATS APIs for top 1–2 brand slugs. Returns (career_url, source)."""
    for cand in candidates[:2]:
        slug = cand.slug
        compact = slug.replace("-", "")
        if len(compact) < 4 or compact in GENERIC_SLUG_BLOCKLIST:
            continue
        if cand.is_shortened and len(compact) < 7:
            continue

        # Greenhouse
        st, data = _fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(slug)}")
        if st == 200 and isinstance(data, dict):
            board_name = str(data.get("name") or "")
            if _ats_name_matches_company(board_name, name_en, name_he, slug):
                jst, jdata = _fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(slug)}/jobs")
                if jst == 200 and isinstance(jdata, dict):
                    jobs = jdata.get("jobs") or []
                    exact_multi = len(extract_distinctive_tokens(name_en, name_he)) >= 2 and all(
                        _token_in_text(t, board_name.lower()) for t in extract_distinctive_tokens(name_en, "")
                    )
                    if jobs or exact_multi:
                        return f"https://job-boards.greenhouse.io/{slug}", "ats_greenhouse"

        # Ashby
        st, data = _fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(slug)}")
        if st == 200 and isinstance(data, dict):
            jobs = data.get("jobs") or []
            if jobs:
                # Try matching org name from payload or job URLs/titles
                org_blob = str(data.get("organizationName") or data.get("title") or "")
                if _ats_name_matches_company(org_blob, name_en, name_he, slug) or (
                    not cand.is_shortened and len(compact) >= 6
                ):
                    return f"https://jobs.ashbyhq.com/{slug}", "ats_ashby"

        # Lever (strict: full distinctive slug >= 6 chars with active postings)
        if not cand.is_shortened and len(compact) >= 6:
            st, data = _fetch_json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(slug)}?limit=1")
            if st == 200 and isinstance(data, list) and len(data) > 0:
                return f"https://jobs.lever.co/{slug}", "ats_lever"

        # Workable
        st, data = _fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{urllib.parse.quote(slug)}")
        if st == 200 and isinstance(data, dict):
            acc_name = str(data.get("name") or "")
            jobs = data.get("jobs") or []
            if jobs and _ats_name_matches_company(acc_name, name_en, name_he, slug):
                return f"https://apply.workable.com/{slug}/", "ats_workable"

        # SmartRecruiters
        st, data = _fetch_json(
            f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(slug)}/postings?limit=1"
        )
        if st == 200 and isinstance(data, dict) and int(data.get("totalFound") or 0) > 0:
            content = data.get("content") or []
            comp_name = ""
            if content and isinstance(content[0], dict):
                comp_obj = content[0].get("company") or {}
                if isinstance(comp_obj, dict):
                    comp_name = str(comp_obj.get("name") or "")
            if _ats_name_matches_company(comp_name, name_en, name_he, slug):
                return f"https://careers.smartrecruiters.com/{slug}", "ats_smartrecruiters"

    return "", ""


# ---------------------------------------------------------------------------
# End-to-End Single Company Resolution
# ---------------------------------------------------------------------------

def resolve_company_career_page(
    company_number: str,
    name_he: str,
    name_en: str,
    *,
    local_indexes: dict[str, Any],
    wikidata_index: dict[str, Any],
) -> CareerLookupResult:
    """Resolve the career page URL for a single company across all free sources."""
    now = _utc_now_iso()
    en_key = _normalize_lookup_key_en(name_en)
    he_key = normalize_company_name_he(name_he)

    # 1. Local jobs cross-reference (Goozali / LinkedIn saved jobs)
    local_careers = local_indexes.get("local_careers_by_key", {})
    if en_key and en_key in local_careers:
        return CareerLookupResult(
            company_number=company_number,
            name_he=name_he,
            name_en=name_en,
            career_page_url=local_careers[en_key],
            company_website="",
            source="local_jobs",
            confidence="high",
            checked_at=now,
        )

    # 2. Seeded official website (international cross-ref OR Wikidata)
    seeded_website = ""
    seeded_prefix = ""
    intl_entry = local_indexes.get("intl_by_number", {}).get(company_number)
    if intl_entry:
        if intl_entry.get("website"):
            seeded_website = intl_entry["website"]
            seeded_prefix = "intl_crossref"
        elif intl_entry.get("cik") and intl_entry["cik"] in wikidata_index.get("by_cik", {}):
            seeded_website = wikidata_index["by_cik"][intl_entry["cik"]]
            seeded_prefix = "wikidata"

    if not seeded_website:
        if en_key and en_key in wikidata_index.get("by_en_key", {}):
            seeded_website = wikidata_index["by_en_key"][en_key]
            seeded_prefix = "wikidata"
        elif he_key and he_key in wikidata_index.get("by_he_key", {}):
            seeded_website = wikidata_index["by_he_key"][he_key]
            seeded_prefix = "wikidata"

    verified_website = ""
    if seeded_website:
        career_url, site_url, src = discover_career_url_from_website(
            seeded_website,
            source_prefix=seeded_prefix,
        )
        if site_url:
            verified_website = site_url
        if career_url:
            return CareerLookupResult(
                company_number=company_number,
                name_he=name_he,
                name_en=name_en,
                career_page_url=career_url,
                company_website=verified_website,
                source=src,
                confidence="high",
                checked_at=now,
            )

    # 3. Direct domain discovery (for companies with English name)
    candidates = generate_brand_candidates(name_en, max_candidates=3)
    if candidates and not verified_website:
        domains_to_try: list[tuple[str, BrandCandidate]] = []
        seen_domains: set[str] = set()
        for cand in candidates:
            if cand.embedded_domain and cand.embedded_domain not in seen_domains:
                seen_domains.add(cand.embedded_domain)
                domains_to_try.append((cand.embedded_domain, cand))
            for tld in (".com", ".io", ".ai", ".co.il"):
                dom = f"{cand.slug}{tld}"
                if dom not in seen_domains:
                    seen_domains.add(dom)
                    domains_to_try.append((dom, cand))

        for dom, cand in domains_to_try:
            if not _dns_resolves(dom):
                continue
            page: ParsedPage | None = None
            site_final = ""
            for base_url in (f"https://{dom}", f"https://www.{dom}"):
                status, final_url, html_text = _fetch_html(base_url)
                if status == 200 and html_text:
                    cand_page = _parse_html(html_text, final_url, status)
                    if verify_homepage_matches_company(
                        cand_page,
                        name_en=name_en,
                        name_he=name_he,
                        slug=cand.slug,
                        is_shortened=cand.is_shortened,
                        domain=dom,
                    ):
                        page = cand_page
                        site_final = clean_url(final_url)
                        break
                elif status != 0:
                    # Server responded (e.g. 403/404) on bare domain; don't hammer www unless redirect/error
                    break
            if page is None:
                continue
            if not verified_website:
                verified_website = site_final
            career_url, _site, src = discover_career_url_from_website(
                site_final,
                homepage_page=page,
                source_prefix="domain",
            )
            if career_url:
                return CareerLookupResult(
                    company_number=company_number,
                    name_he=name_he,
                    name_en=name_en,
                    career_page_url=career_url,
                    company_website=verified_website,
                    source=src,
                    confidence="medium" if cand.is_shortened else "high",
                    checked_at=now,
                )
            # We already verified the company's homepage; stop trying other TLDs for the same company
            break

    # 4. Public ATS API fallback probes
    if candidates:
        ats_url, ats_src = probe_ats_boards(candidates, name_en=name_en, name_he=name_he)
        if ats_url:
            return CareerLookupResult(
                company_number=company_number,
                name_he=name_he,
                name_en=name_en,
                career_page_url=ats_url,
                company_website=verified_website,
                source=ats_src,
                confidence="medium",
                checked_at=now,
            )

    return CareerLookupResult(
        company_number=company_number,
        name_he=name_he,
        name_en=name_en,
        career_page_url="",
        company_website=verified_website,
        source="not_found",
        confidence="none",
        checked_at=now,
        note="no_english_name" if not name_en.strip() else "",
    )


# ---------------------------------------------------------------------------
# Checkpoint Cache & Atomic CSV Enrichment
# ---------------------------------------------------------------------------

def load_careers_cache(cache_path: Path) -> dict[str, CareerLookupResult]:
    """Load cached lookup results keyed by company_number from JSONL."""
    cache: dict[str, CareerLookupResult] = {}
    if not cache_path.exists():
        return cache
    with cache_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if not isinstance(obj, dict) or not obj.get("company_number"):
                    continue
                cache[str(obj["company_number"])] = CareerLookupResult(
                    company_number=str(obj["company_number"]),
                    name_he=str(obj.get("name_he") or ""),
                    name_en=str(obj.get("name_en") or ""),
                    career_page_url=str(obj.get("career_page_url") or ""),
                    company_website=str(obj.get("company_website") or ""),
                    source=str(obj.get("source") or "not_found"),
                    confidence=str(obj.get("confidence") or "none"),
                    checked_at=str(obj.get("checked_at") or ""),
                    note=str(obj.get("note") or ""),
                )
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
    return cache


def write_csv_with_careers(
    csv_path: Path,
    header: list[str],
    rows: list[list[str]],
    results_by_number: dict[str, CareerLookupResult],
) -> Path:
    """Atomically write updated CSV preserving BOM, exact column order, and blank headers.

    If `csv_path` is locked by another process on Windows (e.g., Excel), saves to
    `<stem>_with_careers.csv` alongside it and returns that path so no work is lost.
    """
    out_header = list(header)
    if CAREER_URL_COLUMN in out_header:
        career_col_idx = out_header.index(CAREER_URL_COLUMN)
    else:
        career_col_idx = len(out_header)
        out_header.append(CAREER_URL_COLUMN)

    num_idx = out_header.index(COL_NUMBER)
    expected_width = len(out_header)

    tmp_path = csv_path.with_suffix(csv_path.suffix + ".tmp")
    written_rows = 0
    with tmp_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(out_header)
        for row in rows:
            out_row = list(row)
            while len(out_row) < expected_width:
                out_row.append("")
            if len(out_row) > expected_width:
                out_row = out_row[:expected_width]
            comp_num = out_row[num_idx].strip()
            res = results_by_number.get(comp_num)
            if res is not None:
                out_row[career_col_idx] = res.career_page_url
            writer.writerow(out_row)
            written_rows += 1

    if written_rows != len(rows):
        raise RuntimeError(f"Row count mismatch while writing CSV: expected {len(rows)}, wrote {written_rows}")

    targets = [
        csv_path,
        csv_path.with_name(f"{csv_path.stem}_with_careers{csv_path.suffix}"),
        csv_path.with_name(f"{csv_path.stem}_enriched{csv_path.suffix}"),
    ]
    for idx, target in enumerate(targets):
        try:
            os.replace(tmp_path, target)
            if idx > 0:
                print(
                    f"  [Warning] Could not overwrite {csv_path} (file locked, e.g. open in Excel). "
                    f"Saved enriched CSV to: {target}",
                    flush=True,
                )
            return target
        except PermissionError:
            continue
    raise PermissionError(f"Could not write enriched CSV; all target paths are locked: {targets}")


def enrich_ica_careers(
    *,
    csv_path: str | Path = DEFAULT_ICA_CSV_PATH,
    cache_path: str | Path = DEFAULT_CAREERS_CACHE_PATH,
    summary_json: str | Path = DEFAULT_CAREERS_SUMMARY_PATH,
    wikidata_cache_path: str | Path = DEFAULT_WIKIDATA_CACHE_PATH,
    intl_csv_path: str | Path = DEFAULT_INTL_CSV_PATH,
    goozali_jobs_path: str | Path = DEFAULT_GOOZALI_JOBS_PATH,
    linkedin_jobs_path: str | Path = DEFAULT_LINKEDIN_JOBS_PATH,
    all_rows: bool = False,
    min_confidence: str = "high",
    min_report_year: int = 2024,
    include_violating: bool = False,
    workers: int = 24,
    limit: int | None = None,
    force: bool = False,
    refresh_wikidata: bool = False,
) -> dict[str, Any]:
    """Run the resumable multi-source career discovery pipeline and update the CSV."""
    csv_p = Path(csv_path)
    cache_p = Path(cache_path)
    summary_p = Path(summary_json)

    if not csv_p.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_p}")

    # Load CSV via index-based csv.reader to preserve empty header '' at index 29
    with csv_p.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader)
        rows = list(reader)

    col_idx = {name: i for i, name in enumerate(header) if name}
    required = [COL_NUMBER, COL_NAME_HE, COL_NAME_EN, COL_VIOLATING, COL_LAST_REPORT_YEAR, COL_CONFIDENCE]
    missing = [c for c in required if c not in col_idx]
    if missing:
        raise ValueError(f"Missing required CSV columns: {missing}")

    # Build target list
    target_rows: list[tuple[str, str, str]] = []
    for row in rows:
        def _get(col: str) -> str:
            idx = col_idx[col]
            return row[idx] if idx < len(row) else ""

        if all_rows:
            include = True
        else:
            row_dict = {
                COL_CONFIDENCE: _get(COL_CONFIDENCE),
                COL_VIOLATING: _get(COL_VIOLATING),
                COL_LAST_REPORT_YEAR: _get(COL_LAST_REPORT_YEAR),
            }
            include = is_high_signal_row(
                row_dict,
                min_confidence=min_confidence,
                min_report_year=min_report_year,
                include_violating=include_violating,
            )
        if include:
            target_rows.append((_get(COL_NUMBER).strip(), _get(COL_NAME_HE).strip(), _get(COL_NAME_EN).strip()))

    # Load checkpoint cache
    results: dict[str, CareerLookupResult] = {} if force else load_careers_cache(cache_p)
    pending = [t for t in target_rows if t[0] not in results]
    if limit is not None and limit >= 0:
        pending = pending[:limit]

    print(
        f"Career Finder: total_csv={len(rows)}, target_subset={len(target_rows)}, "
        f"already_cached={len(target_rows) - len([t for t in target_rows if t[0] not in results])}, "
        f"pending_this_run={len(pending)}",
        flush=True,
    )

    if pending:
        local_indexes = build_local_indexes(
            goozali_jobs_path=Path(goozali_jobs_path),
            linkedin_jobs_path=Path(linkedin_jobs_path),
            intl_csv_path=Path(intl_csv_path),
        )
        print(
            f"  Local indexes: {len(local_indexes['local_careers_by_key'])} job-board seeds, "
            f"{len(local_indexes['intl_by_number'])} intl cross-refs ({len(local_indexes['intl_ciks'])} CIKs)",
            flush=True,
        )
        wikidata_index = load_or_fetch_wikidata_index(
            cache_path=Path(wikidata_cache_path),
            intl_ciks=local_indexes["intl_ciks"],
            refresh=refresh_wikidata,
        )
        wd_stats = wikidata_index.get("stats", {})
        print(
            f"  Wikidata index: {wd_stats.get('en_keys', len(wikidata_index.get('by_en_key', {})))} EN, "
            f"{wd_stats.get('he_keys', len(wikidata_index.get('by_he_key', {})))} HE, "
            f"{wd_stats.get('ciks', len(wikidata_index.get('by_cik', {})))} CIK websites",
            flush=True,
        )

        cache_p.parent.mkdir(parents=True, exist_ok=True)
        cache_mode = "w" if force else "a"
        lock = threading.Lock()
        t0 = time.monotonic()
        done = 0
        found_this_run = 0
        total_pending = len(pending)

        written_path = csv_p
        try:
            with cache_p.open(cache_mode, encoding="utf-8") as cf:
                with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
                    futures = {
                        executor.submit(
                            resolve_company_career_page,
                            num,
                            name_he,
                            name_en,
                            local_indexes=local_indexes,
                            wikidata_index=wikidata_index,
                        ): (num, name_he, name_en)
                        for num, name_he, name_en in pending
                    }
                    for future in concurrent.futures.as_completed(futures):
                        num, name_he, name_en = futures[future]
                        try:
                            res = future.result()
                        except Exception as exc:
                            res = CareerLookupResult(
                                company_number=num,
                                name_he=name_he,
                                name_en=name_en,
                                career_page_url="",
                                company_website="",
                                source="not_found",
                                confidence="none",
                                checked_at=_utc_now_iso(),
                                note=f"error:{type(exc).__name__}",
                            )
                        with lock:
                            results[res.company_number] = res
                            cf.write(json.dumps(asdict(res), ensure_ascii=False) + "\n")
                            done += 1
                            if res.career_page_url:
                                found_this_run += 1
                            if done % 25 == 0 or done == total_pending:
                                cf.flush()
                            if done % 50 == 0 or done == total_pending or (total_pending <= 50 and done % 10 == 0):
                                elapsed = time.monotonic() - t0
                                rate = (found_this_run / done * 100.0) if done else 0.0
                                print(
                                    f"  [{done}/{total_pending}] found={found_this_run} "
                                    f"rate={rate:.1f}% elapsed={elapsed:.1f}s",
                                    flush=True,
                                )
        finally:
            # Always persist partial progress atomically to CSV
            written_path = write_csv_with_careers(csv_p, header, rows, results)
    else:
        written_path = write_csv_with_careers(csv_p, header, rows, results)

    # Compute summary over target subset (and overall cached)
    target_nums = {t[0] for t in target_rows}
    checked_target = [results[n] for n in target_nums if n in results]
    found_target = [r for r in checked_target if r.career_page_url]
    websites_target = [r for r in checked_target if r.company_website]
    source_counts = Counter(r.source for r in checked_target)

    sample_hits = [
        {
            "company_number": r.company_number,
            "name_en": r.name_en,
            "name_he": r.name_he,
            "career_page_url": r.career_page_url,
            "company_website": r.company_website,
            "source": r.source,
            "confidence": r.confidence,
        }
        for r in found_target[:25]
    ]

    hit_rate = round((len(found_target) / len(checked_target) * 100.0), 2) if checked_target else 0.0
    summary: dict[str, Any] = {
        "generated_at": _utc_now_iso(),
        "csv_path": str(written_path),
        "cache_path": str(cache_p),
        "total_csv_rows": len(rows),
        "target_subset_size": len(target_rows),
        "filters": {
            "all_rows": all_rows,
            "min_confidence": min_confidence,
            "min_report_year": min_report_year,
            "include_violating": include_violating,
        },
        "checked_count": len(checked_target),
        "career_urls_found": len(found_target),
        "websites_found": len(websites_target),
        "hit_rate_pct": hit_rate,
        "by_source": dict(source_counts.most_common()),
        "samples": sample_hits,
    }
    summary_p.parent.mkdir(parents=True, exist_ok=True)
    summary_p.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def print_careers_summary(summary: dict[str, Any]) -> None:
    """Print a concise human-readable summary of the career discovery run."""
    print("Career Page Discovery Complete")
    print(f"  CSV Updated       : {summary['csv_path']} ({summary['total_csv_rows']} rows)")
    print(f"  Target Subset     : {summary['target_subset_size']}")
    print(f"  Checked           : {summary['checked_count']}")
    print(f"  Career URLs Found : {summary['career_urls_found']} ({summary['hit_rate_pct']}%)")
    print(f"  Websites Found    : {summary['websites_found']}")
    print("  By Source:")
    for src, cnt in summary.get("by_source", {}).items():
        print(f"    {src:<28} {cnt}")
