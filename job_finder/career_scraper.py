"""Scrape open positions from enriched company career pages into normalized JobPosting records.

Stdlib-only, UTF-8 everywhere, concurrent extraction across:
1. Official/public ATS APIs (Greenhouse, Comeet, Ashby, Lever, SmartRecruiters, Workable,
   HiBob, Workday, Recruitee, BreezyHR, Pinpoint) — detected directly or embedded in HTML.
2. JSON-LD `schema.org/JobPosting` blocks embedded on career pages.
3. Filtered HTML job-detail links (`<a href>`) as a fallback when no API/JSON-LD exists.
"""

from __future__ import annotations

import concurrent.futures
import csv
import hashlib
import html as html_lib
import json
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from job_finder.career_finder import (
    CAREER_URL_COLUMN,
    COL_NAME_EN,
    COL_NAME_HE,
    COL_NUMBER,
    DEFAULT_CAREERS_CACHE_PATH,
    HTTP_TIMEOUT_SECONDS,
    MAX_HTML_BYTES,
    _extract_host,
    _fetch_html,
    _fetch_json,
    _parse_html,
    _root_domain,
    clean_url,
)
from job_finder.deduplicator import canonicalize_url, normalize_title
from job_finder.goozali_client import format_age_label
from job_finder.models import JobPosting
from job_finder.resume_parser import extract_skills_from_text

DEFAULT_CAREER_JOBS_PATH = Path("data") / "career_page_jobs.json"
DEFAULT_CAREER_JOBS_SUMMARY_PATH = Path("data") / "career_jobs_summary.json"

DEFAULT_ENRICHED_CSV_CANDIDATES = (
    Path("data") / "ica_hightech_companies.csv",
    Path("data") / "ica_hightech_companies_enriched.csv",
    Path("data") / "ica_hightech_companies_with_careers.csv",
)

SCRAPE_TIMEOUT_SECONDS = 8
_TLS_CONTEXT = ssl.create_default_context()

_JSON_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Content-Type": "application/json",
}

_PRESERVED_ACRONYMS = frozenset(
    {
        "AI", "ML", "R&D", "IT", "BI", "QA", "NLP", "ASIC", "FMS", "GCS", "RAD", "ECI",
        "IO", "3D", "AG", "ISR", "USA", "UK", "EU", "API", "SDK", "ERP", "CRM", "SaaS",
        "AWS", "GCP", "IOT", "AR", "VR", "SOC", "NOC", "DEV", "OPS", "SEC", "HR", "IP",
        "LED", "RF", "EV", "MED", "BIO", "TV", "OS", "DB", "UI", "UX", "CEO", "CTO",
        "TML", "FMR", "GBM", "SHF", "ABB", "IBM", "SAP", "HP", "HPE", "NVIDIA",
    }
)

_EN_LEGAL_STRIP_RE = re.compile(
    r"\b(?:ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|llc\.?|llp\.?|lp\.?|"
    r"plc\.?|b\.m\.?|l\.t\.d\.?|p\.b\.c\.?)\b",
    re.IGNORECASE,
)
_HE_LEGAL_STRIP_RE = re.compile(r'(?:בע"מ|בע~מ|בע״מ|בע\'מ|בעמ|חל"צ|חל~צ|חל״צ|חלצ)(?=\s|$|[.,])')
_TAG_STRIP_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")

_ISRAEL_LOCATION_TOKENS = (
    "israel",
    "tel aviv",
    "tel-aviv",
    "herzliya",
    "herzliyya",
    "haifa",
    "jerusalem",
    "ramat gan",
    "ramat-gan",
    "petah tikva",
    "petah-tikva",
    "petach tikva",
    "ra'anana",
    "raanana",
    "netanya",
    "kfar saba",
    "yokneam",
    "rehovot",
    "beer sheva",
    "be'er sheva",
    "beersheba",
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
    "kiryat gat",
    "kiryat ono",
    "lod",
    "or yehuda",
    "tomer",
    "il-",
    "ישראל",
    "תל אביב",
    "תל-אביב",
    "הרצליה",
    "חיפה",
    "ירושלים",
    "רעננה",
    "פתח תקווה",
    "רמת גן",
    "נתניה",
    "כפר סבא",
    "יקנעם",
    "רחובות",
    "באר שבע",
    "קיסריה",
    "הוד השרון",
    "מודיעין",
    "חולון",
    "בני ברק",
    "ראשון לציון",
    "יבנה",
    "נס ציונה",
    "ראש העין",
)

# Better word-boundary check for English tokens (avoid matching "email-" as "il-")
_ISRAEL_LOC_RE = re.compile(
    r"(?:^|[\s,;/()\[\]\-])(?:"
    r"israel|tel[\s\-]+aviv|herzliyy?a|haifa|jerusalem|ramat[\s\-]+gan|"
    r"peta[hc]h?[\s\-]+tikva|ra'?anana|netanya|kfar[\s\-]+saba|yokneam|rehovot|"
    r"be'?er[\s\-]+sheva|beersheba|caesarea|hod[\s\-]+hasharon|modi'?in|holon|"
    r"bnei[\s\-]+brak|rishon[\s\-]+lezion|yavne|ness?[\s\-]+ziona|rosh[\s\-]+haayin|"
    r"migdal[\s\-]+haemek|karmiel|ramat[\s\-]+hasharon|givatayim|airport[\s\-]+city|"
    r"kiryat[\s\-]+(?:gat|ono)|or[\s\-]+yehuda|tlv|il(?=\s|$|[,;/()\[\]])"
    r")(?=$|[\s,;/()\[\]\-.])|"
    r"(?:ישראל|תל[\s\-]?אביב|הרצליה|חיפה|ירושלים|רעננה|פתח[\s\-]?תקווה|"
    r"רמת[\s\-]?גן|נתניה|כפר[\s\-]?סבא|יקנעם|רחובות|באר[\s\-]?שבע|קיסריה|"
    r"הוד[\s\-]?השרון|מודיעין|חולון|בני[\s\-]?ברק|ראשון[\s\-]?לציון|יבנה|"
    r"נס[\s\-]?ציונה|ראש[\s\-]?העין|קריית[\s\-]?גת|קריית[\s\-]?אונו|לוד|אור[\s\-]?יהודה)",
    re.IGNORECASE,
)

_GENERIC_ANCHOR_TEXTS = frozenset(
    {
        "careers",
        "career",
        "jobs",
        "job",
        "apply",
        "apply now",
        "learn more",
        "read more",
        "view all",
        "see all",
        "view more",
        "see more",
        "open positions",
        "open roles",
        "all jobs",
        "all positions",
        "all openings",
        "all departments",
        "join us",
        "join our team",
        "work with us",
        "we are hiring",
        "we're hiring",
        "back",
        "home",
        "about",
        "about us",
        "contact",
        "contact us",
        "privacy",
        "privacy policy",
        "terms",
        "terms of use",
        "cookie policy",
        "login",
        "log in",
        "sign in",
        "sign up",
        "next",
        "previous",
        "prev",
        "share",
        "submit cv",
        "send cv",
        "more details",
        "details",
        "search jobs",
        "explore jobs",
        "view jobs",
        "see jobs",
        "openings",
        "positions",
        "apply for this position",
        "apply to this position",
        "apply here",
        "english",
        "hebrew",
        "עברית",
        "français",
        "deutsch",
        "español",
        "日本語",
        "קריירה",
        "דרושים",
        "משרות",
        "לכל המשרות",
        "כל המשרות",
        "הגש מועמדות",
        "הגשת מועמדות",
        "לפרטים נוספים",
        "פרטים נוספים",
        "קרא עוד",
        "צרו קשר",
        "צור קשר",
        "אודות",
        "ראשי",
        "דף הבית",
        "חזרה",
        "שלח קורות חיים",
        "הצטרפו אלינו",
        "הבא",
        "הקודם",
    }
)

