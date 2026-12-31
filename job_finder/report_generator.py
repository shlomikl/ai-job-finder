"""Interactive HTML5, Markdown, and JSON report generator (escaped, URL-validated, bilingual EN/HE)."""

from __future__ import annotations

import html
import json
import os
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from datetime import datetime, timezone
from job_finder.gemini_client import (
    API_KEY_MODELS,
    BROWSER_OAUTH_MODELS,
    DEFAULT_SETTINGS_PATH,
    generate_interview_prep_with_gemini,
)
from job_finder.llm_client import (
    generate_interview_prep_with_llm,
    resolve_active_provider,
)
from job_finder.interview_prep import generate_single_prep_plan
from job_finder.market_analyzer import analyze_market
from job_finder.models import (
    DedupStats,
    InterviewPrepPlan,
    JobPosting,
    MatchedJob,
    PipelineReport,
    PrepSectionContent,
    ResumeProfile,
    SearchPreferences,
)

_PREP_GEN_LOCK = threading.Lock()

WEB_ASSETS_DIR = Path(__file__).resolve().parent / "web_assets"
REPORT_ASSET_FILES = ("styles.css", "dashboard.js", "prep.js", "logo.svg")

# Matches Latin/technical terms (including multi-word English phrases, leading-digit time units
# like "18 hours ago", dash-joined titles like "Senior Backend Engineer — GenAI Platform",
# C++, C#, Node.js, 100M+, AI / ML) inside Hebrew prose for clean bidirectional isolation via .ltr-term.
_LATIN_TERM_RE = re.compile(
    r"(?:\d+[ \t]+[A-Za-z]|\d+[A-Za-z]|[A-Za-z])[A-Za-z0-9._+#/@\-]*"
    r"(?:[ \t]+(?:[/\-\u2013\u2014][ \t]+(?:\d+[A-Za-z]|[A-Za-z])|[A-Za-z0-9])[A-Za-z0-9._+#/@\-]*)*"
)


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _safe_priority_key(priority: str | None) -> str:
    key = (priority or "").strip().lower()
    return key if key in {"high", "medium", "low"} else "medium"


def _esc_he_bidi(value: object) -> str:
    """Escape text and wrap embedded Latin technical terms in .ltr-term spans for RTL Hebrew prose."""
    raw = str(value if value is not None else "")
    if not raw:
        return ""

    parts: list[str] = []
    pos = 0
    for match in _LATIN_TERM_RE.finditer(raw):
        start, end = match.span()
        token = match.group(0)

        # Keep sentence-ending punctuation outside the isolated LTR span (preserve C++, C#)
        trimmed = token.rstrip(".,:;!?/-\u2013\u2014 ")
        if not trimmed:
            continue
        actual_end = start + len(trimmed)

        if start > pos:
            parts.append(_esc(raw[pos:start]))
        parts.append(f'<span class="ltr-term">{_esc(trimmed)}</span>')
        pos = actual_end

    if pos < len(raw):
        parts.append(_esc(raw[pos:]))
    return "".join(parts)


_LOCATION_CITY_RULES: tuple[tuple[str, str, re.Pattern[str], str], ...] = (
    # Israeli cities
    ("tel aviv", "Tel Aviv", re.compile(r"\btel[\s\-]+aviv\b|תל[\s\-]+אביב", re.IGNORECASE), "israel"),
    ("herzliya", "Herzliya", re.compile(r"\bherzliy?a\b|הרצליה", re.IGNORECASE), "israel"),
    ("petah tikva", "Petah Tikva", re.compile(r"\bpetah[\s\-]+tikva\b|פתח[\s\-]+תקוו?ה", re.IGNORECASE), "israel"),
    ("ramat gan", "Ramat Gan", re.compile(r"\bramat[\s\-]+gan\b|רמת[\s\-]+גן", re.IGNORECASE), "israel"),
    ("haifa", "Haifa", re.compile(r"\bhaifa\b|חיפה", re.IGNORECASE), "israel"),
    ("jerusalem", "Jerusalem", re.compile(r"\bjerusalem\b|ירושלים", re.IGNORECASE), "israel"),
    ("ra'anana", "Ra'anana", re.compile(r"\bra['’`]?anana\b|רעננה", re.IGNORECASE), "israel"),
    ("yokneam", "Yokneam", re.compile(r"\byokneam\b|יקנעם", re.IGNORECASE), "israel"),
    ("rehovot", "Rehovot", re.compile(r"\brehovot\b|רחובות", re.IGNORECASE), "israel"),
    ("kfar saba", "Kfar Saba", re.compile(r"\bkfar[\s\-]+saba\b|כפר[\s\-]+סבא", re.IGNORECASE), "israel"),
    ("netanya", "Netanya", re.compile(r"\bnetanya\b|נתניה", re.IGNORECASE), "israel"),
    ("beer sheva", "Beer Sheva", re.compile(r"\bbe['’`]?er[\s\-]+sheva\b|באר[\s\-]+שבע", re.IGNORECASE), "israel"),
    ("caesarea", "Caesarea", re.compile(r"\bcaesarea\b|קיסריה", re.IGNORECASE), "israel"),
    ("hod hasharon", "Hod HaSharon", re.compile(r"\bhod[\s\-]+hasharon\b|הוד[\s\-]+השרון", re.IGNORECASE), "israel"),
    ("rosh haayin", "Rosh HaAyin", re.compile(r"\brosh[\s\-]+ha['’`]?ayin\b|ראש[\s\-]+העין", re.IGNORECASE), "israel"),
    ("modiin", "Modi'in", re.compile(r"\bmodi['’`]?in\b|מודיעין", re.IGNORECASE), "israel"),
    ("rishon lezion", "Rishon LeZion", re.compile(r"\brishon[\s\-]+le[\s\-]?zion\b|ראשון[\s\-]+לציון", re.IGNORECASE), "israel"),
    ("nes ziona", "Nes Ziona", re.compile(r"\bnes[\s\-]+ziona\b|נס[\s\-]+ציונה", re.IGNORECASE), "israel"),
    # US cities
    ("new york", "New York", re.compile(r"\bnew[\s\-]+york\b|\bnyc\b", re.IGNORECASE), "united states"),
    ("san francisco", "San Francisco", re.compile(r"\bsan[\s\-]+francisco\b", re.IGNORECASE), "united states"),
    ("palo alto", "Palo Alto", re.compile(r"\bpalo[\s\-]+alto\b", re.IGNORECASE), "united states"),
    ("redmond", "Redmond", re.compile(r"\bredmond\b", re.IGNORECASE), "united states"),
    ("austin", "Austin", re.compile(r"\baustin\b", re.IGNORECASE), "united states"),
    ("dallas", "Dallas", re.compile(r"\bdallas\b", re.IGNORECASE), "united states"),
    ("redwood city", "Redwood City", re.compile(r"\bredwood[\s\-]+city\b", re.IGNORECASE), "united states"),
    ("boston", "Boston", re.compile(r"\bboston\b", re.IGNORECASE), "united states"),
    ("seattle", "Seattle", re.compile(r"\bseattle\b", re.IGNORECASE), "united states"),
    # Global cities
    ("london", "London", re.compile(r"\blondon\b", re.IGNORECASE), "europe"),
    ("berlin", "Berlin", re.compile(r"\bberlin\b", re.IGNORECASE), "europe"),
    ("cologne", "Cologne", re.compile(r"\bcologne\b|\bk[oö]ln\b", re.IGNORECASE), "europe"),
    ("pune", "Pune", re.compile(r"\bpune\b", re.IGNORECASE), "india"),
    ("bangalore", "Bangalore", re.compile(r"\bbangalore\b|\bbengaluru\b", re.IGNORECASE), "india"),
    ("singapore", "Singapore", re.compile(r"\bsingapore\b", re.IGNORECASE), "asia-pacific"),
)

# NOTE: Do NOT include `il` in the US state list because `, il` denotes Israel in Israeli tech feeds.
_LOCATION_REGION_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("israel", "Israel (All)", re.compile(r"\bisrael\b|ישראל|(?:^|[,\s\-/])il\b", re.IGNORECASE)),
    (
        "united states",
        "United States",
        re.compile(
            r"\bunited[\s\-]+states\b|\busa\b|\bu\.s\.a?\.?\b|\bamerica\b|\bnorth[\s\-]+america\b"
            r"|(?:,\s*(?:us|ca|ny|wa|tx|ma|fl|co|va|ga|nc|nj|pa)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "europe",
        "Europe",
        re.compile(
            r"\beurope\b|\bemea\b|\bgermany\b|\bunited[\s\-]+kingdom\b|\buk\b|\bfrance\b"
            r"|\bnetherlands\b|\bspain\b|\bpoland\b|\bireland\b|\bswitzerland\b|\bsweden\b|\bitaly\b"
            r"|(?:,\s*de\b)",
            re.IGNORECASE,
        ),
    ),
    ("india", "India", re.compile(r"\bindia\b|\bhyderabad\b|\bmumbai\b|\bdelhi\b|\bnoida\b|\bgurgaon\b", re.IGNORECASE)),
    (
        "asia-pacific",
        "Asia-Pacific",
        re.compile(
            r"\bapac\b|\bjapan\b|\btokyo\b|\baustralia\b|\bsydney\b|\bkorea\b|\btaiwan\b|\bchina\b|\bhong[\s\-]+kong\b",
            re.IGNORECASE,
        ),
    ),
)

_LOCATION_REMOTE_RE = re.compile(r"\bremote\b|מרחוק", re.IGNORECASE)
_LOCATION_REGION_LABELS: dict[str, str] = {
    **{key: label for key, label, _ in _LOCATION_REGION_RULES},
    "remote": "Remote",
    "unspecified": "Unspecified",
}
_LOCATION_REGION_ORDER: tuple[str, ...] = (
    "israel",
    "united states",
    "europe",
    "india",
    "asia-pacific",
    "remote",
    "unspecified",
)
_LOCATION_CITY_LABELS: dict[str, str] = {key: label for key, label, _, _ in _LOCATION_CITY_RULES}


def _extract_location_keys(raw_location: str, work_mode: str = "") -> list[str]:
    """Normalize a raw job location string into canonical region/city filter keys."""
    loc = (raw_location or "").strip()
    keys: list[str] = []
    seen: set[str] = set()

    def _add(k: str) -> None:
        if k and k not in seen:
            seen.add(k)
            keys.append(k)

    if loc:
        for city_key, _label, pattern, parent_region in _LOCATION_CITY_RULES:
            if pattern.search(loc):
                _add(city_key)
                _add(parent_region)
        for region_key, _label, pattern in _LOCATION_REGION_RULES:
            if pattern.search(loc):
                _add(region_key)
    else:
        _add("unspecified")

    if (loc and _LOCATION_REMOTE_RE.search(loc)) or (work_mode or "").strip().lower() == "remote":
        _add("remote")

    return keys