_JOB_DETAIL_PATH_SEGMENTS = frozenset(
    {
        "job",
        "jobs",
        "position",
        "positions",
        "career",
        "careers",
        "opening",
        "openings",
        "role",
        "roles",
        "vacancy",
        "vacancies",
        "tender",
        "tenders",
        "משרה",
        "משרות",
        "דרושים",
    }
)

_BAD_HTML_LINK_RE = re.compile(
    r"(?:\.(?:pdf|png|jpe?g|gif|svg|webp|zip|docx?|xlsx?|pptx?|css|js|xml|json)(?:\?|$))|"
    r"/(?:privacy|terms|legal|cookie|gdpr|blog|news|press|articles?|events?|webinars?|"
    r"login|signin|sign-in|signup|sign-up|cart|checkout|pricing|investors?|category|tag|page/\d+)(?:/|$)",
    re.IGNORECASE,
)

_BAD_LINK_DOMAINS = frozenset(
    {
        "facebook.com",
        "twitter.com",
        "x.com",
        "instagram.com",
        "youtube.com",
        "youtu.be",
        "tiktok.com",
        "linkedin.com",
        "wikipedia.org",
        "glassdoor.com",
        "indeed.com",
        "pinterest.com",
        "threads.net",
        "t.me",
        "whatsapp.com",
    }
)

_JSONLD_SCRIPT_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)

_ENGINEERING_RE = re.compile(
    r"\b(?:software|engineer(?:ing)?|developer|programmer|architect|backend|back[\s\-]?end|"
    r"frontend|front[\s\-]?end|full[\s\-]?stack|fullstack|devops|devsecops|sre|platform|"
    r"infrastructure|cloud|site\s+reliability|data\s+engineer|data\s+scien|ml\b|"
    r"machine\s+learning|deep\s+learning|ai\b|artificial\s+intelligence|llm|genai|gen[\s\-]?ai|"
    r"nlp|computer\s+vision|algorithm|robotics|embedded|firmware|hardware|asic|fpga|vlsi|"
    r"chip|silicon|rtl|verification|pcb|rf\b|cyber|security|appsec|infosec|pentest|"
    r"vulnerability|malware|soc\s+engineer|detection|researcher|r&d|qa\b|quality\s+assurance|"
    r"automation\s+engineer|test\s+engineer|sdet|mobile|ios|android|react|node|python|java|"
    r"golang|rust|c\+\+|kotlin|typescript|kubernetes|k8s|system\s+engineer|tech(?:nical)?\s+lead|"
    r"team\s+lead(?:er)?|vp\s+r&d|vp\s+engineering|cto|head\s+of\s+engineering|"
    r"director\s+of\s+engineering|engineering\s+manager|development\s+manager)\b|"
    r"(?:מהנדס|מפתח|תוכנה|ארכיטקט|אלגוריתם|סייבר|אבטחת\s+מידע|ראש\s+צוות|מנהל\s+פיתוח|"
    r"מנהל\s+הנדסה|בדיקות\s+תוכנה|אוטומציה)",
    re.IGNORECASE,
)

_NON_ENG_ROLE_RE = re.compile(
    r"\b(?:account\s+executive|sales\s+(?:rep|manager|director|development|engineer)|"
    r"sdr\b|bdr\b|business\s+development|marketing|growth\s+manager|content\s+writer|"
    r"copywriter|social\s+media|seo\b|pr\b|brand\s+manager|demand\s+gen|event\s+manager|"
    r"recruit(?:er|ing)|talent\s+acquisition|hr\b|human\s+resources|people\s+partner|"
    r"office\s+manager|executive\s+assistant|admin(?:istrative)?|receptionist|"
    r"accountant|accounting|finance|fp&a|controller|bookkeeper|payroll|tax\b|treasury|"
    r"legal|counsel|lawyer|compliance\s+officer|customer\s+success|support\s+specialist|"
    r"procurement|buyer|logistics|warehouse|technician|facilities|graphic\s+designer|"
    r"video\s+editor|it\s+helpdesk|help[\s\-]?desk|sales\s+ops|revops)\b|"
    r"(?:מכירות|שיווק|גיוס|משאבי\s+אנוש|מנהל\s+משרד|הנהלת\s+חשבונות|כספים|משפטי|"
    r"עו\"ד|מזכיר|פקיד|מחסנאי|נהג|רכש|שירות\s+לקוחות)",
    re.IGNORECASE,
)

_PRODUCT_RE = re.compile(
    r"\b(?:product\s+manager|product\s+owner|vp\s+product|head\s+of\s+product|director\s+of\s+product|pm\b|ux|ui/ux|product\s+designer)\b",
    re.IGNORECASE,
)

_AI_RE = re.compile(
    r"\b(?:ai|ml|llm|llms|genai|gen[\s\-]?ai|rag|agentic|machine\s+learning|deep\s+learning|"
    r"natural\s+language|nlp|computer\s+vision|generative\s+ai|pytorch|tensorflow|openai|langchain)\b",
    re.IGNORECASE,
)

_MANAGERIAL_RE = re.compile(
    r"\b(?:manager|mgr|team\s+lead(?:er)?|tech(?:nical)?\s+lead|group\s+lead|director|head\s+of|"
    r"vp\b|vice\s+president|cto|(?:engineering|r&d|platform|ai|data|security|backend|frontend|fullstack|devops|sre|software)\s+lead)\b|"
    r"(?:ראש\s+צוות|מנהל\s+פיתוח|מנהל\s+הנדסה|מנהל\s+קבוצה|מנהלת\s+פיתוח)",
    re.IGNORECASE,
)