def safe_external_url(url: str | None) -> str:
    """Validate that an external URL uses http or https; otherwise return empty string."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urllib.parse.urlsplit(raw)
    except ValueError:
        return ""
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return raw
    return ""


def _safe_rel_path(path: str | None) -> str:
    raw = (path or "").strip().replace("\\", "/")
    if not raw or ".." in raw or raw.startswith("/") or ":" in raw:
        return ""
    return raw


def _score_tier_class(score: int) -> str:
    """Return semantic score tier class: >=85 emerald, >=70 blue, >=55 amber, <55 slate."""
    if score >= 85:
        return "score-excellent"
    if score >= 70:
        return "score-good"
    if score >= 55:
        return "score-fair"
    return "score-low"


def _source_badge(source: str) -> str:
    label_map = {
        "both": "LinkedIn + Goozali",
        "linkedin": "LinkedIn",
        "goozali": "Goozali",
        "career_page": "Career Page",
    }
    css_map = {
        "both": "badge-source-both",
        "linkedin": "badge-source-linkedin",
        "goozali": "badge-source-goozali",
        "career_page": "badge-source-career_page",
    }
    label = label_map.get(source, source or "Goozali")
    css = css_map.get(source, "badge-source-goozali")
    return f'<span class="badge {css}"><span class="ltr-term">{_esc(label)}</span></span>'


def _work_mode_badge(work_mode: str, is_he: bool = False) -> str:
    mode = work_mode or "Unknown"
    css_map = {
        "Remote": "badge-mode-remote",
        "Hybrid": "badge-mode-hybrid",
        "On-site": "badge-mode-onsite",
    }
    css = css_map.get(mode, "badge-mode-unknown")
    if is_he:
        he_map = {
            "Remote": "עבודה מרחוק",
            "Hybrid": "היברידי",
            "On-site": "מהמשרד",
            "Unknown": "לא צוין",
        }
        label = he_map.get(mode, mode)
    else:
        label = mode
    return f'<span class="badge {css}">{_esc(label)}</span>'


def _format_applicants_cell(count: int | None, text: str | None) -> str:
    if count is not None:
        primary = f"{count:,}"
        sub = (
            f'<div class="metric-sub" title="{_esc(text)}">{_esc(text)}</div>'
            if text and text.strip().lower() != f"{count} applicants"
            else '<div class="metric-sub">applicants</div>'
        )
        return f'<div class="metric-primary">{_esc(primary)}</div>{sub}'
    if text:
        return f'<div class="metric-primary" title="{_esc(text)}">{_esc(text)}</div>'
    return '<span class="muted">N/A</span>'


def _format_age_cell(days: int | None, label: str) -> str:
    primary = label or "Unknown"
    if days is not None:
        day_word = "day" if days == 1 else "days"
        sub = f'<div class="metric-sub tabular">{days} {day_word}</div>'
        return f'<div class="metric-primary">{_esc(primary)}</div>{sub}'
    return f'<div class="metric-primary muted">{_esc(primary)}</div>'


def _render_breakdown_bars(breakdown: dict[str, float]) -> str:
    labels = [
        ("skills", "Skills"),
        ("title", "Role / Title"),
        ("seniority", "Seniority"),
        ("keywords", "Keywords"),
        ("location_mode", "Location & Mode"),
    ]
    rows: list[str] = []
    for key, label in labels:
        val = max(0.0, min(100.0, float(breakdown.get(key, 0.0))))
        rows.append(
            '<div class="breakdown-item">'
            f'<span>{_esc(label)}</span>'
            f'<div class="mini-bar-track"><div class="mini-bar-fill" style="width:{val:.0f}%"></div></div>'
            f'<span class="tabular muted" style="text-align:end;">{val:.0f}%</span>'
            "</div>"
        )
    return f'<div class="breakdown-list">{"".join(rows)}</div>'


def _render_prep_cell_inner(item: MatchedJob, en_rel: str, he_rel: str) -> str:
    job = item.job
    if en_rel or he_rel:
        prep_links = []
        if en_rel:
            prep_links.append(
                f'<a class="prep-pill prep-pill-en" href="{_esc(en_rel)}" title="English Interview Prep Plan">EN</a>'
            )
        if he_rel:
            prep_links.append(
                f'<a class="prep-pill prep-pill-he" href="{_esc(he_rel)}" title="תוכנית הכנה לראיון בעברית" lang="he">עברית</a>'
            )
        return f'<div class="prep-links">{"".join(prep_links)}</div>'
    return (
        '<button type="button" class="btn btn-xs prep-gen-btn" data-generate-prep '
        f'data-job-id="{_esc(job.id)}" '
        f'data-job-rank="{item.rank}" '
        f'data-job-company="{_esc(job.company)}" '
        f'data-job-title="{_esc(job.title)}" '
        f'aria-label="Generate interview prep for {_esc(job.title)} at {_esc(job.company)}">'
        "Generate Prep</button>"
    )


def _render_detail_prep_inner(item: MatchedJob, en_rel: str, he_rel: str) -> str:
    job = item.job
    parts: list[str] = []
    if en_rel:
        parts.append(f'<a class="btn btn-sm" href="{_esc(en_rel)}">Prep Plan (EN)</a>')
    if he_rel:
        parts.append(
            f'<a class="btn btn-sm" href="{_esc(he_rel)}" lang="he">תוכנית הכנה (עברית)</a>'
        )
    if parts:
        return "".join(parts)
    return (
        '<button type="button" class="btn btn-sm prep-gen-btn" data-generate-prep '
        f'data-job-id="{_esc(job.id)}" '
        f'data-job-rank="{item.rank}" '
        f'data-job-company="{_esc(job.company)}" '
        f'data-job-title="{_esc(job.title)}">'
        "Generate Prep (EN / HE)</button>"
    )


def _render_job_row_pair(item: MatchedJob) -> str:
    job = item.job
    score_cls = _score_tier_class(item.match_score)
    detail_id = f"detail-row-{item.rank}"

    apply_href = safe_external_url(job.apply_url)
    listing_href = safe_external_url(job.job_url)
    company_href = safe_external_url(job.company_url)
    primary_href = apply_href or listing_href

    title_html = (
        f'<a class="job-title-link" href="{_esc(primary_href)}" target="_blank" rel="noopener noreferrer">'
        f'<span>{_esc(job.title)}</span><span class="ext-icon" aria-hidden="true">&#8599;</span></a>'
        if primary_href
        else f'<span class="job-title-link">{_esc(job.title)}</span>'
    )

    preview_matched = "".join(
        f'<span class="chip chip-matched">{_esc(s)}</span>' for s in item.matched_skills[:4]
    )
    preview_missing = "".join(
        f'<span class="chip chip-missing">-{_esc(s)}</span>' for s in item.missing_skills[:2]
    )
    chips_preview = (
        f'<div class="chip-list job-sub-chips">{preview_matched}{preview_missing}</div>'
        if (preview_matched or preview_missing)
        else ""
    )

    company_html = (
        f'<a class="company-name" href="{_esc(company_href)}" target="_blank" rel="noopener noreferrer">{_esc(job.company)}</a>'
        if company_href
        else f'<span class="company-name">{_esc(job.company)}</span>'
    )

    en_rel = _safe_rel_path(item.prep_en_path)
    he_rel = _safe_rel_path(item.prep_he_path)
    prep_html = (
        f'<div class="prep-cell-inner" data-prep-cell="{_esc(job.id)}">'
        f"{_render_prep_cell_inner(item, en_rel, he_rel)}"
        "</div>"
    )

    # Searchable aggregate text for client-side live filtering (escaped attribute)
    search_blob = " ".join(
        filter(
            None,
            [
                job.title,
                job.company,
                job.location,
                job.work_mode,
                job.seniority,
                job.field,
                job.role,
                " ".join(job.tech_stack),
                " ".join(item.matched_skills),
                " ".join(item.missing_skills),
            ],
        )
    ).lower()

    app_attr = str(job.applicants_count) if job.applicants_count is not None else ""
    age_attr = str(job.job_age_days) if job.job_age_days is not None else ""
    loc_keys = _extract_location_keys(job.location, job.work_mode)
    loc_attr = f"|{'|'.join(loc_keys)}|" if loc_keys else ""

    # Detail row content
    all_matched_chips = "".join(
        f'<span class="chip chip-matched">{_esc(s)}</span>' for s in item.matched_skills
    ) or '<span class="muted">None detected</span>'
    all_missing_chips = "".join(
        f'<span class="chip chip-missing">{_esc(s)}</span>' for s in item.missing_skills
    ) or '<span class="muted">No major skill gaps</span>'
    reasons_li = "".join(f"<li>{_esc(r)}</li>" for r in item.match_reasons)
    reasons_html = (
        f'<ul class="reasons-list">{reasons_li}</ul>'
        if reasons_li
        else '<p class="muted" style="margin:0;">Ranked by weighted resume alignment.</p>'
    )
    snippet_text = (job.snippet or job.description[:320] or "").strip()
    snippet_html = (
        f'<div class="detail-block"><div class="detail-section-title">Role Summary</div>'
        f'<p class="snippet-text">{_esc(snippet_text)}</p></div>'
        if snippet_text
        else ""
    )

    detail_action_links: list[str] = []
    if apply_href:
        detail_action_links.append(
            f'<a class="btn btn-sm btn-primary" href="{_esc(apply_href)}" target="_blank" rel="noopener noreferrer">Apply Now &#8599;</a>'
        )
    if listing_href and listing_href != apply_href:
        detail_action_links.append(
            f'<a class="btn btn-sm" href="{_esc(listing_href)}" target="_blank" rel="noopener noreferrer">View Listing &#8599;</a>'
        )
    if company_href:
        detail_action_links.append(
            f'<a class="btn btn-sm" href="{_esc(company_href)}" target="_blank" rel="noopener noreferrer">Company Page &#8599;</a>'
        )
    detail_action_links.append(
        f'<span class="detail-prep-slot" data-detail-prep="{_esc(job.id)}">'
        f"{_render_detail_prep_inner(item, en_rel, he_rel)}"
        "</span>"
    )

    links_block = (
        f'<div class="detail-links">{"".join(detail_action_links)}</div>'
        if detail_action_links
        else ""
    )

    return f"""
      <tr class="job-row"
          data-rank="{item.rank}"
          data-job-id="{_esc(job.id)}"
          data-match="{item.match_score}"
          data-applicants="{_esc(app_attr)}"
          data-age="{_esc(age_attr)}"
          data-source="{_esc(job.source)}"
          data-work-mode="{_esc(job.work_mode or 'Unknown')}"
          data-location-keys="{_esc(loc_attr)}"
          data-seniority="{_esc((job.seniority or '').lower())}"
          data-field="{_esc((job.field or '').lower())}"
          data-is-ai="{"true" if job.is_ai else "false"}"
          data-is-managerial="{"true" if job.is_managerial else "false"}"
          data-company="{_esc(job.company.lower())}"
          data-search="{_esc(search_blob)}"
          data-detail-id="{_esc(detail_id)}">
        <td class="rank-num">#{item.rank}</td>
        <td class="job-title-cell">
          {title_html}
          {chips_preview}
        </td>
        <td class="company-cell">
          {company_html}
          <div class="company-meta">
            <span>{_esc(job.location or "Unspecified")}</span>
            {_work_mode_badge(job.work_mode)}
          </div>
        </td>
        <td>{_source_badge(job.source)}</td>
        <td>
          <div class="score-cell {score_cls}">
            <span class="badge score-pill">{item.match_score}%</span>
            <div class="score-bar-track" aria-hidden="true">
              <div class="score-bar-fill" style="width:{max(0, min(100, item.match_score))}%"></div>
            </div>
          </div>
        </td>
        <td>{_format_applicants_cell(job.applicants_count, job.applicants_text)}</td>
        <td>{_format_age_cell(job.job_age_days, job.job_age_label)}</td>
        <td>{prep_html}</td>
        <td class="applied-cell">
          <label class="applied-toggle" for="applied-cb-{item.rank}">
            <input type="checkbox"
                   id="applied-cb-{item.rank}"
                   class="applied-checkbox"
                   data-applied-checkbox
                   data-job-id="{_esc(job.id)}"
                   aria-label="Mark {_esc(job.title)} at {_esc(job.company)} as applied" />
            <span class="applied-label" data-applied-label>No</span>
          </label>
        </td>
        <td>
          <button type="button"
                  class="expand-btn"
                  data-expand-btn
                  aria-expanded="false"
                  aria-controls="{_esc(detail_id)}"
                  aria-label="Toggle details for {_esc(job.title)} at {_esc(job.company)}">
            <span class="chevron" aria-hidden="true">&#9660;</span>
          </button>
        </td>
      </tr>
      <tr id="{_esc(detail_id)}" class="detail-row" hidden>
        <td colspan="10">
          <div class="detail-panel">
            <div>
              <div class="detail-block">
                <div class="detail-section-title">Weighted Score Breakdown</div>
                {_render_breakdown_bars(item.score_breakdown)}
              </div>
              <div class="detail-block">
                <div class="detail-section-title">Match Reasons</div>
                {reasons_html}
              </div>
            </div>
            <div>
              <div class="detail-block">
                <div class="detail-section-title">Matched Skills ({len(item.matched_skills)})</div>
                <div class="chip-list">{all_matched_chips}</div>
              </div>
              <div class="detail-block">
                <div class="detail-section-title">Missing / Gap Skills ({len(item.missing_skills)})</div>
                <div class="chip-list">{all_missing_chips}</div>
              </div>
              {snippet_html}
              {links_block}
            </div>
          </div>
        </td>
      </tr>
    """


def _render_user_account_controls() -> str:
    return (
        '<a id="auth-signin-link" class="btn btn-sm user-signin-btn" href="/login" title="Sign in or manage your account">'
        '<svg class="user-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
        '<path fill="currentColor" d="M12 12a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9zm0 2.25c-4.42 0-8 2.24-8 5v1.25h16v-1.25c0-2.76-3.58-5-8-5z"/>'
        "</svg>"
        "<span>Sign In</span>"
        "</a>"
        '<details id="auth-user-menu" class="user-menu" hidden>'
        '<summary class="btn btn-sm user-menu-trigger" aria-label="Account menu">'
        '<span id="auth-user-avatar" class="user-avatar" aria-hidden="true">?</span>'
        '<span id="auth-user-pill" class="user-menu-name">Account</span>'
        '<span class="user-menu-caret" aria-hidden="true">&#9662;</span>'
        "</summary>"
        '<div class="user-menu-dropdown" role="menu">'
        '<div class="user-menu-header">'
        '<strong id="auth-user-dropdown-name">Signed in</strong>'
        '<span id="auth-user-email" class="muted"></span>'
        "</div>"
        '<a class="user-menu-item" href="/preferences" role="menuitem">Preferences &amp; Filters</a>'
        '<a class="user-menu-item" href="/#ai-resume-panel" role="menuitem">AI Resume &amp; LLM Keys</a>'
        '<button id="auth-logout-btn" type="button" class="user-menu-item user-menu-danger" role="menuitem">Sign Out</button>'
        "</div>"
        "</details>"
    )


def _render_warnings_box(warnings: list[str]) -> str:
    if not warnings:
        return ""
    items = "".join(f"<li>{_esc(w)}</li>" for w in warnings)
    return (
        '<section class="warnings-box" role="alert">'
        "<strong>Pipeline Notices</strong>"
        f"<ul>{items}</ul>"
        "</section>"
    )


def render_index_html(report: PipelineReport) -> str:
    rows = "\n".join(_render_job_row_pair(item) for item in report.matched_jobs)
    total_jobs = len(report.matched_jobs)

    awaiting_upload = report.resume.source_file == "<awaiting-upload>"
    if not rows:
        if awaiting_upload:
            rows = (
                '<tr class="empty-row"><td colspan="10">'
                "No resume uploaded yet. Save your <strong>Gemini API key</strong> and upload a resume "
                "(<code>.pdf</code>, <code>.docx</code>, <code>.md</code>, <code>.txt</code>) above to analyze with "
                "<strong>Gemini AI</strong> and rank all available jobs."
                "</td></tr>"
            )
        else:
            rows = (
                '<tr class="empty-row"><td colspan="10">'
                "No matching jobs found. Upload a resume above or adjust your UI filters."
                "</td></tr>"
            )
    else:
        rows += (
            '\n<tr id="empty-filter-row" class="empty-row" hidden>'
            '<td colspan="10">No jobs match your current dashboard filters. Click <strong>Reset filters</strong> to view all opportunities.</td>'
            "</tr>"
        )

    is_resume_only = report.mode == "resume_only"
    demo_badge = '<span class="badge badge-demo">Demo Sample Run</span>' if report.is_demo else ""

    unique_fields = sorted({(m.job.field or "").strip() for m in report.matched_jobs if (m.job.field or "").strip()})
    field_options_html = "".join(
        f'<option value="{_esc(f.lower())}">{_esc(f)}</option>' for f in unique_fields
    )

    loc_counts: dict[str, int] = {}
    for m in report.matched_jobs:
        for lk in _extract_location_keys(m.job.location, m.job.work_mode):
            loc_counts[lk] = loc_counts.get(lk, 0) + 1

    region_opts = "".join(
        f'<option value="{_esc(rk)}">{_esc(_LOCATION_REGION_LABELS[rk])} ({loc_counts[rk]})</option>'
        for rk in _LOCATION_REGION_ORDER
        if loc_counts.get(rk, 0) > 0
    )
    city_keys_present = sorted(
        (ck for ck in _LOCATION_CITY_LABELS if loc_counts.get(ck, 0) > 0),
        key=lambda ck: (-loc_counts[ck], _LOCATION_CITY_LABELS[ck]),
    )
    city_opts = "".join(
        f'<option value="{_esc(ck)}">{_esc(_LOCATION_CITY_LABELS[ck])} ({loc_counts[ck]})</option>'
        for ck in city_keys_present
    )
    loc_groups: list[str] = []
    if region_opts:
        loc_groups.append(f'<optgroup label="Regions">{region_opts}</optgroup>')
    if city_opts:
        loc_groups.append(f'<optgroup label="Cities">{city_opts}</optgroup>')
    location_options_html = "".join(loc_groups)
    browser_opts = "".join(
        f'<option value="{_esc(m)}">{_esc(m)}</option>' for m in BROWSER_OAUTH_MODELS
    )
    api_opts = "".join(
        f'<option value="{_esc(m)}">{_esc(m)}</option>' for m in API_KEY_MODELS
    )
    model_options_html = (
        f'<optgroup label="Google Browser Auth (Antigravity)">{browser_opts}</optgroup>'
        f'<optgroup label="API Key Models (Optional)">{api_opts}</optgroup>'
    )

    avg_score = (
        round(sum(m.match_score for m in report.matched_jobs) / total_jobs, 1)
        if total_jobs
        else 0.0
    )
    top_score = max((m.match_score for m in report.matched_jobs), default=0)

    exp_part = (
        f" &middot; {report.resume.years_experience}+ yrs exp"
        if report.resume.years_experience
        else ""
    )

    # Compact Market Insights & Resume Improvements preview
    insights = report.market_insights
    missing_chips = "".join(
        f'<span class="chip chip-missing">{_esc(s.skill)} ({s.pct_of_jobs:.0f}%)</span>'
        for s in insights.high_roi_missing_skills[:6]
    ) or '<span class="muted">Strong coverage — no major recurring skill gaps detected.</span>'

    top_proposals_li = "".join(
        f'<li><span class="badge badge-prio-{_safe_priority_key(p.priority)}">{_esc(p.priority)}</span> '
        f'<strong>{_esc(p.title)}</strong></li>'
        for p in insights.resume_improvements[:3]
    ) or '<li class="muted">No resume adjustments flagged.</li>'

    return f"""<!DOCTYPE html>