_HYBRID_RE = re.compile(r"\b(?:hybrid|היבריד\w*)\b", re.IGNORECASE)
_REMOTE_RE = re.compile(r"\b(?:remote|telecommute|work\s+from\s+home|wfh|מרחוק|מהבית)\b", re.IGNORECASE)
_ONSITE_RE = re.compile(r"\b(?:on[\s\-]?site|in[\s\-]?office|מהמשרד)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Helpers: Text Cleaning, Display Names, Metadata Inference
# ---------------------------------------------------------------------------

def _strip_html_tags(raw: str, max_chars: int = 4000) -> str:
    if not raw:
        return ""
    unescaped = html_lib.unescape(raw)
    cleaned = re.sub(r"<(?:br|p|div|li|h[1-6])[^>]*>", " ", unescaped, flags=re.IGNORECASE)
    cleaned = _TAG_STRIP_RE.sub(" ", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip()
    return cleaned[:max_chars]


def _clean_display_company_name(name_en: str, name_he: str) -> str:
    raw = (name_en or "").strip()
    if raw:
        s = re.sub(r"\([^)]*\)", " ", raw)
        s = _EN_LEGAL_STRIP_RE.sub(" ", s)
        s = _WS_RE.sub(" ", s).strip(" ,.-")
        if s:
            words: list[str] = []
            for w in s.split():
                upper = w.upper().strip(".,")
                if upper in _PRESERVED_ACRONYMS:
                    words.append(w.upper() if upper == w.upper() else w)
                elif len(w) <= 3 and "." in w:
                    words.append(w.upper())
                elif w.isupper():
                    words.append(w.capitalize())
                else:
                    words.append(w)
            return " ".join(words)
    he = (name_he or "").strip()
    he = _HE_LEGAL_STRIP_RE.sub(" ", he)
    he = he.replace("~", '"')
    return _WS_RE.sub(" ", he).strip() or "Unknown Company"


def _is_israel_location(text: str) -> bool:
    return bool(text and _ISRAEL_LOC_RE.search(text))


def infer_work_mode(explicit_mode: str = "", location: str = "", title: str = "", description: str = "") -> str:
    combined_top = f"{explicit_mode} {location} {title}"
    if _HYBRID_RE.search(combined_top):
        return "Hybrid"
    if _REMOTE_RE.search(combined_top):
        return "Remote"
    if _ONSITE_RE.search(combined_top):
        return "On-site"
    desc_head = (description or "")[:1200]
    if _HYBRID_RE.search(desc_head):
        return "Hybrid"
    if _REMOTE_RE.search(desc_head):
        return "Remote"
    if _ONSITE_RE.search(desc_head):
        return "On-site"
    return "Unknown"


def infer_seniority(title: str, explicit_exp: str = "") -> str:
    t = f"{title} {explicit_exp}".lower()
    if any(k in t for k in ("vp ", "vice president", "cto", "chief ", "director", "head of ")):
        return "Director"
    if "principal" in t:
        return "Principal"
    if "staff" in t:
        return "Staff"
    if any(k in t for k in ("engineering manager", "development manager", "r&d manager", "software manager", "manager", "מנהל פיתוח", "מנהל הנדסה")):
        return "Manager"
    if any(k in t for k in ("team lead", "tech lead", "technical lead", "group lead", "lead ", "lead,", "ראש צוות")):
        return "Lead"
    if any(k in t for k in ("senior", "sr.", "sr ", "בכיר")):
        return "Senior"
    if any(k in t for k in ("intern", "student", "סטודנט", "מתמחה")):
        return "Intern"
    if any(k in t for k in ("junior", "jr.", "jr ", "entry", "graduate", "ג'וניור")):
        return "Junior"
    if "mid" in t:
        return "Mid"
    return ""


def infer_field_and_secondary(title: str, department: str = "", description: str = "") -> tuple[str, list[str]]:
    title_dept = f"{title} {department}"
    secondary: list[str] = []

    is_eng_title = bool(_ENGINEERING_RE.search(title))
    is_non_eng_title = bool(_NON_ENG_ROLE_RE.search(title))
    is_product_title = bool(_PRODUCT_RE.search(title))

    if is_eng_title and not (is_non_eng_title and not re.search(r"\b(?:software|backend|frontend|fullstack|devops|sre|ai|ml|data|cloud|security|r&d|firmware|embedded|qa|automation)\b", title, re.IGNORECASE)):
        primary = "Software Engineering"
    elif is_product_title:
        primary = "Product"
    elif is_non_eng_title:
        low_td = title_dept.lower()
        if any(k in low_td for k in ("account executive", "sales", "sdr", "bdr", "business development", "מכירות")):
            primary = "Sales / Business"
        elif any(k in low_td for k in ("recruit", "talent acquisition", "human resource", "people", "office", "admin", "גיוס", "משאבי אנוש")) or re.search(r"\bhr\b", low_td):
            primary = "HR / Operations"
        elif any(k in low_td for k in ("finance", "accountant", "accounting", "fp&a", "legal", "counsel", "payroll", "tax", "כספים", "משפטי")):
            primary = "Finance / Legal"
        elif any(k in low_td for k in ("marketing", "content", "social media", "seo", "brand", "pr ", "שיווק")):
            primary = "Marketing"
        else:
            primary = "Sales / Business"
    elif _ENGINEERING_RE.search(department):
        primary = "Software Engineering"
    else:
        primary = ""

    blob = f"{title} {department} {description[:600]}"
    if _AI_RE.search(blob):
        secondary.append("AI / ML")
    if re.search(r"\b(?:cyber|security|appsec|infosec|detection|pentest|סייבר|אבטחת)\b", blob, re.IGNORECASE):
        secondary.append("Cybersecurity")
    if re.search(r"\b(?:devops|sre|cloud|kubernetes|k8s|platform|infrastructure|aws|gcp|azure)\b", blob, re.IGNORECASE):
        secondary.append("DevOps / Cloud")
    if re.search(r"\b(?:data|analytics|spark|kafka|etl|warehouse|sql|dbt)\b", blob, re.IGNORECASE):
        secondary.append("Data")
    if re.search(r"\b(?:backend|back[\s\-]?end|microservices|api|distributed)\b", blob, re.IGNORECASE):
        secondary.append("Backend")

    return primary, secondary


def _parse_posted_at(raw: Any, now: datetime) -> tuple[str | None, int | None, str]:
    if raw is None or raw == "":
        return None, None, "Unknown"
    dt: datetime | None = None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        try:
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, ValueError, OverflowError):
            dt = None
    else:
        s = str(raw).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            # Handle YYYY-MM-DD prefix
            m = re.match(r"^(\d{4}-\d{2}-\d{2})", s)
            if m:
                try:
                    dt = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    dt = None
    if dt is None:
        return None, None, "Unknown"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    days = max(0, (now - dt_utc).days)
    return dt_utc.isoformat(), days, format_age_label(days)


def _make_job_posting(
    *,
    company_number: str,
    company_name: str,
    career_page_url: str,
    title: str,
    apply_url: str,
    location: str = "",
    department: str = "",
    description: str = "",
    explicit_work_mode: str = "",
    explicit_exp: str = "",
    posted_at_raw: Any = None,
    extractor: str = "",
    now: datetime | None = None,
) -> JobPosting | None:
    clean_title = _WS_RE.sub(" ", html_lib.unescape(title or "")).strip()
    if len(clean_title) < 3 or len(clean_title) > 160:
        return None
    final_apply = clean_url(apply_url) or clean_url(career_page_url)
    if not final_apply:
        return None
    clean_desc = _strip_html_tags(description, max_chars=4000)
    ref_now = now or datetime.now(timezone.utc)
    posted_iso, age_days, age_label = _parse_posted_at(posted_at_raw, ref_now)

    work_mode = infer_work_mode(explicit_work_mode, location, clean_title, clean_desc)
    seniority = infer_seniority(clean_title, explicit_exp)
    field_name, secondary_fields = infer_field_and_secondary(clean_title, department, clean_desc)
    skills = extract_skills_from_text(f"{clean_title} {clean_desc}")
    is_ai = bool(_AI_RE.search(f"{clean_title} {clean_desc[:1000]}"))
    is_mgr = bool(_MANAGERIAL_RE.search(clean_title))

    digest = hashlib.sha1(f"{company_number}|{clean_title.lower()}|{canonicalize_url(final_apply)}".encode("utf-8")).hexdigest()[:12]
    snippet = clean_desc[:300] if clean_desc else f"Open role at {company_name} ({department or location or 'company career page'})."

    return JobPosting(
        id=f"cp_{digest}",
        title=clean_title,
        company=company_name,
        company_url=career_page_url,
        location=_WS_RE.sub(" ", (location or "")).strip(),
        work_mode=work_mode,
        seniority=seniority,
        field=field_name,
        secondary_fields=secondary_fields,
        role=department.strip(),
        tech_stack=skills,
        description=clean_desc,
        snippet=snippet,
        apply_url=final_apply,
        job_url=final_apply,
        posted_at=posted_iso,
        first_seen_at=ref_now.isoformat(),
        job_age_days=age_days,
        job_age_label=age_label,
        source="career_page",
        sources=["career_page"],
        source_ids={"career_page": digest, "extractor": extractor, "company_number": company_number},
        is_ai=is_ai,
        is_managerial=is_mgr,
    )


def _post_json(url: str, payload: dict[str, Any], *, timeout: int = SCRAPE_TIMEOUT_SECONDS) -> tuple[int, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=_JSON_HEADERS, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_TLS_CONTEXT) as resp:
            status = getattr(resp, "status", 200) or 200
            raw = resp.read(MAX_HTML_BYTES)
            return status, json.loads(raw.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return int(exc.code), None
    except (urllib.error.URLError, TimeoutError, ssl.SSLError, OSError, json.JSONDecodeError, ValueError):
        return 0, None


# ---------------------------------------------------------------------------
# Strategy 1: Official / Public ATS Extractors
# ---------------------------------------------------------------------------

def _extract_greenhouse(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(slug)}/jobs?content=true", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, dict):
        return []
    out: list[JobPosting] = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        loc_obj = item.get("location") or {}
        loc = str(loc_obj.get("name") or "") if isinstance(loc_obj, dict) else str(loc_obj or "")
        depts = item.get("departments") or []
        dept = str(depts[0].get("name") or "") if (depts and isinstance(depts[0], dict)) else ""
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("title") or ""),
            apply_url=str(item.get("absolute_url") or ""),
            location=loc,
            department=dept,
            description=str(item.get("content") or ""),
            posted_at_raw=item.get("updated_at") or item.get("first_published"),
            extractor="ats_greenhouse",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_ashby(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(slug)}", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, dict):
        return []
    out: list[JobPosting] = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        loc = str(item.get("location") or "")
        if item.get("isRemote") and "remote" not in loc.lower():
            mode = "Remote"
        else:
            mode = str(item.get("workplaceType") or "")
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("title") or ""),
            apply_url=str(item.get("jobUrl") or item.get("applyUrl") or ""),
            location=loc,
            department=str(item.get("department") or item.get("team") or ""),
            description=str(item.get("descriptionPlain") or item.get("descriptionHtml") or ""),
            explicit_work_mode=mode,
            posted_at_raw=item.get("publishedAt"),
            extractor="ats_ashby",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_lever(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://api.lever.co/v0/postings/{urllib.parse.quote(slug)}?mode=json", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, list):
        return []
    out: list[JobPosting] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cats = item.get("categories") or {}
        loc = str(cats.get("location") or "") if isinstance(cats, dict) else ""
        dept = str(cats.get("team") or cats.get("department") or "") if isinstance(cats, dict) else ""
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("text") or ""),
            apply_url=str(item.get("hostedUrl") or item.get("applyUrl") or ""),
            location=loc,
            department=dept,
            description=str(item.get("descriptionPlain") or item.get("description") or ""),
            explicit_work_mode=str(item.get("workplaceType") or ""),
            posted_at_raw=item.get("createdAt"),
            extractor="ats_lever",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_smartrecruiters(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(
        f"https://api.smartrecruiters.com/v1/companies/{urllib.parse.quote(slug)}/postings?limit=100",
        timeout=SCRAPE_TIMEOUT_SECONDS,
    )
    if st != 200 or not isinstance(data, dict):
        return []
    out: list[JobPosting] = []
    for item in data.get("content") or []:
        if not isinstance(item, dict):
            continue
        loc_obj = item.get("location") or {}
        city = str(loc_obj.get("city") or "") if isinstance(loc_obj, dict) else ""
        country = str(loc_obj.get("country") or "") if isinstance(loc_obj, dict) else ""
        loc = ", ".join(p for p in (city, country) if p)
        mode = "Remote" if (isinstance(loc_obj, dict) and loc_obj.get("remote")) else ""
        dept_obj = item.get("department") or {}
        dept = str(dept_obj.get("label") or "") if isinstance(dept_obj, dict) else ""
        jid = str(item.get("id") or "")
        apply_url = f"https://jobs.smartrecruiters.com/{slug}/{jid}" if jid else career_url
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("name") or ""),
            apply_url=apply_url,
            location=loc,
            department=dept,
            explicit_work_mode=mode,
            posted_at_raw=item.get("releasedDate"),
            extractor="ats_smartrecruiters",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_workable(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://apply.workable.com/api/v1/widget/accounts/{urllib.parse.quote(slug)}", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, dict):
        return []
    out: list[JobPosting] = []
    for item in data.get("jobs") or []:
        if not isinstance(item, dict):
            continue
        city = str(item.get("city") or "")
        country = str(item.get("country") or "")
        loc = ", ".join(p for p in (city, country) if p)
        mode = "Remote" if item.get("telecommuting") else ""
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("title") or ""),
            apply_url=str(item.get("url") or item.get("shortlink") or ""),
            location=loc,
            department=str(item.get("department") or ""),
            explicit_work_mode=mode,
            posted_at_raw=item.get("published_on"),
            extractor="ats_workable",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_hibob(subdomain: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    base = f"https://{subdomain}.careers.hibob.com"
    st, data = _fetch_json(f"{base}/api/job-ad", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, dict):
        return []
    items = data.get("jobAdDetails") or data.get("jobs") or []
    out: list[JobPosting] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        jid = str(item.get("id") or "")
        site = str(item.get("site") or "")
        country = str(item.get("country") or "")
        loc = ", ".join(p for p in (site, country) if p)
        desc = " ".join(
            str(item.get(k) or "") for k in ("description", "requirements", "responsibilities") if item.get(k)
        )
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("title") or ""),
            apply_url=f"{base}/jobs/{jid}" if jid else career_url,
            location=loc,
            department=str(item.get("department") or ""),
            description=desc,
            explicit_work_mode=str(item.get("workplaceType") or ""),
            posted_at_raw=item.get("publishedAt"),
            extractor="ats_hibob",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _parse_comeet_items(
    items: list[Any],
    company_number: str,
    company_name: str,
    career_url: str,
    now: datetime,
    extractor: str,
) -> list[JobPosting]:
    out: list[JobPosting] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        loc_obj = item.get("location") or {}
        if isinstance(loc_obj, dict):
            loc = str(loc_obj.get("name") or ", ".join(p for p in (str(loc_obj.get("city") or ""), str(loc_obj.get("country") or "")) if p))
            is_remote = bool(loc_obj.get("is_remote"))
        else:
            loc = str(loc_obj or "")
            is_remote = False
        details_parts: list[str] = []
        for d in item.get("details") or []:
            if isinstance(d, dict) and d.get("value"):
                details_parts.append(str(d["value"]))
        mode = "Remote" if is_remote else str(item.get("workplace_type") or "")
        apply_url = str(item.get("url_active_page") or item.get("url_comeet_hosted_page") or item.get("url_detected_page") or career_url)
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("name") or item.get("title") or ""),
            apply_url=apply_url,
            location=loc,
            department=str(item.get("department") or ""),
            description=" ".join(details_parts),
            explicit_work_mode=mode,
            explicit_exp=str(item.get("experience_level") or ""),
            posted_at_raw=item.get("time_updated"),
            extractor=extractor,
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_comeet_from_api(uid: str, token: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    url = f"https://www.comeet.co/careers-api/2.0/company/{urllib.parse.quote(uid)}/positions?token={urllib.parse.quote(token)}&details=true"
    st, data = _fetch_json(url, timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, list):
        return []
    return _parse_comeet_items(data, company_number, company_name, career_url, now, "ats_comeet_api")


def _extract_comeet_positions_from_html(html_text: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    """Parse `COMPANY_POSITIONS_DATA = [...]` embedded in Comeet hosted pages."""
    m = re.search(r"COMPANY_POSITIONS_DATA\s*=\s*(\[.*?\])\s*;", html_text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return _parse_comeet_items(data, company_number, company_name, career_url, now, "ats_comeet_html")


def _extract_workday(workday_url: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    parsed = urllib.parse.urlparse(workday_url)
    host = parsed.hostname or ""
    if "myworkdayjobs.com" not in host.lower():
        return []
    tenant = host.split(".")[0]
    parts = [p for p in (parsed.path or "").split("/") if p]
    # Strip optional locale prefix like "en-US"
    if parts and re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", parts[0]):
        parts = parts[1:]
    if not parts:
        return []
    site = parts[0]
    api_url = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"

    def _query(search_text: str) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for offset in (0, 20):
            st, data = _post_json(
                api_url,
                {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": search_text},
            )
            if st != 200 or not isinstance(data, dict):
                break
            postings = data.get("jobPostings") or []
            if not postings:
                break
            collected.extend(p for p in postings if isinstance(p, dict))
            total = int(data.get("total") or 0)
            if offset + len(postings) >= total:
                break
        return collected

    postings = _query("Israel")
    if not postings:
        postings = _query("")

    out: list[JobPosting] = []
    for p in postings:
        ext_path = str(p.get("externalPath") or "")
        apply_url = f"https://{host}/{site}{ext_path}" if ext_path.startswith("/") else career_url
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(p.get("title") or ""),
            apply_url=apply_url,
            location=str(p.get("locationsText") or ""),
            posted_at_raw=p.get("postedOn"),
            extractor="ats_workday",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_recruitee(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://{urllib.parse.quote(slug)}.recruitee.com/api/offers/", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, dict):
        return []
    out: list[JobPosting] = []
    for item in data.get("offers") or []:
        if not isinstance(item, dict):
            continue
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("title") or ""),
            apply_url=str(item.get("careers_url") or ""),
            location=str(item.get("location") or ""),
            department=str(item.get("department") or ""),
            description=str(item.get("description") or "") + " " + str(item.get("requirements") or ""),
            explicit_work_mode="Remote" if item.get("remote") else "",
            posted_at_raw=item.get("published_at"),
            extractor="ats_recruitee",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_breezy(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://{urllib.parse.quote(slug)}.breezy.hr/json", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, list):
        return []
    out: list[JobPosting] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        loc_obj = item.get("location") or {}
        loc = str(loc_obj.get("name") or "") if isinstance(loc_obj, dict) else ""
        mode = "Remote" if (isinstance(loc_obj, dict) and loc_obj.get("is_remote")) else ""
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("name") or ""),
            apply_url=str(item.get("url") or ""),
            location=loc,
            department=str(item.get("department") or ""),
            explicit_work_mode=mode,
            posted_at_raw=item.get("published_date"),
            extractor="ats_breezy",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _extract_pinpoint(slug: str, company_number: str, company_name: str, career_url: str, now: datetime) -> list[JobPosting]:
    st, data = _fetch_json(f"https://{urllib.parse.quote(slug)}.pinpointhq.com/postings.json", timeout=SCRAPE_TIMEOUT_SECONDS)
    if st != 200 or not isinstance(data, dict):
        return []
    out: list[JobPosting] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        loc_obj = item.get("location") or {}
        loc = str(loc_obj.get("name") or "") if isinstance(loc_obj, dict) else ""
        dept_obj = item.get("department") or {}
        dept = str(dept_obj.get("name") or "") if isinstance(dept_obj, dict) else ""
        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=str(item.get("title") or ""),
            apply_url=str(item.get("url") or ""),
            location=loc,
            department=dept,
            description=str(item.get("description") or ""),
            explicit_work_mode=str(item.get("workplace_type") or ""),
            posted_at_raw=item.get("created_at"),
            extractor="ats_pinpoint",
            now=now,
        )
        if job:
            out.append(job)
    return out


def _try_ats_from_url_or_html(
    url: str,
    html_text: str,
    company_number: str,
    company_name: str,
    career_url: str,
    now: datetime,
) -> list[JobPosting]:
    """Detect any supported ATS either directly from `url` or embedded in `html_text`."""
    blob = f"{url}\n{html_text}"

    # 1. Greenhouse
    gh_match = re.search(
        r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([A-Za-z0-9_\-]+)",
        blob,
        re.IGNORECASE,
    )
    if gh_match:
        slug = gh_match.group(1)
        if slug.lower() not in {"embed", "v1", "boards", "jobs"}:
            jobs = _extract_greenhouse(slug, company_number, company_name, career_url, now)
            if jobs:
                return jobs

    # 2. Comeet (API token embedded OR hosted page)
    uid_m = re.search(r'(?:company[-_]?uid|uid)["\'\s:=]+([A-Za-z0-9]{1,4}\.[A-Za-z0-9]{2,5})', html_text, re.IGNORECASE)
    tok_m = re.search(r'(?:token)["\'\s:=]+([A-Za-z0-9]{20,64})', html_text, re.IGNORECASE)
    if uid_m and tok_m and "comeet" in blob.lower():
        jobs = _extract_comeet_from_api(uid_m.group(1), tok_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs
    if "COMPANY_POSITIONS_DATA" in html_text:
        jobs = _extract_comeet_positions_from_html(html_text, company_number, company_name, career_url, now)
        if jobs:
            return jobs
    comeet_url_m = re.search(r"https?://(?:www\.)?comeet\.(?:com|co)/jobs/([A-Za-z0-9_\-]+)/([A-Za-z0-9.]+)", blob, re.IGNORECASE)
    if comeet_url_m:
        c_url = comeet_url_m.group(0)
        if c_url != url:
            st, _fu, ch = _fetch_html(c_url, timeout=SCRAPE_TIMEOUT_SECONDS)
            if st == 200 and ch:
                jobs = _extract_comeet_positions_from_html(ch, company_number, company_name, career_url, now)
                if jobs:
                    return jobs

    # 3. Ashby
    ash_m = re.search(r"jobs(?:\.eu)?\.ashbyhq\.com/([A-Za-z0-9_\-\.]+)", blob, re.IGNORECASE)
    if ash_m:
        jobs = _extract_ashby(ash_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 4. Lever
    lev_m = re.search(r"jobs(?:\.eu)?\.lever\.co/([A-Za-z0-9_\-\.]+)", blob, re.IGNORECASE)
    if lev_m:
        jobs = _extract_lever(lev_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 5. SmartRecruiters
    sr_m = re.search(r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9_\-]+)", blob, re.IGNORECASE)
    if sr_m:
        jobs = _extract_smartrecruiters(sr_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 6. Workable
    wk_m = re.search(r"apply\.workable\.com/([A-Za-z0-9_\-]+)", blob, re.IGNORECASE)
    if wk_m and wk_m.group(1).lower() not in {"api", "j"}:
        jobs = _extract_workable(wk_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 7. HiBob
    hb_m = re.search(r"([A-Za-z0-9\-]+)\.careers\.hibob\.com", blob, re.IGNORECASE)
    if hb_m:
        jobs = _extract_hibob(hb_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 8. Workday
    wd_m = re.search(r"https?://[A-Za-z0-9\-]+\.wd\d+\.myworkdayjobs\.com(?:/[A-Za-z0-9_\-]+){1,3}", blob, re.IGNORECASE)
    if wd_m:
        jobs = _extract_workday(wd_m.group(0), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 9. Recruitee
    rc_m = re.search(r"https?://([A-Za-z0-9\-]+)\.recruitee\.com", blob, re.IGNORECASE)
    if rc_m:
        jobs = _extract_recruitee(rc_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 10. BreezyHR
    bz_m = re.search(r"https?://([A-Za-z0-9\-]+)\.breezy\.hr", blob, re.IGNORECASE)
    if bz_m:
        jobs = _extract_breezy(bz_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    # 11. Pinpoint
    pp_m = re.search(r"https?://([A-Za-z0-9\-]+)\.pinpointhq\.com", blob, re.IGNORECASE)
    if pp_m:
        jobs = _extract_pinpoint(pp_m.group(1), company_number, company_name, career_url, now)
        if jobs:
            return jobs

    return []


# ---------------------------------------------------------------------------
# Strategy 2: JSON-LD JobPosting Extraction
# ---------------------------------------------------------------------------

def _iter_jsonld_job_postings(obj: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(obj, list):
        for item in obj:
            found.extend(_iter_jsonld_job_postings(item))
    elif isinstance(obj, dict):
        t = obj.get("@type")
        types = t if isinstance(t, list) else ([t] if isinstance(t, str) else [])
        if any(str(x).lower() == "jobposting" for x in types):
            found.append(obj)
        graph = obj.get("@graph")
        if graph:
            found.extend(_iter_jsonld_job_postings(graph))
    return found


def extract_jsonld_jobs(
    html_text: str,
    company_number: str,
    company_name: str,
    career_url: str,
    now: datetime,
) -> list[JobPosting]:
    """Extract schema.org JobPosting objects from JSON-LD script tags."""
    out: list[JobPosting] = []
    for m in _JSONLD_SCRIPT_RE.finditer(html_text):
        raw_json = m.group(1).strip()
        if not raw_json or "jobposting" not in raw_json.lower():
            continue
        try:
            data = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        for item in _iter_jsonld_job_postings(data):
            loc = ""
            jloc = item.get("jobLocation")
            if isinstance(jloc, list) and jloc:
                jloc = jloc[0]
            if isinstance(jloc, dict):
                addr = jloc.get("address")
                if isinstance(addr, dict):
                    parts = [
                        str(addr.get("addressLocality") or ""),
                        str(addr.get("addressCountry") or ""),
                    ]
                    loc = ", ".join(p for p in parts if p)
                elif isinstance(addr, str):
                    loc = addr
            mode = "Remote" if str(item.get("jobLocationType") or "").upper() == "TELECOMMUTE" else ""
            apply_url = str(item.get("url") or item.get("applyUrl") or career_url)
            job = _make_job_posting(
                company_number=company_number,
                company_name=company_name,
                career_page_url=career_url,
                title=str(item.get("title") or item.get("name") or ""),
                apply_url=apply_url,
                location=loc,
                description=str(item.get("description") or ""),
                explicit_work_mode=mode,
                posted_at_raw=item.get("datePosted"),
                extractor="jsonld",
                now=now,
            )
            if job:
                out.append(job)
    return out


# ---------------------------------------------------------------------------
# Strategy 3: Filtered HTML Job-Detail Link Extraction
# ---------------------------------------------------------------------------

def _is_ats_job_detail_url(abs_url: str) -> bool:
    low = abs_url.lower()
    host = _extract_host(low)
    path = urllib.parse.urlparse(low).path or ""
    segs = [s for s in path.split("/") if s]
    if "comeet.com" in host or "comeet.co" in host:
        return len(segs) >= 4 and segs[0] == "jobs"
    if "greenhouse.io" in host:
        return "jobs" in segs and len(segs) >= 3
    if "lever.co" in host:
        return len(segs) >= 2
    if "ashbyhq.com" in host:
        return len(segs) >= 2
    if "smartrecruiters.com" in host:
        return len(segs) >= 2
    if "myworkdayjobs.com" in host:
        return "job" in segs
    if "careers.hibob.com" in host:
        return "jobs" in segs and len(segs) >= 2
    return False


def _clean_anchor_title(anchor: str) -> str:
    title = _WS_RE.sub(" ", html_lib.unescape(anchor or "")).strip()
    # Strip leading/trailing CTA boilerplate like "Apply now for ..." / "...Apply now" / "...READ MORE"
    title = re.sub(r"^apply(?:\s+now)?\s+(?:for|to)\s+", "", title, flags=re.IGNORECASE).strip()
    title = re.sub(
        r"(?:\s*(?:\||•|·)\s*|\s*)(?:apply(?:\s+now)?|view\s+(?:role|job|details)|learn\s+more|read\s+more|more\s+(?:info|details))\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    ).strip()
    title = re.sub(r"(?<=[a-z])(?:apply\s+now|read\s+more|learn\s+more)\b.*$", "", title, flags=re.IGNORECASE).strip()
    # Split concatenated CamelCase/word boundaries caused by adjacent <div>/<span> inside <a>
    # e.g., "Senior DevOps EngineerEngineeringNetanya" -> keep only the first role segment if glued to Dept/Location
    title = re.sub(
        r"(?<=[a-z0-9])(?:Engineering|Data Science|Product|Marketing|Sales|Operations|Finance|Legal|R&D|HR|Design|Security|Netanya|Tel Aviv|Herzliya|Haifa|Jerusalem|Raanana|Ra'anana|Full[- ]?Time|Part[- ]?Time|Hybrid|Remote|On[- ]?site)\b.*$",
        "",
        title,
    ).strip(" -|•·,")
    # Reject single generic tokens / pure numbers
    if len(title) < 4 or len(title) > 120:
        return ""
    if title.lower() in _GENERIC_ANCHOR_TEXTS:
        return ""
    if re.fullmatch(r"[\d\s\-./+]+", title):
        return ""
    return title


def extract_html_job_links(
    html_text: str,
    final_url: str,
    company_number: str,
    company_name: str,
    career_url: str,
    now: datetime,
) -> list[JobPosting]:
    """Extract clean open position links from a career page HTML document."""
    page = _parse_html(html_text, final_url, 200)
    site_root = _root_domain(_extract_host(final_url))
    canon_root = canonicalize_url(final_url)
    canon_orig = canonicalize_url(career_url)

    out: list[JobPosting] = []
    seen_keys: set[tuple[str, str]] = set()

    for raw_href, raw_anchor in page.links:
        href = raw_href.strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
            continue
        abs_url = clean_url(urllib.parse.urljoin(final_url, href))
        if not abs_url:
            continue
        parsed = urllib.parse.urlparse(abs_url)
        host = (parsed.hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in _BAD_LINK_DOMAINS):
            continue
        if _BAD_HTML_LINK_RE.search(parsed.path or ""):
            continue

        canon = canonicalize_url(abs_url)
        if not canon or canon == canon_root or canon == canon_orig:
            continue

        is_ats_detail = _is_ats_job_detail_url(abs_url)
        same_org = bool(site_root and _root_domain(host) == site_root)
        if not (is_ats_detail or same_org):
            continue

        # Require job-detail path segment with trailing slug/ID, OR job query param
        decoded_path = urllib.parse.unquote(parsed.path or "").lower()
        segs = [s for s in decoded_path.split("/") if s]
        if segs and segs[-1] in {"index.html", "index.htm", "index.php"}:
            continue
        has_detail_seg = False
        for i, seg in enumerate(segs):
            if seg in _JOB_DETAIL_PATH_SEGMENTS and i + 1 < len(segs):
                next_seg = segs[i + 1]
                # Skip category/pagination/locale segments
                if next_seg not in {"page", "en", "he", "us", "il", "all", "search", "results", "category"}:
                    has_detail_seg = True
                    break
        q_keys = {k.lower() for k, _ in urllib.parse.parse_qsl(parsed.query)}
        has_job_query = bool(q_keys & {"job_id", "job", "gh_jid", "position", "position_id", "posting_id"})

        if not (is_ats_detail or has_detail_seg or has_job_query):
            continue

        title = _clean_anchor_title(raw_anchor)
        if not title:
            continue
        # Require at least one letter (Latin or Hebrew)
        if not re.search(r"[A-Za-z\u0590-\u05ff]", title):
            continue

        key = (canon, normalize_title(title))
        if key in seen_keys:
            continue
        seen_keys.add(key)

        job = _make_job_posting(
            company_number=company_number,
            company_name=company_name,
            career_page_url=career_url,
            title=title,
            apply_url=abs_url,
            extractor="html_links",
            now=now,
        )
        if job:
            out.append(job)

    return out


# ---------------------------------------------------------------------------
# Filtering, Deduplication & Per-Company Orchestration
# ---------------------------------------------------------------------------

def filter_jobs_for_israel_and_cap(
    jobs: list[JobPosting],
    *,
    israel_only: bool = True,
    max_per_company: int = 50,
) -> list[JobPosting]:
    """Keep Israel/Remote/unspecified jobs on large multinational boards (>25 jobs) and cap per company."""
    # Intra-company dedup by (canonical_url, normalized_title)
    deduped: list[JobPosting] = []
    seen: set[tuple[str, str]] = set()
    for j in jobs:
        k = (canonicalize_url(j.apply_url), normalize_title(j.title))
        if k in seen:
            continue
        seen.add(k)
        deduped.append(j)

    if israel_only and len(deduped) > 25:
        has_non_israel = any(j.location.strip() and not _is_israel_location(j.location) and "remote" not in j.location.lower() for j in deduped)
        if has_non_israel:
            filtered = [
                j
                for j in deduped
                if (
                    _is_israel_location(f"{j.location} {j.title}")
                    or j.work_mode == "Remote"
                    or not j.location.strip()
                )
            ]
            # Only apply if it kept something OR board clearly lists other countries
            if filtered or has_non_israel:
                deduped = filtered

    if max_per_company > 0 and len(deduped) > max_per_company:
        # Prioritize engineering / managerial roles when capping mega-boards
        deduped.sort(
            key=lambda j: (
                0 if j.field == "Software Engineering" else 1,
                0 if j.is_managerial else 1,
                j.job_age_days if j.job_age_days is not None else 9999,
            )
        )
        deduped = deduped[:max_per_company]

    return deduped


def scrape_company_career_page(
    company_number: str,
    company_name: str,
    career_url: str,
    *,
    israel_only: bool = True,
    max_per_company: int = 50,
    now: datetime | None = None,
) -> tuple[list[JobPosting], str]:
    """Extract open positions for one company. Returns (jobs, winning_extractor)."""
    ref_now = now or datetime.now(timezone.utc)
    if not career_url:
        return [], "none"

    # Fast path: direct ATS API call if URL is already an ATS board
    jobs = _try_ats_from_url_or_html(career_url, "", company_number, company_name, career_url, ref_now)
    if jobs:
        kept = filter_jobs_for_israel_and_cap(jobs, israel_only=israel_only, max_per_company=max_per_company)
        return kept, str(jobs[0].source_ids.get("extractor") or "ats")

    # Fetch career page HTML once and try embedded ATS -> JSON-LD -> HTML job links
    status, final_url, html_text = _fetch_html(career_url, timeout=SCRAPE_TIMEOUT_SECONDS)
    if status != 200 or not html_text:
        return [], f"http_{status}" if status else "fetch_error"

    jobs = _try_ats_from_url_or_html(final_url, html_text, company_number, company_name, career_url, ref_now)
    if jobs:
        kept = filter_jobs_for_israel_and_cap(jobs, israel_only=israel_only, max_per_company=max_per_company)
        return kept, str(jobs[0].source_ids.get("extractor") or "ats")

    jobs = extract_jsonld_jobs(html_text, company_number, company_name, career_url, ref_now)
    if jobs:
        kept = filter_jobs_for_israel_and_cap(jobs, israel_only=israel_only, max_per_company=max_per_company)
        return kept, "jsonld"

    jobs = extract_html_job_links(html_text, final_url, company_number, company_name, career_url, ref_now)
    if jobs:
        kept = filter_jobs_for_israel_and_cap(jobs, israel_only=israel_only, max_per_company=max_per_company)
        return kept, "html_links"

    return [], "no_jobs_found"


# ---------------------------------------------------------------------------
# Loading Enriched Companies, Batch Execution & Report Integration Loader
# ---------------------------------------------------------------------------

def load_enriched_career_companies(csv_path: str | Path | None = None) -> tuple[list[tuple[str, str, str]], str]:
    """Load deduplicated `(company_number, display_name, career_page_url)` entries."""
    candidates: list[Path]
    if csv_path is not None:
        candidates = [Path(csv_path)]
    else:
        candidates = list(DEFAULT_ENRICHED_CSV_CANDIDATES)

    best_path: Path | None = None
    best_entries: list[tuple[str, str, str]] = []

    for cand in candidates:
        if not cand.exists():
            continue
        entries: list[tuple[str, str, str]] = []
        try:
            with cand.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.reader(f)
                header = next(reader, [])
                if CAREER_URL_COLUMN not in header:
                    continue
                career_idx = header.index(CAREER_URL_COLUMN)
                num_idx = header.index(COL_NUMBER) if COL_NUMBER in header else 0
                he_idx = header.index(COL_NAME_HE) if COL_NAME_HE in header else 1
                en_idx = header.index(COL_NAME_EN) if COL_NAME_EN in header else 2
                for row in reader:
                    if career_idx >= len(row):
                        continue
                    c_url = row[career_idx].strip()
                    if not c_url:
                        continue
                    num = row[num_idx].strip() if num_idx < len(row) else ""
                    he = row[he_idx].strip() if he_idx < len(row) else ""
                    en = row[en_idx].strip() if en_idx < len(row) else ""
                    entries.append((num, _clean_display_company_name(en, he), c_url))
        except OSError:
            continue
        if entries:
            if best_path is None or cand.stat().st_mtime > best_path.stat().st_mtime:
                best_entries = entries
                best_path = cand

    source_label = str(best_path) if best_path else ""
    if not best_entries and csv_path is None and DEFAULT_CAREERS_CACHE_PATH.exists():
        source_label = str(DEFAULT_CAREERS_CACHE_PATH)
        with DEFAULT_CAREERS_CACHE_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                c_url = str(obj.get("career_page_url") or "").strip()
                if not c_url:
                    continue
                best_entries.append(
                    (
                        str(obj.get("company_number") or ""),
                        _clean_display_company_name(str(obj.get("name_en") or ""), str(obj.get("name_he") or "")),
                        c_url,
                    )
                )

    # Deduplicate targets by canonicalized career_page_url
    deduped: list[tuple[str, str, str]] = []
    seen_urls: set[str] = set()
    for num, name, c_url in best_entries:
        key = canonicalize_url(c_url) or c_url.lower().rstrip("/")
        if key in seen_urls:
            continue
        seen_urls.add(key)
        deduped.append((num, name, c_url))

    return deduped, source_label


def scrape_all_career_pages(
    *,
    csv_path: str | Path | None = None,
    output_json: str | Path = DEFAULT_CAREER_JOBS_PATH,
    summary_json: str | Path = DEFAULT_CAREER_JOBS_SUMMARY_PATH,
    workers: int = 16,
    limit: int | None = None,
    max_per_company: int = 50,
    israel_only: bool = True,
) -> dict[str, Any]:
    """Crawl all enriched company career pages concurrently and save normalized jobs JSON."""
    companies, source_label = load_enriched_career_companies(csv_path)
    if limit is not None and limit >= 0:
        companies = companies[:limit]

    print(
        f"Career Scraper: source={source_label or 'none'}, unique_career_pages={len(companies)}, "
        f"israel_only={israel_only}, max_per_company={max_per_company}",
        flush=True,
    )

    ref_now = datetime.now(timezone.utc)
    all_jobs: list[JobPosting] = []
    extractor_counts: Counter[str] = Counter()
    jobs_by_company: Counter[str] = Counter()
    companies_with_jobs = 0
    done = 0
    total = len(companies)
    lock = threading.Lock()
    t0 = time.monotonic()

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        futures = {
            executor.submit(
                scrape_company_career_page,
                num,
                name,
                c_url,
                israel_only=israel_only,
                max_per_company=max_per_company,
                now=ref_now,
            ): (num, name, c_url)
            for num, name, c_url in companies
        }
        for future in concurrent.futures.as_completed(futures):
            _num, name, _c_url = futures[future]
            try:
                jobs, extractor = future.result()
            except Exception as exc:
                jobs, extractor = [], f"error:{type(exc).__name__}"
            with lock:
                done += 1
                extractor_counts[extractor] += 1
                if jobs:
                    companies_with_jobs += 1
                    all_jobs.extend(jobs)
                    jobs_by_company[name] += len(jobs)
                if done % 25 == 0 or done == total:
                    elapsed = time.monotonic() - t0
                    print(
                        f"  [{done}/{total}] companies_with_jobs={companies_with_jobs} "
                        f"total_jobs={len(all_jobs)} elapsed={elapsed:.1f}s",
                        flush=True,
                    )

    out_p = Path(output_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(
        json.dumps(
            {
                "scraped_at": ref_now.isoformat(),
                "source_csv": source_label,
                "companies_scraped": total,
                "companies_with_jobs": companies_with_jobs,
                "jobs_total": len(all_jobs),
                "jobs": [j.to_dict() for j in all_jobs],
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    summary: dict[str, Any] = {
        "generated_at": ref_now.isoformat(),
        "source_csv": source_label,
        "output_json": str(out_p),
        "companies_scraped": total,
        "companies_with_jobs": companies_with_jobs,
        "jobs_total": len(all_jobs),
        "by_extractor": dict(extractor_counts.most_common()),
        "top_companies": [{"company": k, "open_positions": v} for k, v in jobs_by_company.most_common(25)],
        "samples": [
            {
                "company": j.company,
                "title": j.title,
                "location": j.location,
                "work_mode": j.work_mode,
                "field": j.field,
                "apply_url": j.apply_url,
                "extractor": j.source_ids.get("extractor", ""),
            }
            for j in all_jobs[:25]
        ],
    }
    sum_p = Path(summary_json)
    sum_p.parent.mkdir(parents=True, exist_ok=True)
    sum_p.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return summary


def load_career_page_jobs_file(path: str | Path, now: datetime | None = None) -> list[JobPosting]:
    """Load saved career-page jobs JSON back into normalized JobPosting objects."""
    p = Path(path)
    if not p.exists():
        return []
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = payload.get("jobs", []) if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
    ref_now = now or datetime.now(timezone.utc)
    jobs: list[JobPosting] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        company = str(item.get("company") or "").strip()
        if not title or not company:
            continue
        posted_at = item.get("posted_at")
        age_days = item.get("job_age_days")
        age_label = str(item.get("job_age_label") or "Unknown")
        if posted_at and age_days is None:
            _, age_days, age_label = _parse_posted_at(posted_at, ref_now)
        jobs.append(
            JobPosting(
                id=str(item.get("id") or f"cp_{len(jobs)}"),
                title=title,
                company=company,
                company_url=str(item.get("company_url") or ""),
                location=str(item.get("location") or ""),
                work_mode=str(item.get("work_mode") or "Unknown"),
                seniority=str(item.get("seniority") or ""),
                experience_min=item.get("experience_min"),
                experience_max=item.get("experience_max"),
                field=str(item.get("field") or ""),
                secondary_fields=list(item.get("secondary_fields") or []),
                role=str(item.get("role") or ""),
                role_slug=str(item.get("role_slug") or ""),
                tech_stack=list(item.get("tech_stack") or []),
                description=str(item.get("description") or ""),
                snippet=str(item.get("snippet") or ""),
                apply_url=str(item.get("apply_url") or ""),
                job_url=str(item.get("job_url") or item.get("apply_url") or ""),
                posted_at=posted_at,
                first_seen_at=item.get("first_seen_at"),
                job_age_days=age_days,
                job_age_label=age_label,
                applicants_count=item.get("applicants_count"),
                applicants_text=item.get("applicants_text"),
                source="career_page",
                sources=list(item.get("sources") or ["career_page"]),
                source_ids=dict(item.get("source_ids") or {}),
                is_ai=bool(item.get("is_ai", False)),
                is_managerial=bool(item.get("is_managerial", False)),
                is_startup=bool(item.get("is_startup", False)),
                funding_stage=item.get("funding_stage"),
                company_size=item.get("company_size"),
            )
        )
    return jobs


def print_career_jobs_summary(summary: dict[str, Any]) -> None:
    print("Career Page Jobs Scrape Complete")
    print(f"  Source CSV          : {summary['source_csv']}")
    print(f"  Companies Scraped   : {summary['companies_scraped']}")
    print(f"  Companies With Jobs : {summary['companies_with_jobs']}")
    print(f"  Total Open Jobs     : {summary['jobs_total']}")
    print(f"  Output JSON         : {summary['output_json']}")
    print("  By Extractor:")
    for ext, cnt in summary.get("by_extractor", {}).items():
        print(f"    {ext:<28} {cnt}")