<html lang="en" dir="ltr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>RolePulse - Your Friendly AI Job Finder ({_esc(report.resume.candidate_name)})</title>
  <link rel="icon" type="image/svg+xml" href="assets/logo.svg" />
  <link rel="stylesheet" href="assets/styles.css" />
</head>
<body data-generated-at="{_esc(report.generated_at)}">
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <div class="brand-row">
          <img class="brand-logo" src="assets/logo.svg" alt="RolePulse logo" width="34" height="34" />
          <h1 class="brand-title">RolePulse - Your Friendly AI Job Finder</h1>
          <span id="gemini-status-badge" class="badge badge-gemini-missing">Gemini AI: Sign in Needed</span>
          {demo_badge}
        </div>
        <p class="brand-meta">
          {_esc("Upload a resume below to start" if awaiting_upload else f"{report.resume.candidate_name} · {report.resume.seniority}{exp_part}")} &middot; Generated {_esc(report.generated_at)}
        </p>
      </div>
      <nav class="nav-actions" aria-label="Primary navigation">
        <a class="btn btn-primary" href="index.html">Matches ({total_jobs})</a>
        <a class="btn" href="market-insights.html">Market Insights</a>
        <a class="btn" href="/preferences" data-preferences-link>Preferences</a>
        <a class="btn" href="#ai-resume-panel">AI Resume &amp; LLM</a>
        {_render_user_account_controls()}
        <button type="button" class="btn theme-toggle" data-theme-toggle data-label-dark="Dark" data-label-light="Light" aria-pressed="false">Dark</button>
      </nav>
    </div>
  </header>

  <main class="container">
    {_render_warnings_box(report.warnings)}

    <!-- Live Job Feed Sync Bar -->
    <section id="job-sync-bar" class="sync-bar" role="region" aria-label="Job feed sync status">
      <div class="sync-bar-meta">
        <span id="sync-status-dot" class="sync-dot" aria-hidden="true"></span>
        <span id="sync-status-text" role="status" aria-live="polite">Last updated {_esc(report.generated_at)}</span>
        <span id="sync-next-run" class="sync-sub muted"></span>
      </div>
      <div class="sync-bar-actions">
        <button id="sync-reload-btn" type="button" class="btn btn-sm btn-success" hidden>New jobs available &mdash; Reload</button>
        <button id="refresh-jobs-btn" type="button" class="btn btn-sm">Refresh Jobs Now</button>
      </div>
    </section>

    <!-- AI Resume Upload & Multi-LLM Configuration Panel -->
    <section id="ai-resume-panel" class="card ai-panel" aria-label="AI Resume Upload and LLM Settings">
      <div class="card-header">
        <div>
          <h2 class="card-title">AI Resume Upload &amp; LLM Provider</h2>
          <p class="card-subtitle">Manual trigger only &mdash; choose Gemini, Claude, OpenAI GPT, or an OpenAI-compatible API, then upload a resume to rank {report.dedup_stats.unique_total} unique jobs.</p>
        </div>
      </div>

      <div class="ai-panel-grid">
        <div class="ai-subpanel">
          <div class="ai-subpanel-title">1. AI LLM Connection</div>
          <div class="llm-provider-row">
            <label for="llm-provider-select" class="sr-only">LLM Provider</label>
            <select id="llm-provider-select" class="select" aria-label="LLM provider">
              <option value="gemini">Google Gemini (Browser Auth or API Key)</option>
              <option value="claude">Anthropic Claude (API Key)</option>
              <option value="openai">OpenAI GPT (API Key)</option>
              <option value="openai_compatible">OpenAI-Compatible (Ollama / OpenRouter / Custom)</option>
            </select>
          </div>
          <div class="gemini-auth-bar">
            <button id="gemini-browser-login-btn" type="button" class="btn btn-primary">Sign in with Google (Browser Auth)</button>
            <div class="filter-field" style="flex:0 0 205px;">
              <label for="gemini-model-select" class="sr-only">LLM Model</label>
              <select id="gemini-model-select" class="select" aria-label="LLM model">
                {model_options_html}
              </select>
            </div>
            <button id="gemini-logout-btn" type="button" class="btn btn-sm" hidden>Sign Out</button>
          </div>
          <div id="llm-api-key-panel" class="llm-api-key-panel" hidden>
            <div class="gemini-config-row">
              <div class="filter-field" style="flex:1 1 200px;">
                <label for="llm-api-key-input" id="llm-api-key-label">Provider API Key</label>
                <input id="llm-api-key-input" class="input" type="password" placeholder="sk-... (saved locally in config/settings.json)" autocomplete="off" />
              </div>
              <div class="filter-field" style="flex:1 1 200px;" id="llm-base-url-wrap" hidden>
                <label for="llm-base-url-input">Base URL</label>
                <input id="llm-base-url-input" class="input" type="url" placeholder="http://127.0.0.1:11434/v1" autocomplete="off" />
              </div>
              <button id="save-llm-btn" type="button" class="btn btn-sm btn-primary" style="align-self:flex-end;">Save</button>
            </div>
          </div>
          <div id="gemini-config-status" class="ai-status-line" role="status" aria-live="polite">Checking LLM connection...</div>
          <div id="gemini-auth-link-slot" class="gemini-auth-link-slot" hidden></div>
          <details id="gemini-advanced-key" class="gemini-advanced-details">
            <summary>Advanced: Use a Gemini API Key instead (optional)</summary>
            <div class="gemini-config-row">
              <div class="filter-field" style="flex:1 1 200px;">
                <label for="gemini-api-key-input">Gemini API Key</label>
                <input id="gemini-api-key-input" class="input" type="password" placeholder="AIza... (optional, saved locally in config/settings.json)" autocomplete="off" />
              </div>
              <button id="save-gemini-btn" type="button" class="btn btn-sm btn-primary" style="align-self:flex-end;">Save Key</button>
            </div>
          </details>
        </div>

        <div class="ai-subpanel">
          <div class="ai-subpanel-title">2. Upload Resume &amp; Analyze with Gemini</div>
          <div id="resume-dropzone" class="upload-dropzone">
            <input id="resume-upload-input" class="upload-input" type="file" accept=".pdf,.docx,.md,.txt" />
            <div class="upload-prompt">
              <strong id="resume-file-label">Choose or drop a resume file</strong>
              <span class="muted">Supports .pdf, .docx, .md, .txt (never auto-reads resumes/ folder)</span>
            </div>
          </div>
          <div class="upload-actions">
            <button id="analyze-resume-btn" type="button" class="btn btn-primary" disabled>Analyze with Gemini &amp; Find Matches</button>
            <span id="resume-upload-status" class="ai-status-line" role="status" aria-live="polite"></span>
          </div>
        </div>
      </div>
    </section>

    <section class="kpi-grid" aria-label="Summary metrics">
      <div class="kpi-card">
        <div class="kpi-label">Total Analyzed</div>
        <div class="kpi-value">{report.dedup_stats.raw_total}</div>
        <div class="kpi-sub">LinkedIn: {report.dedup_stats.linkedin_count} &middot; Goozali: {report.dedup_stats.goozali_count}{f" &middot; Career Pages: {report.dedup_stats.career_page_count}" if report.dedup_stats.career_page_count else ""}</div>
      </div>
      <div class="kpi-card kpi-blue">
        <div class="kpi-label">Unique Jobs</div>
        <div class="kpi-value">{report.dedup_stats.unique_total}</div>
        <div class="kpi-sub">{total_jobs} loaded (filter live below)</div>
      </div>
      <div class="kpi-card kpi-emerald">
        <div class="kpi-label">Duplicates Removed</div>
        <div class="kpi-value">{report.dedup_stats.duplicates_removed}</div>
        <div class="kpi-sub">{report.dedup_stats.matched_both} merged across both platforms</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">Average Match %</div>
        <div class="kpi-value">{avg_score}%</div>
        <div class="kpi-sub">Weighted resume alignment</div>
      </div>
      <div class="kpi-card kpi-emerald">
        <div class="kpi-label">Top Match %</div>
        <div class="kpi-value">{top_score}%</div>
        <div class="kpi-sub">On-demand Gemini EN/HE prep</div>
      </div>
      <div class="kpi-card kpi-amber">
        <div class="kpi-label">Active Filtering</div>
        <div class="kpi-value" style="font-size:1.1rem;padding-block-start:4px;">UI Controls</div>
        <div class="kpi-sub">Fresh (&le;3d): {insights.fresh_jobs_count} &middot; Low comp: {insights.low_competition_count}</div>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Ranked Job Opportunities</h2>
          <p class="card-subtitle">Deduplicated {"LinkedIn + Goozali + Company Career Pages" if report.dedup_stats.career_page_count else "LinkedIn + Goozali"} matches. Filter, sort, and generate Gemini EN/HE interview prep on demand.</p>
        </div>
      </div>

      <!-- Interactive Filter & Sort Toolbar (All Preferences Configurable in UI) -->
      <div class="filter-bar" role="region" aria-label="Filter and sort jobs">
        <div class="filter-grid">
          <div class="filter-field">
            <label for="filter-search">Search role, company, location, or skill</label>
            <input id="filter-search" class="input" type="search" placeholder="e.g. Wiz, Python, Kafka, Tel Aviv..." autocomplete="off" />
          </div>
          <div class="filter-field">
            <label for="filter-source">Source</label>
            <select id="filter-source" class="select">
              <option value="all">All Sources</option>
              <option value="both">Both Platforms</option>
              <option value="linkedin">LinkedIn Only</option>
              <option value="goozali">Goozali Only</option>
              <option value="career_page">Career Page Only</option>
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-work-mode">Work Mode</label>
            <select id="filter-work-mode" class="select">
              <option value="all">All Modes</option>
              <option value="Remote">Remote</option>
              <option value="Hybrid">Hybrid</option>
              <option value="On-site">On-site</option>
              <option value="Unknown">Unknown</option>
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-location">Location</label>
            <select id="filter-location" class="select">
              <option value="all">All Locations</option>
              {location_options_html}
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-seniority">Seniority</label>
            <select id="filter-seniority" class="select">
              <option value="all">All Levels</option>
              <option value="intern">Intern</option>
              <option value="junior">Junior</option>
              <option value="mid">Mid</option>
              <option value="senior">Senior</option>
              <option value="staff">Staff</option>
              <option value="lead">Lead</option>
              <option value="principal">Principal</option>
              <option value="manager">Manager</option>
              <option value="director">Director</option>
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-field">Field / Domain</label>
            <select id="filter-field" class="select">
              <option value="all">All Fields</option>
              {field_options_html}
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-max-age">Max Opening Age</label>
            <select id="filter-max-age" class="select">
              <option value="all">Any Age</option>
              <option value="1">&le; 1 day</option>
              <option value="3">&le; 3 days</option>
              <option value="7">&le; 7 days</option>
              <option value="14">&le; 14 days</option>
              <option value="30">&le; 30 days</option>
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-applied">Applied Status</label>
            <select id="filter-applied" class="select">
              <option value="all">All</option>
              <option value="not-applied">Not Applied</option>
              <option value="applied">Applied</option>
            </select>
          </div>
          <div class="filter-field">
            <label for="filter-exclude">Exclude Keywords (comma-separated)</label>
            <input id="filter-exclude" class="input" type="text" placeholder="e.g. sales, php, intern" autocomplete="off" />
          </div>
          <div class="filter-field">
            <label for="filter-min-match">
              <span>Min Match %</span>
              <strong id="filter-min-match-val" class="tabular">0%</strong>
            </label>
            <input id="filter-min-match" class="range-input" type="range" min="0" max="100" step="5" value="0" />
          </div>
        </div>

        <div class="filter-flags-row">
          <label class="check-pill"><input id="filter-ai-only" type="checkbox" /> AI / ML Roles Only</label>
          <label class="check-pill"><input id="filter-managerial-only" type="checkbox" /> Managerial / Lead Only</label>
        </div>

        <div class="filter-footer">
          <div id="visible-count" class="visible-count" aria-live="polite">
            Showing {total_jobs} of {total_jobs} {"job" if total_jobs == 1 else "jobs"}
          </div>
          <div class="filter-footer-controls">
            <label for="sort-select" class="muted" style="font-size:0.82rem;font-weight:600;">Sort by</label>
            <select id="sort-select" class="select" style="width:auto;min-width:190px;">
              <option value="match-desc">Match % (High to Low)</option>
              <option value="match-asc">Match % (Low to High)</option>
              <option value="applicants-asc">Applicants (Fewest First)</option>
              <option value="applicants-desc">Applicants (Most First)</option>
              <option value="age-asc">Opening Age (Newest First)</option>
              <option value="age-desc">Opening Age (Oldest First)</option>
              <option value="company-asc">Company (A &ndash; Z)</option>
              <option value="applied-desc">Applied First</option>
              <option value="applied-asc">Not Applied First</option>
              <option value="rank-asc">Rank (#1 First)</option>
            </select>
            <button id="reset-filters-btn" type="button" class="btn btn-sm">Reset filters</button>
          </div>
        </div>
      </div>

      <div id="prep-status-banner" class="prep-status-banner" role="status" aria-live="polite" hidden></div>

      <div class="table-wrap">
        <table id="jobs-table" class="jobs-table">
          <thead>
            <tr>
              <th aria-sort="none">
                <button type="button" class="sort-btn" data-sort-key="rank" data-default-dir="asc">
                  <span>Rank</span><span class="sort-indicator" aria-hidden="true">&#8597;</span>
                </button>
              </th>
              <th>Job Title &amp; Key Skills</th>
              <th aria-sort="none">
                <button type="button" class="sort-btn" data-sort-key="company" data-default-dir="asc">
                  <span>Company &amp; Mode</span><span class="sort-indicator" aria-hidden="true">&#8597;</span>
                </button>
              </th>
              <th>Source</th>
              <th aria-sort="descending">
                <button type="button" class="sort-btn" data-sort-key="match" data-default-dir="desc" data-active="true">
                  <span>Match %</span><span class="sort-indicator" aria-hidden="true">&#9660;</span>
                </button>
              </th>
              <th aria-sort="none">
                <button type="button" class="sort-btn" data-sort-key="applicants" data-default-dir="asc">
                  <span>Applicants</span><span class="sort-indicator" aria-hidden="true">&#8597;</span>
                </button>
              </th>
              <th aria-sort="none">
                <button type="button" class="sort-btn" data-sort-key="age" data-default-dir="asc">
                  <span>Opening Job Age</span><span class="sort-indicator" aria-hidden="true">&#8597;</span>
                </button>
              </th>
              <th>Interview Prep</th>
              <th aria-sort="none">
                <button type="button" class="sort-btn" data-sort-key="applied" data-default-dir="desc">
                  <span>Applied</span><span class="sort-indicator" aria-hidden="true">&#8597;</span>
                </button>
              </th>
              <th><span class="sr-only">Details</span></th>
            </tr>
          </thead>
          <tbody id="jobs-tbody">
            {rows}
          </tbody>
        </table>
      </div>

      <nav id="pagination-bar" class="pagination-bar" aria-label="Job list pagination">
        <div class="pagination-meta">
          <label for="page-size-select" class="pagination-size-label">Per page</label>
          <select id="page-size-select" class="select pagination-size-select">
            <option value="25" selected>25</option>
            <option value="50">50</option>
            <option value="100">100</option>
            <option value="0">All</option>
          </select>
          <span id="pagination-info" class="pagination-info tabular"></span>
        </div>
        <div id="pagination-controls" class="pagination-controls"></div>
      </nav>
    </section>

    <!-- Market Insights & Resume Advisor Preview -->
    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Market Insights &amp; Resume Advisor Snapshot</h2>
          <p class="card-subtitle">Top recurring skill gaps and highest-leverage resume improvements across your matched market.</p>
        </div>
        <a class="btn btn-primary btn-sm" href="market-insights.html">Open Full Market Insights &rarr;</a>
      </div>
      <div class="preview-grid">
        <div class="preview-box">
          <h3>High-ROI Missing Skills</h3>
          <div class="chip-list">{missing_chips}</div>
        </div>
        <div class="preview-box">
          <h3>Top Resume &amp; Search Proposals</h3>
          <ul class="reasons-list" style="padding-inline-start:16px;">{top_proposals_li}</ul>
        </div>
      </div>
    </section>

    <footer class="site-footer">
      <div>
        <span class="attribution">{_esc(report.attribution)}</span> &middot;
        Cross-platform deduplication active (raw={report.dedup_stats.raw_total}, unique={report.dedup_stats.unique_total}).
      </div>
      <div>Resume: {_esc(report.resume.source_file)} &middot; Generated {_esc(report.generated_at)}</div>
    </footer>
  </main>

  <script src="assets/dashboard.js" defer></script>
</body>
</html>
"""


def _render_distribution_bars(dist: dict[str, int], total: int, limit: int = 8) -> str:
    if not dist:
        return '<p class="muted" style="margin:0;">No distribution data available.</p>'
    denom = max(1, total)
    sorted_items = sorted(dist.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    rows: list[str] = []
    for label, count in sorted_items:
        pct = round((count / denom) * 100, 1)
        rows.append(
            '<div class="hbar-row">'
            f'<div class="hbar-label"><span class="hbar-label-text" title="{_esc(label)}">{_esc(label)}</span></div>'
            f'<div class="hbar-track"><div class="hbar-fill" style="width:{min(100.0, pct):.1f}%"></div></div>'
            f'<div class="hbar-meta">{count} ({pct:.0f}%)</div>'
            "</div>"
        )
    return f'<div class="hbar-list">{"".join(rows)}</div>'


def render_market_insights_html(report: PipelineReport) -> str:
    insights = report.market_insights
    total = insights.total_jobs_analyzed

    # Candidate skill coverage across top market skills
    top_skills = insights.top_skills[:14]
    matched_top_count = sum(1 for s in top_skills if s.matched_by_candidate)
    skill_coverage_pct = round((matched_top_count / len(top_skills)) * 100) if top_skills else 0

    skill_bars: list[str] = []
    for stat in top_skills:
        fill_cls = "hbar-fill-matched" if stat.matched_by_candidate else "hbar-fill-missing"
        chip_cls = "chip-matched" if stat.matched_by_candidate else "chip-missing"
        status_label = "Matched" if stat.matched_by_candidate else "Missing"
        width_pct = max(2.0, min(100.0, float(stat.pct_of_jobs)))
        skill_bars.append(
            '<div class="hbar-row">'
            f'<div class="hbar-label">'
            f'<span class="hbar-label-text" title="{_esc(stat.skill)}">{_esc(stat.skill)}</span>'
            f'<span class="chip {chip_cls}">{status_label}</span>'
            "</div>"
            f'<div class="hbar-track"><div class="hbar-fill {fill_cls}" style="width:{width_pct:.1f}%"></div></div>'
            f'<div class="hbar-meta">{stat.count} ({stat.pct_of_jobs:.0f}%) &middot; {stat.avg_score_with_skill:.0f}% avg</div>'
            "</div>"
        )

    high_roi_bars: list[str] = []
    for stat in insights.high_roi_missing_skills[:8]:
        width_pct = max(4.0, min(100.0, float(stat.pct_of_jobs)))
        role_word = "role" if stat.count == 1 else "roles"
        high_roi_bars.append(
            '<div class="hbar-row">'
            f'<div class="hbar-label"><span class="hbar-label-text">{_esc(stat.skill)}</span></div>'
            f'<div class="hbar-track"><div class="hbar-fill hbar-fill-missing" style="width:{width_pct:.1f}%"></div></div>'
            f'<div class="hbar-meta">{stat.count} {role_word} ({stat.pct_of_jobs:.0f}%) &middot; {stat.avg_score_with_skill:.0f}% avg</div>'
            "</div>"
        )

    companies_dist = {
        str(item.get("company", "")): int(item.get("openings", 0))
        for item in insights.top_hiring_companies
        if item.get("company")
    }

    proposals_html: list[str] = []
    for prop in insights.resume_improvements:
        prio_key = _safe_priority_key(prop.priority)
        actions = "".join(f"<li>{_esc(a)}</li>" for a in prop.action_items)
        proposals_html.append(
            f'<article class="proposal-card proposal-{prio_key}">'
            '<div class="proposal-badges">'
            f'<span class="badge badge-prio-{prio_key}">{_esc(prop.priority)} Priority</span>'
            f'<span class="badge badge-mode-resume">{_esc(prop.category)}</span>'
            "</div>"
            f'<h3 class="proposal-title">{_esc(prop.title)}</h3>'
            f'<p class="proposal-desc">{_esc(prop.description)}</p>'
            f'<ul class="proposal-actions">{actions}</ul>'
            "</article>"
        )

    avg_app = f"{insights.avg_applicants:.1f}" if insights.avg_applicants is not None else "N/A"
    med_app = f"{insights.median_applicants:.0f}" if insights.median_applicants is not None else "N/A"

    return f"""<!DOCTYPE html>
<html lang="en" dir="ltr">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Market Insights &amp; Resume Advisor &mdash; {_esc(report.resume.candidate_name)}</title>
  <link rel="icon" type="image/svg+xml" href="assets/logo.svg" />
  <link rel="stylesheet" href="assets/styles.css" />
</head>
<body data-generated-at="{_esc(report.generated_at)}">
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <div class="brand-row">
          <img class="brand-logo" src="assets/logo.svg" alt="RolePulse logo" width="34" height="34" />
          <h1 class="brand-title">Market Insights &amp; Resume Advisor</h1>
        </div>
        <p class="brand-meta">
          Cross-platform demand analysis for {_esc(report.resume.candidate_name)} ({total} deduplicated roles) &middot; Generated {_esc(report.generated_at)}
        </p>
      </div>
      <nav class="nav-actions" aria-label="Primary navigation">
        <a class="btn" href="index.html">&larr; Back to Matches</a>
        <a class="btn btn-primary" href="market-insights.html">Market Insights</a>
        <a class="btn" href="/preferences" data-preferences-link>Preferences</a>
        {_render_user_account_controls()}
        <button type="button" class="btn theme-toggle" data-theme-toggle data-label-dark="Dark" data-label-light="Light" aria-pressed="false">Dark</button>
      </nav>
    </div>
  </header>

  <main class="container">
    <section class="kpi-grid" aria-label="Market summary metrics">
      <div class="kpi-card">
        <div class="kpi-label">Jobs Analyzed</div>
        <div class="kpi-value">{total}</div>
        <div class="kpi-sub">Deduplicated unique roles</div>
      </div>
      <div class="kpi-card kpi-blue">
        <div class="kpi-label">Avg Applicants</div>
        <div class="kpi-value">{_esc(avg_app)}</div>
        <div class="kpi-sub">Median: {_esc(med_app)}</div>
      </div>
      <div class="kpi-card kpi-emerald">
        <div class="kpi-label">Low-Comp / Fresh Roles</div>
        <div class="kpi-value">{insights.low_competition_count} / {insights.fresh_jobs_count}</div>
        <div class="kpi-sub">&le;25 applicants / &le;3 days old</div>
      </div>
      <div class="kpi-card kpi-emerald">
        <div class="kpi-label">Candidate Skill Coverage</div>
        <div class="kpi-value">{skill_coverage_pct}%</div>
        <div class="kpi-sub">{matched_top_count} of {len(top_skills)} top demanded skills</div>
      </div>
      <div class="kpi-card kpi-amber">
        <div class="kpi-label">High-ROI Missing Skills</div>
        <div class="kpi-value">{len(insights.high_roi_missing_skills)}</div>
        <div class="kpi-sub">Recurring gaps in top matches</div>
      </div>
    </section>

    <section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">Top Skills in Market Demand</h2>
          <p class="card-subtitle">Share of analyzed postings requesting each skill alongside average match score.</p>
        </div>
        <div class="legend-row">
          <span class="legend-item"><span class="legend-dot legend-dot-matched"></span>Matched on Resume</span>
          <span class="legend-item"><span class="legend-dot legend-dot-missing"></span>Missing / Gap Skill</span>
        </div>
      </div>
      <div class="hbar-list">
        {"".join(skill_bars) or '<p class="muted">No skill statistics available.</p>'}
      </div>
    </section>

    {f'''<section class="card">
      <div class="card-header">
        <div>
          <h2 class="card-title">High-ROI Missing Skills to Highlight or Upskill</h2>
          <p class="card-subtitle">Skills frequently requested in roles where you otherwise score strongly.</p>
        </div>
      </div>
      <div class="hbar-list">{"".join(high_roi_bars)}</div>
    </section>''' if high_roi_bars else ""}

    <section class="insights-grid" aria-label="Market distributions">
      <div class="card" style="margin-block-end:0;">
        <div class="card-header"><h2 class="card-title">Work Mode Distribution</h2></div>
        {_render_distribution_bars(insights.work_mode_distribution, total)}
      </div>
      <div class="card" style="margin-block-end:0;">
        <div class="card-header"><h2 class="card-title">Seniority Distribution</h2></div>
        {_render_distribution_bars(insights.seniority_distribution, total)}
      </div>
      <div class="card" style="margin-block-end:0;">
        <div class="card-header"><h2 class="card-title">Top Locations</h2></div>
        {_render_distribution_bars(insights.location_distribution, total)}
      </div>
      <div class="card" style="margin-block-end:0;">
        <div class="card-header"><h2 class="card-title">Top Hiring Companies</h2></div>
        {_render_distribution_bars(companies_dist, total)}
      </div>
    </section>

    <section style="margin-block-start:24px;">
      <div class="card-header">
        <div>
          <h2 class="card-title" style="font-size:1.25rem;">Prioritized Resume Improvement &amp; Search Strategy Proposals</h2>
          <p class="card-subtitle">Concrete edits and application tactics grounded in your current market snapshot.</p>
        </div>
      </div>
      <div class="proposal-grid">
        {"".join(proposals_html) or '<div class="card"><p class="muted">No improvement proposals generated.</p></div>'}
      </div>
    </section>

    <footer class="site-footer">
      <div><span class="attribution">{_esc(report.attribution)}</span></div>
      <div><a href="index.html">&larr; Return to Ranked Job Matches</a> &middot; Generated {_esc(report.generated_at)}</div>
    </footer>
  </main>

  <script src="assets/dashboard.js" defer></script>
</body>
</html>
"""


def render_prep_html(
    plan: InterviewPrepPlan,
    content: PrepSectionContent,
    attribution: str,
    matched_job: MatchedJob | None = None,
) -> str:
    is_he = content.language == "he"
    fmt = _esc_he_bidi if is_he else _esc

    other_file = Path(plan.en_filename if is_he else plan.he_filename).name
    other_label = "English (LTR)" if is_he else "עברית (RTL)"
    back_label = "חזרה לדוח המשרות" if is_he else "Back to Report"

    labels = (
        {
            "rank_tag": f"התאמה #{plan.rank} מתוך Top 5",
            "match_label": f"{plan.match_score}% התאמה",
            "summary": "תקציר התאמה ואסטרטגיית ראיון",
            "pitch": "פיץ' היכרות ממוקד (60 שניות)",
            "strengths": "חוזקות מרכזיות ונקודות לשיחה",
            "gaps": "תוכנית סגירת פערים ומסגור כנה",
            "tech": "שאלות טכניות ו-System Design מותאמות למשרה",
            "behavioral": "שאלות התנהגותיות (שיטת STAR)",
            "ask": "שאלות חכמות לשאול את המראיין",
            "checklist": "צ'קליסט מוכנות אינטראקטיבי לראיון",
            "hint_toggle": "הצג כיוון תשובה ודגשים",
            "star_toggle": "הצג טיפ למבנה STAR",
            "action": "פעולת הכנה",
            "framing": "איך להציג בראיון",
            "print": "הדפס תוכנית",
            "reset": "איפוס צ'קליסט",
            "expand_hints": "פתח את כל הטיפים",
            "collapse_hints": "סגור את כל הטיפים",
            "apply": "הגש מועמדות",
            "theme_dark": "כהה",
            "theme_light": "בהיר",
            "progress_tpl": "{done} מתוך {total} משימות הושלמו ({pct}%)",
            "progress_done": "מוכן/ה לראיון!",
            "applicants_prefix": "מועמדים",
            "age_prefix": "גיל משרה",
            "nav_aria": "בקרי עמוד הכנה לראיון",
        }
        if is_he
        else {
            "rank_tag": f"Top 5 Match #{plan.rank}",
            "match_label": f"{plan.match_score}% Match",
            "summary": "Executive Fit Summary & Strategy",
            "pitch": "60-Second Tailored Match Pitch",
            "strengths": "Matched Strengths & Talking Points",
            "gaps": "Gap-Bridging Study Plan",
            "tech": "Technical & Domain Interview Questions",
            "behavioral": "Behavioral & Leadership Prompts (STAR)",
            "ask": "Smart Questions to Ask the Interviewer",
            "checklist": "Interactive Interview Readiness Checklist",
            "hint_toggle": "Show preparation hint",
            "star_toggle": "Show STAR coaching tip",
            "action": "Study Action",
            "framing": "Interview Framing",
            "print": "Print Plan",
            "reset": "Reset Checklist",
            "expand_hints": "Expand all hints",
            "collapse_hints": "Collapse all hints",
            "apply": "Apply / View Role",
            "theme_dark": "Dark",
            "theme_light": "Light",
            "progress_tpl": "{done} of {total} tasks completed ({pct}%)",
            "progress_done": "Interview Ready!",
            "applicants_prefix": "Applicants",
            "age_prefix": "Opened",
            "nav_aria": "Prep page controls",
        }
    )

    score_cls = _score_tier_class(plan.match_score)

    # Rich job metadata pills for hero header when MatchedJob is available
    meta_badges: list[str] = [
        f'<span class="badge score-pill {score_cls}">{_esc(labels["match_label"])}</span>',
        _source_badge(plan.source),
    ]
    apply_btn_html = ""

    if matched_job is not None:
        job = matched_job.job
        if job.location:
            loc_html = f'<span class="ltr-term">{_esc(job.location)}</span>' if is_he else _esc(job.location)
            meta_badges.append(f'<span class="badge chip-neutral">{loc_html}</span>')
        meta_badges.append(_work_mode_badge(job.work_mode, is_he=is_he))
        if job.applicants_text:
            app_val = f'<span class="ltr-term">{_esc(job.applicants_text)}</span>' if is_he else _esc(job.applicants_text)
            meta_badges.append(
                f'<span class="badge chip-neutral">{_esc(labels["applicants_prefix"])}: {app_val}</span>'
            )
        if job.job_age_label:
            age_val = f'<span class="ltr-term">{_esc(job.job_age_label)}</span>' if is_he else _esc(job.job_age_label)
            meta_badges.append(
                f'<span class="badge chip-neutral">{_esc(labels["age_prefix"])}: {age_val}</span>'
            )
        apply_href = safe_external_url(job.apply_url) or safe_external_url(job.job_url)
        if apply_href:
            apply_btn_html = (
                f'<a class="btn btn-primary btn-sm no-print" href="{_esc(apply_href)}" '
                f'target="_blank" rel="noopener noreferrer">{_esc(labels["apply"])} &#8599;</a>'
            )

    strengths_li = "".join(f"<li>{fmt(s)}</li>" for s in content.strengths)

    gaps_html = "".join(
        '<article class="gap-card">'
        '<div class="gap-card-head">'
        f'<span class="chip chip-missing">{fmt(g.get("skill", ""))}</span>'
        f'<span class="muted" style="font-size:0.84rem;font-weight:600;">{fmt(g.get("topic", ""))}</span>'
        "</div>"
        f'<p><strong>{_esc(labels["action"])}:</strong> {fmt(g.get("study_action", ""))}</p>'
        f'<p><strong>{_esc(labels["framing"])}:</strong> {fmt(g.get("talking_point", ""))}</p>'
        "</article>"
        for g in content.gap_plan
    )

    tech_html = "".join(
        '<article class="qa-card">'
        f'<div><span class="badge badge-mode-resume">{fmt(q.get("topic", ""))}</span></div>'
        f'<p class="qa-question">{fmt(q.get("question", ""))}</p>'
        '<details class="qa-details">'
        f'<summary>{_esc(labels["hint_toggle"])}</summary>'
        f'<p class="qa-hint-body">{fmt(q.get("hint", ""))}</p>'
        "</details>"
        "</article>"
        for q in content.technical_questions
    )

    behav_html = "".join(
        '<article class="qa-card">'
        f'<div><span class="badge badge-source-linkedin">{fmt(q.get("competency", ""))}</span></div>'
        f'<p class="qa-question">{fmt(q.get("question", ""))}</p>'
        '<details class="qa-details">'
        f'<summary>{fmt(labels["star_toggle"])}</summary>'
        f'<p class="qa-hint-body">{fmt(q.get("star_tip", ""))}</p>'
        "</details>"
        "</article>"
        for q in content.behavioral_questions
    )

    ask_li = "".join(f"<li>{fmt(q)}</li>" for q in content.questions_for_interviewer)

    # Use shared step keys (step-1..step-N) under data-job-id so checklist stays synced across EN & HE views
    checklist_items = "".join(
        '<label class="checklist-item">'
        f'<input type="checkbox" data-check-key="step-{idx}" data-check-id="{_esc(c.get("id", f"step-{idx}"))}" />'
        '<span class="checklist-task">'
        f'<span class="checklist-day">{fmt(c.get("day", ""))}</span> &middot; '
        f'<strong>{fmt(c.get("category", ""))}:</strong> {fmt(c.get("task", ""))}'
        "</span>"
        "</label>"
        for idx, c in enumerate(content.readiness_checklist, start=1)
    )

    hero_title_html = f'<span class="ltr-term">{_esc(plan.job_title)}</span>' if is_he else _esc(plan.job_title)
    hero_company_html = f'<span class="ltr-term">{_esc(plan.company)}</span>' if is_he else _esc(plan.company)

    total_tasks = len(content.readiness_checklist)
    initial_progress = labels["progress_tpl"].format(done=0, total=total_tasks, pct=0)

    return f"""<!DOCTYPE html>
<html lang="{_esc(content.language)}" dir="{_esc(content.direction)}">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>#{plan.rank} {_esc(plan.company)} &mdash; {_esc(plan.job_title)} ({_esc(content.language.upper())})</title>
  <link rel="icon" type="image/svg+xml" href="../assets/logo.svg" />
  <link rel="stylesheet" href="../assets/styles.css" />
</head>
<body data-job-id="{_esc(plan.job_id)}" data-lang="{_esc(content.language)}">
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <div class="brand-row">
          <a class="btn btn-sm" href="../index.html">{_esc(back_label)}</a>
          <span class="badge score-pill {score_cls}">{_esc(labels["match_label"])}</span>
        </div>
      </div>
      <nav class="nav-actions" aria-label="{_esc(labels["nav_aria"])}">
        <a class="btn btn-primary btn-sm" href="{_esc(other_file)}" lang="{"en" if is_he else "he"}">{_esc(other_label)}</a>
        <button id="print-plan-btn" type="button" class="btn btn-sm">{_esc(labels["print"])}</button>
        <button type="button" class="btn btn-sm theme-toggle" data-theme-toggle data-label-dark="{_esc(labels["theme_dark"])}" data-label-light="{_esc(labels["theme_light"])}" aria-pressed="false">{_esc(labels["theme_dark"])}</button>
      </nav>
    </div>
  </header>

  <main class="container container-narrow">
    <!-- Hero Header -->
    <section class="prep-hero">
      <div class="prep-hero-top">
        <div>
          <div class="prep-rank-tag">{fmt(labels["rank_tag"])}</div>
          <h1>{hero_title_html}</h1>
          <div class="prep-hero-company">{hero_company_html}</div>
        </div>
        <div>{apply_btn_html}</div>
      </div>
      <div class="prep-meta-row">
        {"".join(meta_badges)}
      </div>
    </section>

    <!-- Executive Summary & Pitch -->
    <section class="card">
      <div class="card-header"><h2 class="card-title">{_esc(labels["summary"])}</h2></div>
      <p>{fmt(content.executive_summary)}</p>
      <h3 style="font-size:0.98rem;margin-block:14px 6px;">{_esc(labels["pitch"])}</h3>
      <blockquote class="pitch-box">{fmt(content.match_pitch)}</blockquote>
    </section>

    <!-- Matched Strengths -->
    <section class="card">
      <div class="card-header"><h2 class="card-title">{_esc(labels["strengths"])}</h2></div>
      <ul class="bullet-list">{strengths_li}</ul>
    </section>

    <!-- Gap-Bridging Study Plan -->
    <section class="card">
      <div class="card-header"><h2 class="card-title">{_esc(labels["gaps"])}</h2></div>
      <div class="gap-grid">{gaps_html}</div>
    </section>

    <!-- Technical Questions -->
    <section class="card">
      <div class="card-header">
        <h2 class="card-title">{fmt(labels["tech"])}</h2>
        <button id="toggle-all-hints-btn"
                type="button"
                class="btn btn-xs no-print"
                data-label-expand="{_esc(labels["expand_hints"])}"
                data-label-collapse="{_esc(labels["collapse_hints"])}">{_esc(labels["expand_hints"])}</button>
      </div>
      <div class="qa-list">{tech_html}</div>
    </section>

    <!-- Behavioral Questions -->
    <section class="card">
      <div class="card-header"><h2 class="card-title">{fmt(labels["behavioral"])}</h2></div>
      <div class="qa-list">{behav_html}</div>
    </section>

    <!-- Questions for the Interviewer -->
    <section class="card">
      <div class="card-header"><h2 class="card-title">{_esc(labels["ask"])}</h2></div>
      <ul class="bullet-list">{ask_li}</ul>
    </section>

    <!-- Interactive Readiness Checklist -->
    <section id="checklist-section" class="card" data-job-id="{_esc(plan.job_id)}">
      <div class="card-header">
        <h2 class="card-title">{_esc(labels["checklist"])}</h2>
        <button id="reset-checklist-btn" type="button" class="btn btn-xs btn-danger-ghost no-print">{_esc(labels["reset"])}</button>
      </div>
      <div class="progress-wrap">
        <div class="progress-header">
          <span id="checklist-progress-label"
                class="progress-label"
                data-label-complete="{_esc(labels["progress_tpl"])}"
                data-label-all-done="{_esc(labels["progress_done"])}"
                aria-live="polite">{_esc(initial_progress)}</span>
        </div>
        <div id="checklist-progress-track" class="progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0">
          <div id="checklist-progress-fill" class="progress-fill"></div>
        </div>
      </div>
      <div class="checklist-items">
        {checklist_items}
      </div>
    </section>

    <footer class="site-footer">
      <div><span class="attribution ltr-term">{_esc(attribution)}</span></div>
      <div>
        <a href="../index.html">{_esc(back_label)}</a> &middot;
        <a href="{_esc(other_file)}" lang="{"en" if is_he else "he"}">{_esc(other_label)}</a>
      </div>
    </footer>
  </main>

  <script src="../assets/prep.js" defer></script>
</body>
</html>
"""


def render_market_insights_markdown(report: PipelineReport) -> str:
    insights = report.market_insights
    lines = [
        f"# Market Intelligence & Resume Advisor — {report.resume.candidate_name}",
        "",
        f"- **Generated:** {report.generated_at}",
        f"- **Mode:** {report.mode}",
        f"- **Deduplicated Jobs Analyzed:** {insights.total_jobs_analyzed} (Removed {report.dedup_stats.duplicates_removed} duplicates)",
        f"- **Fresh Openings (<= 3 days):** {insights.fresh_jobs_count}",
        f"- **Low Competition (<= 25 applicants):** {insights.low_competition_count}",
        f"- **Attribution:** {report.attribution}",
        "",
        "## High-ROI Missing Skills",
        "",
    ]
    if insights.high_roi_missing_skills:
        for stat in insights.high_roi_missing_skills[:8]:
            lines.append(
                f"- **{stat.skill}**: requested in {stat.count} top roles ({stat.pct_of_jobs}%), avg match {stat.avg_score_with_skill}%"
            )
    else:
        lines.append("- No major missing skills detected across top matches.")

    lines.extend(["", "## Prioritized Resume Improvement Proposals", ""])
    for prop in insights.resume_improvements:
        lines.append(f"### [{prop.priority}] {prop.category}: {prop.title}")
        lines.append(prop.description)
        for act in prop.action_items:
            lines.append(f"- {act}")
        lines.append("")

    return "\n".join(lines) + "\n"


def _copy_report_assets(assets_dir: Path) -> dict[str, str]:
    """Copy static CSS/JS assets into <output_dir>/assets/ using UTF-8 so reports work offline & over HTTP."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    copied: dict[str, str] = {}
    for filename in REPORT_ASSET_FILES:
        src = WEB_ASSETS_DIR / filename
        dst = assets_dir / filename
        if src.exists():
            dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
            copied[filename] = str(dst)
    return copied


def generate_reports(
    report: PipelineReport,
    output_dir: str | Path = "reports",
) -> dict[str, str]:
    """Write index.html, market-insights.html, bilingual prep pages, static assets, report_data.json, and market_insights.md."""
    out = Path(output_dir)
    prep_dir = out / "prep"
    assets_dir = out / "assets"
    out.mkdir(parents=True, exist_ok=True)
    prep_dir.mkdir(parents=True, exist_ok=True)

    # Remove stale Top-5 prep pages from previous runs so old ranks/slugs do not linger
    for stale_prep in prep_dir.glob("job-*.html"):
        if stale_prep.is_file():
            stale_prep.unlink()

    _copy_report_assets(assets_dir)

    index_path = out / "index.html"
    insights_html_path = out / "market-insights.html"
    insights_md_path = out / "market_insights.md"
    data_json_path = out / "report_data.json"

    paths: dict[str, str] = {
        "index_html": str(index_path),
        "market_insights_html": str(insights_html_path),
        "market_insights_md": str(insights_md_path),
        "report_data_json": str(data_json_path),
    }

    matched_by_id = {m.job.id: m for m in report.matched_jobs}
    matched_by_rank = {m.rank: m for m in report.matched_jobs}

    for plan in report.prep_plans:
        matched_job = matched_by_id.get(plan.job_id) or matched_by_rank.get(plan.rank)
        en_file = out / plan.en_filename
        he_file = out / plan.he_filename
        en_file.parent.mkdir(parents=True, exist_ok=True)
        en_file.write_text(
            render_prep_html(plan, plan.en, report.attribution, matched_job=matched_job),
            encoding="utf-8",
        )
        he_file.write_text(
            render_prep_html(plan, plan.he, report.attribution, matched_job=matched_job),
            encoding="utf-8",
        )
        paths[f"prep_{plan.rank}_en"] = str(en_file)
        paths[f"prep_{plan.rank}_he"] = str(he_file)

    report.report_paths = dict(paths)

    index_path.write_text(render_index_html(report), encoding="utf-8")
    insights_html_path.write_text(render_market_insights_html(report), encoding="utf-8")
    insights_md_path.write_text(render_market_insights_markdown(report), encoding="utf-8")
    data_json_path.write_text(
        json.dumps(report.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    return paths


def _write_text_atomic(path: Path, content: str) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding="utf-8")
    os.replace(tmp_path, path)


def _job_posting_from_dict(data: dict[str, Any]) -> JobPosting:
    return JobPosting(
        id=str(data.get("id") or ""),
        title=str(data.get("title") or ""),
        company=str(data.get("company") or ""),
        company_url=str(data.get("company_url") or ""),
        location=str(data.get("location") or ""),
        work_mode=str(data.get("work_mode") or "Unknown"),
        seniority=str(data.get("seniority") or ""),
        experience_min=data.get("experience_min"),
        experience_max=data.get("experience_max"),
        field=str(data.get("field") or ""),
        secondary_fields=list(data.get("secondary_fields") or []),
        role=str(data.get("role") or ""),
        role_slug=str(data.get("role_slug") or ""),
        tech_stack=list(data.get("tech_stack") or []),
        description=str(data.get("description") or ""),
        snippet=str(data.get("snippet") or ""),
        apply_url=str(data.get("apply_url") or ""),
        job_url=str(data.get("job_url") or ""),
        posted_at=data.get("posted_at"),
        first_seen_at=data.get("first_seen_at"),
        job_age_days=data.get("job_age_days"),
        job_age_label=str(data.get("job_age_label") or "Unknown"),
        applicants_count=data.get("applicants_count"),
        applicants_text=data.get("applicants_text"),
        source=str(data.get("source") or "goozali"),
        sources=list(data.get("sources") or []),
        source_ids=dict(data.get("source_ids") or {}),
        is_ai=bool(data.get("is_ai", False)),
        is_managerial=bool(data.get("is_managerial", False)),
        is_startup=bool(data.get("is_startup", False)),
        funding_stage=data.get("funding_stage"),
        company_size=data.get("company_size"),
    )


def _resume_from_dict(data: dict[str, Any]) -> ResumeProfile:
    return ResumeProfile(
        source_file=str(data.get("source_file") or ""),
        candidate_name=str(data.get("candidate_name") or "Candidate"),
        raw_text=str(data.get("raw_text") or ""),
        skills=list(data.get("skills") or []),
        titles=list(data.get("titles") or []),
        seniority=str(data.get("seniority") or "Mid"),
        years_experience=data.get("years_experience"),
        domains=list(data.get("domains") or []),
        locations=list(data.get("locations") or []),
        work_modes=list(data.get("work_modes") or []),
        has_metrics=bool(data.get("has_metrics", False)),
        has_summary=bool(data.get("has_summary", False)),
        has_links=bool(data.get("has_links", False)),
        word_count=int(data.get("word_count") or 0),
        linkedin_headline=str(data.get("linkedin_headline") or ""),
    )


def _patch_index_html_prep_slots(
    index_path: Path,
    matched_job: MatchedJob,
    en_rel: str,
    he_rel: str,
) -> bool:
    if not index_path.exists():
        return False
    text = index_path.read_text(encoding="utf-8")
    esc_id = re.escape(_esc(matched_job.job.id))

    cell_inner = _render_prep_cell_inner(matched_job, en_rel, he_rel)
    cell_pat = re.compile(
        rf'(<div class="prep-cell-inner" data-prep-cell="{esc_id}">)(.*?)(</div>(?=\s*</td>))',
        re.DOTALL,
    )
    text, n_cell = cell_pat.subn(lambda m: f"{m.group(1)}{cell_inner}{m.group(3)}", text, count=1)

    detail_inner = _render_detail_prep_inner(matched_job, en_rel, he_rel)
    detail_pat = re.compile(
        rf'(<span class="detail-prep-slot" data-detail-prep="{esc_id}">)(.*?)(</span>)',
        re.DOTALL,
    )
    text, n_detail = detail_pat.subn(lambda m: f"{m.group(1)}{detail_inner}{m.group(3)}", text, count=1)

    if n_cell or n_detail:
        _write_text_atomic(index_path, text)
        return True
    return False


def generate_prep_for_job(
    reports_dir: str | Path = "reports",
    *,
    job_id: str | None = None,
    rank: int | None = None,
    use_gemini: bool = True,
    settings_path: Path | None = None,
) -> dict[str, Any]:
    """Generate EN + HE interview prep plans on demand for one job from `report_data.json`."""
    clean_id = (job_id or "").strip() or None
    parsed_rank: int | None = None
    if rank is not None and str(rank).strip() != "":
        parsed_rank = int(rank)
    if clean_id is None and parsed_rank is None:
        raise ValueError("Provide either job_id or rank to generate interview prep.")

    out = Path(reports_dir)
    data_path = out / "report_data.json"
    cfg_path = settings_path if settings_path is not None else DEFAULT_SETTINGS_PATH

    with _PREP_GEN_LOCK:
        if not data_path.exists():
            raise FileNotFoundError(
                f"Report data not found: {data_path}. Upload a resume or run `python -m job_finder demo` first."
            )
        report_data = json.loads(data_path.read_text(encoding="utf-8"))
        matched_list = report_data.get("matched_jobs") or []
        target_dict: dict[str, Any] | None = None
        for entry in matched_list:
            if not isinstance(entry, dict):
                continue
            entry_job = entry.get("job") or {}
            if clean_id is not None and str(entry_job.get("id") or "") == clean_id:
                target_dict = entry
                break
            if clean_id is None and parsed_rank is not None and int(entry.get("rank") or -1) == parsed_rank:
                target_dict = entry
                break
        if target_dict is None:
            ident = f"job_id={clean_id}" if clean_id else f"rank={parsed_rank}"
            raise KeyError(f"Job not found in report_data.json ({ident}).")

        job_obj = _job_posting_from_dict(target_dict.get("job") or {})
        matched_job = MatchedJob(
            rank=int(target_dict.get("rank") or 0),
            job=job_obj,
            match_score=int(target_dict.get("match_score") or 0),
            score_breakdown=dict(target_dict.get("score_breakdown") or {}),
            matched_skills=list(target_dict.get("matched_skills") or []),
            missing_skills=list(target_dict.get("missing_skills") or []),
            match_reasons=list(target_dict.get("match_reasons") or []),
            prep_en_path=str(target_dict.get("prep_en_path") or ""),
            prep_he_path=str(target_dict.get("prep_he_path") or ""),
        )
        resume = _resume_from_dict(report_data.get("resume") or {})
        attribution = str(report_data.get("attribution") or "Jobs data: Goozali")

        if use_gemini:
            active_provider = resolve_active_provider(cfg_path)
            if active_provider == "gemini":
                plan = generate_interview_prep_with_gemini(matched_job, resume, settings_path=cfg_path)
            else:
                plan = generate_interview_prep_with_llm(
                    matched_job,
                    resume,
                    provider=active_provider,
                    settings_path=cfg_path,
                )
            generator_used = active_provider
        else:
            plan = generate_single_prep_plan(matched_job, resume)
            generator_used = "template"

        _copy_report_assets(out / "assets")
        en_file = out / plan.en_filename
        he_file = out / plan.he_filename
        en_file.parent.mkdir(parents=True, exist_ok=True)
        _write_text_atomic(en_file, render_prep_html(plan, plan.en, attribution, matched_job=matched_job))
        _write_text_atomic(he_file, render_prep_html(plan, plan.he, attribution, matched_job=matched_job))

        # Persist back into report_data.json
        target_dict["prep_en_path"] = plan.en_filename
        target_dict["prep_he_path"] = plan.he_filename

        prep_plans = [
            p for p in (report_data.get("prep_plans") or [])
            if isinstance(p, dict) and str(p.get("job_id") or "") != plan.job_id
        ]
        prep_plans.append(plan.to_dict())
        prep_plans.sort(key=lambda p: int(p.get("rank") or 9999))
        report_data["prep_plans"] = prep_plans

        report_paths = dict(report_data.get("report_paths") or {})
        report_paths[f"prep_{plan.rank}_en"] = str(en_file)
        report_paths[f"prep_{plan.rank}_he"] = str(he_file)
        report_data["report_paths"] = report_paths

        _write_text_atomic(data_path, json.dumps(report_data, indent=2, ensure_ascii=False) + "\n")
        _patch_index_html_prep_slots(out / "index.html", matched_job, plan.en_filename, plan.he_filename)

        return {
            "status": "ok",
            "generator": generator_used,
            "job_id": plan.job_id,
            "rank": plan.rank,
            "company": plan.company,
            "job_title": plan.job_title,
            "prep_en_path": plan.en_filename,
            "prep_he_path": plan.he_filename,
            "en_file": str(en_file),
            "he_file": str(he_file),
            "attribution": attribution,
        }


def generate_awaiting_upload_dashboard(output_dir: str | Path = "reports") -> dict[str, str]:
    """Render clean manual-upload dashboard without reading resumes/ or preferences.json."""
    from job_finder.career_scraper import DEFAULT_CAREER_JOBS_PATH, load_career_page_jobs_file
    from job_finder.deduplicator import deduplicate_jobs
    from job_finder.goozali_client import load_goozali_jobs_file
    from job_finder.linkedin_client import DEFAULT_LINKEDIN_JOBS_PATH, load_linkedin_jobs_file

    ref_now = datetime.now(timezone.utc)
    raw_jobs: list[JobPosting] = []
    gz_path = Path("data") / "goozali_jobs.json"
    if gz_path.exists():
        raw_jobs.extend(load_goozali_jobs_file(gz_path, now=ref_now))
    if DEFAULT_LINKEDIN_JOBS_PATH.exists():
        raw_jobs.extend(load_linkedin_jobs_file(DEFAULT_LINKEDIN_JOBS_PATH, now=ref_now))
    if DEFAULT_CAREER_JOBS_PATH.exists():
        raw_jobs.extend(load_career_page_jobs_file(DEFAULT_CAREER_JOBS_PATH, now=ref_now))

    _unique, stats = deduplicate_jobs(raw_jobs) if raw_jobs else ([], DedupStats())
    resume = ResumeProfile(source_file="<awaiting-upload>", candidate_name="Awaiting Resume Upload")
    prefs = SearchPreferences()
    insights = analyze_market([], resume, prefs)

    report = PipelineReport(
        generated_at=ref_now.strftime("%Y-%m-%d %H:%M UTC"),
        mode="resume_only",
        is_demo=False,
        resume=resume,
        preferences=prefs,
        dedup_stats=stats,
        matched_jobs=[],
        filtered_out_count=0,
        market_insights=insights,
        prep_plans=[],
        attribution="Jobs data: Goozali",
        warnings=[],
    )
    return generate_reports(report, output_dir=output_dir)
