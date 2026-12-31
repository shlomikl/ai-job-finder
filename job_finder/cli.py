"""Command-line interface for AI Job Finder (`python -m job_finder ...`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from job_finder.career_finder import (
    DEFAULT_CAREERS_CACHE_PATH,
    DEFAULT_CAREERS_SUMMARY_PATH,
    DEFAULT_ICA_CSV_PATH,
    enrich_ica_careers,
    print_careers_summary,
)
from job_finder.career_scraper import (
    DEFAULT_CAREER_JOBS_PATH,
    DEFAULT_CAREER_JOBS_SUMMARY_PATH,
    print_career_jobs_summary,
    scrape_all_career_pages,
)
from job_finder.companies_registrar import (
    DEFAULT_FULL_CSV_PATH,
    DEFAULT_HIGHTECH_CSV_PATH,
    DEFAULT_SUMMARY_JSON_PATH,
    download_companies_csv,
    filter_hightech_companies,
    print_summary as print_companies_summary,
)
from job_finder.international_companies import (
    DEFAULT_INTL_CSV_PATH,
    DEFAULT_INTL_SUMMARY_PATH,
    DEFAULT_ISRAEL_CSV_PATH,
    build_international_hightech_dataset,
    print_international_summary,
)
from job_finder.auth import AuthError, AuthStore, detect_pg_driver
from job_finder.config import load_app_config, load_dotenv
from job_finder.gemini_client import (
    GeminiAPIError,
    get_gemini_status,
    logout_gemini_browser_oauth,
    start_gemini_browser_login,
)
from job_finder.llm_client import (
    SUPPORTED_PROVIDERS,
    get_llm_status,
    save_llm_settings,
)
from job_finder.scheduler import refresh_all_sources
from job_finder.goozali_client import (
    GoozaliAPIError,
    GoozaliClient,
    resolve_goozali_api_key,
    save_goozali_settings,
)
from job_finder.linkedin_client import (
    build_linkedin_search_urls,
    fetch_oauth_profile,
    get_linkedin_status,
    import_linkedin_export,
    import_linkedin_jobs,
)
from job_finder.models import SearchPreferences
from job_finder.pipeline import run_pipeline
from job_finder.preferences import (
    DEFAULT_PREFERENCES_PATH,
    load_preferences,
    reset_preferences,
    save_preferences,
    validate_preferences_dict,
)
from job_finder.report_generator import generate_prep_for_job
from job_finder.resume_parser import discover_latest_resume, parse_resume_file
from job_finder.web_server import serve_forever


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _cmd_demo(args: argparse.Namespace) -> int:
    report = run_pipeline(
        preferences_path=args.preferences,
        output_dir=args.output_dir,
        use_samples=True,
    )
    print(f"AI Job Finder Demo Complete ({report.mode})")
    print(f"  Candidate        : {report.resume.candidate_name} ({report.resume.seniority})")
    print(f"  Raw Jobs         : {report.dedup_stats.raw_total} (LinkedIn={report.dedup_stats.linkedin_count}, Goozali={report.dedup_stats.goozali_count})")
    print(f"  Unique Jobs      : {report.dedup_stats.unique_total} (Duplicates removed={report.dedup_stats.duplicates_removed}, Both={report.dedup_stats.matched_both})")
    print(f"  Matched Ranked   : {len(report.matched_jobs)}")
    print(f"  Prep Plans (EN/HE): {len(report.prep_plans)} jobs ({len(report.prep_plans) * 2} HTML files)")
    print(f"  Main Report      : {report.report_paths.get('index_html')}")
    print(f"  Market Insights  : {report.report_paths.get('market_insights_html')}")
    print(f"  Attribution      : {report.attribution}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    report = run_pipeline(
        resume_path=args.resume,
        preferences_path=args.preferences,
        fetch_goozali=args.fetch_goozali,
        goozali_file=args.goozali_file,
        linkedin_file=args.linkedin_file,
        career_jobs_file=args.career_jobs_file,
        output_dir=args.output_dir,
        use_samples=False,
        top_n_prep=args.top_prep,
    )
    print(f"AI Job Finder Run Complete ({report.mode})")
    print(f"  Resume           : {report.resume.source_file}")
    print(f"  Raw Jobs         : {report.dedup_stats.raw_total} (LinkedIn={report.dedup_stats.linkedin_count}, Goozali={report.dedup_stats.goozali_count}, CareerPages={report.dedup_stats.career_page_count})")
    print(f"  Unique Jobs      : {report.dedup_stats.unique_total} (Removed {report.dedup_stats.duplicates_removed} duplicates)")
    print(f"  Matched Ranked   : {len(report.matched_jobs)} (Filtered out={report.filtered_out_count})")
    print(f"  Main Report      : {report.report_paths.get('index_html')}")
    print(f"  Market Insights  : {report.report_paths.get('market_insights_html')}")
    print(f"  Attribution      : {report.attribution}")
    for w in report.warnings:
        print(f"  [Warning] {w}")
    return 0


def _cmd_goozali(args: argparse.Namespace) -> int:
    sub = args.goozali_cmd
    client = GoozaliClient()

    if sub == "login":
        if args.start:
            res = client.login_start(name=args.name)
            _print_json(res)
            return 0
        if args.finish:
            res = client.login_finish(print_key=args.print_key)
            if args.print_key:
                print(res.get("apiKey", ""))
            else:
                print(f"Saved Goozali credentials to: {res.get('savedPath')}")
            return 0
        res = client.login_interactive(
            name=args.name,
            open_browser=not args.no_browser,
            print_key=args.print_key,
        )
        if args.print_key:
            print(res.get("apiKey", ""))
        else:
            print(f"Goozali login complete. Saved to: {res.get('savedPath')}")
        return 0

    if sub == "set-key-file":
        key_file = Path(args.path).expanduser()
        saved_path = save_goozali_settings({"goozali_api_key_file": str(key_file)})
        key, source = resolve_goozali_api_key()
        _print_json(
            {
                "settings_file": str(saved_path),
                "goozali_api_key_file": str(key_file),
                "file_exists": key_file.exists(),
                "key_resolved": bool(key),
                "key_source": source,
            }
        )
        return 0

    if sub == "status":
        key, source = resolve_goozali_api_key()
        info: dict[str, Any] = {
            "configured": bool(key),
            "key_source": source,
            "base_url": client.base_url,
            "attribution": "Jobs data: Goozali",
        }
        if key:
            try:
                info["usage"] = client.get_usage()
                info["headers"] = client.last_headers
            except GoozaliAPIError as exc:
                info["usage_error"] = str(exc)
        _print_json(info)
        return 0

    if sub == "today":
        params: dict[str, Any] = {}
        if args.field:
            params["field"] = args.field
        if args.mode:
            params["mode"] = args.mode
        if args.seniority:
            params["seniority"] = args.seniority
        if args.location:
            params["location"] = args.location
        if args.search:
            params["search"] = args.search
        payload = client.get_today_jobs(params=params, page=args.page)
        payload["attribution"] = "Jobs data: Goozali"
        _print_json(payload)
        return 0

    if sub == "fetch":
        prefs = load_preferences()
        latest_resume = discover_latest_resume("resumes")
        resume = parse_resume_file(latest_resume) if latest_resume else None
        jobs, meta = client.fetch_jobs(preferences=prefs, resume=resume, max_pages=args.max_pages)
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "attribution": "Jobs data: Goozali",
                    "meta": meta,
                    "jobs": [j.to_dict() for j in jobs],
                },
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        print(f"Fetched {len(jobs)} Goozali jobs -> {out_path} (Jobs data: Goozali)")
        return 0

    return 1


def _cmd_linkedin(args: argparse.Namespace) -> int:
    sub = args.linkedin_cmd

    if sub == "set-key-file":
        key_file = Path(args.path).expanduser()
        saved_path = save_goozali_settings({"goozali_api_key_file": str(key_file)})
        key, source = resolve_goozali_api_key()
        _print_json(
            {
                "settings_file": str(saved_path),
                "goozali_api_key_file": str(key_file),
                "file_exists": key_file.exists(),
                "key_resolved": bool(key),
                "key_source": source,
            }
        )
        return 0

    if sub == "status":
        status = get_linkedin_status()
        if status["oauth_token_set"]:
            try:
                status["oauth_userinfo"] = fetch_oauth_profile()
            except RuntimeError as exc:
                status["oauth_error"] = str(exc)
        _print_json(status)
        return 0

    if sub in {"import-profile", "import-export"}:
        profile = import_linkedin_export(args.path)
        print(f"Imported LinkedIn profile ({profile.get('name') or 'unnamed'}) -> data/linkedin_profile.json")
        return 0

    if sub == "import-jobs":
        jobs = import_linkedin_jobs(args.path)
        print(f"Imported {len(jobs)} LinkedIn jobs -> data/linkedin_jobs.json")
        return 0

    if sub == "search-urls":
        resume_path = Path(args.resume) if args.resume else discover_latest_resume("resumes")
        resume = parse_resume_file(resume_path) if (resume_path and resume_path.exists()) else None
        prefs = load_preferences()
        urls = build_linkedin_search_urls(resume, prefs)
        _print_json(urls)
        return 0

    return 1


def _cmd_preferences(args: argparse.Namespace) -> int:
    sub = args.pref_cmd
    pref_path = Path(args.path) if getattr(args, "path", None) else DEFAULT_PREFERENCES_PATH

    if sub == "show":
        prefs = load_preferences(pref_path)
        _print_json(
            {
                "mode": "resume_only" if prefs.is_resume_only() else "fine_tuned",
                "is_resume_only": prefs.is_resume_only(),
                "preferences_file": str(pref_path),
                "file_exists": pref_path.exists(),
                "preferences": prefs.to_dict(),
            }
        )
        return 0

    if sub == "reset":
        prefs = reset_preferences(pref_path)
        print(f"Reset preferences ({pref_path} removed). Active mode: resume_only={prefs.is_resume_only()}")
        return 0

    if sub == "set":
        if args.file:
            raw = json.loads(Path(args.file).read_text(encoding="utf-8"))
            prefs, warnings = validate_preferences_dict(raw)
        else:
            current = load_preferences(pref_path).to_dict()
            if args.target_roles is not None:
                current["target_roles"] = args.target_roles
            if args.must_have_skills is not None:
                current["must_have_skills"] = args.must_have_skills
            if args.nice_to_have_skills is not None:
                current["nice_to_have_skills"] = args.nice_to_have_skills
            if args.exclude_keywords is not None:
                current["exclude_keywords"] = args.exclude_keywords
            if args.exclude_companies is not None:
                current["exclude_companies"] = args.exclude_companies
            if args.locations is not None:
                current["locations"] = args.locations
            if args.work_modes is not None:
                current["work_modes"] = args.work_modes
            if args.seniority_levels is not None:
                current["seniority_levels"] = args.seniority_levels
            if args.fields is not None:
                current["fields"] = args.fields
            if args.ai_only is not None:
                current["ai_only"] = args.ai_only
            if args.managerial_only is not None:
                current["managerial_only"] = args.managerial_only
            if args.startup_only is not None:
                current["startup_only"] = args.startup_only
            if args.max_job_age_days is not None:
                current["max_job_age_days"] = args.max_job_age_days
            if args.max_applicants is not None:
                current["max_applicants"] = args.max_applicants
            if args.min_match_score is not None:
                current["min_match_score"] = args.min_match_score
            prefs, warnings = validate_preferences_dict(current)

        saved = save_preferences(prefs, pref_path)
        print(f"Saved preferences -> {saved} (mode={'resume_only' if prefs.is_resume_only() else 'fine_tuned'})")
        for w in warnings:
            print(f"  [Warning] {w}")
        return 0

    return 1


def _cmd_companies(args: argparse.Namespace) -> int:
    sub = args.companies_cmd
    if sub == "scrape-jobs":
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

    if sub == "enrich-careers":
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

    if sub == "sync-intl":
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

    full_csv = Path(args.full_csv)
    if sub == "sync":
        full_csv = download_companies_csv(output_path=full_csv, force=args.force)

    summary = filter_hightech_companies(
        input_csv=full_csv,
        output_csv=args.output_csv,
        summary_json=args.summary_json,
        active_only=not args.include_inactive,
        exclude_violating=args.exclude_violating,
        min_confidence=args.min_confidence,
    )
    print_companies_summary(summary)
    return 0


def _cmd_prep(args: argparse.Namespace) -> int:
    result = generate_prep_for_job(
        reports_dir=args.reports_dir,
        job_id=args.job_id,
        rank=args.rank,
        use_gemini=not args.no_llm,
    )
    print(f"Generated Interview Prep Plan ({result.get('generator', 'gemini')}) for #{result['rank']} {result['company']} — {result['job_title']}")
    print(f"  English (LTR) : {result['en_file']}")
    print(f"  Hebrew  (RTL) : {result['he_file']}")
    print(f"  Attribution   : {result['attribution']}")
    return 0


def _cmd_gemini(args: argparse.Namespace) -> int:
    sub = args.gemini_cmd
    if sub == "status":
        _print_json(get_gemini_status())
        return 0
    if sub == "logout":
        res = logout_gemini_browser_oauth()
        status = get_gemini_status()
        status.update(res)
        _print_json(status)
        return 0
    if sub == "login":
        import time

        res = start_gemini_browser_login()
        print(res.get("message", "Starting Google browser authorization..."))
        if res.get("login_status") == "already_signed_in":
            _print_json(get_gemini_status())
            return 0
        shown_url = ""
        deadline = time.time() + 180
        while time.time() < deadline:
            st = get_gemini_status()
            if st.get("login_auth_url") and st["login_auth_url"] != shown_url:
                shown_url = st["login_auth_url"]
                print(f"If your browser did not open automatically, visit:\n  {shown_url}")
            if st.get("oauth_logged_in"):
                print(f"Signed in with Google! ({st.get('oauth_email') or 'oauth-personal'})")
                return 0
            if not st.get("login_in_progress"):
                err = st.get("login_error") or "Google sign-in did not complete."
                print(f"Error: {err}", file=sys.stderr)
                return 1
            time.sleep(1.5)
        print("Timed out waiting for Google browser sign-in.", file=sys.stderr)
        return 1
    return 1


def _cmd_refresh(args: argparse.Namespace) -> int:
    cfg = load_app_config()
    summary = refresh_all_sources(
        reports_dir=args.output_dir or cfg.reports_dir,
        data_dir=cfg.data_dir,
        preferences_path=cfg.preferences_path,
        settings_path=cfg.settings_path,
        include_goozali=not args.skip_goozali,
        force_goozali=args.force_goozali,
        include_careers=not args.skip_careers,
        career_workers=args.workers or cfg.career_workers,
        career_max_per_company=cfg.career_max_per_company,
        goozali_min_interval_minutes=cfg.goozali_min_interval_minutes,
        top_prep=args.top_prep if args.top_prep is not None else cfg.top_prep,
    )
    if args.json:
        _print_json(summary)
        return 0 if summary.get("status") in {"ok", "partial", "already_running"} else 1
    print(f"Job Refresh Complete (status={summary.get('status')})")
    for src_name, info in (summary.get("sources") or {}).items():
        print(f"  {src_name:<14}: {json.dumps(info, ensure_ascii=False)}")
    pipe = summary.get("pipeline") or {}
    if pipe.get("rebuilt"):
        print(f"  Dashboard      : {pipe.get('unique_total')} unique ({pipe.get('duplicates_removed')} dupes removed), generated {pipe.get('generated_at')}")
    elif pipe.get("reason"):
        print(f"  Dashboard      : skipped rebuild ({pipe.get('reason')})")
    print(f"  Attribution    : {summary.get('attribution', 'Jobs data: Goozali')}")
    for w in summary.get("warnings") or []:
        print(f"  [Warning] {w}")
    return 0 if summary.get("status") in {"ok", "partial", "already_running"} else 1


def _cmd_llm(args: argparse.Namespace) -> int:
    sub = args.llm_cmd
    if sub == "status":
        _print_json(get_llm_status())
        return 0
    if sub == "set":
        save_llm_settings(
            provider=args.provider,
            model=args.model,
            base_url=args.base_url,
            api_key_file=args.api_key_file,
        )
        _print_json(get_llm_status())
        return 0
    return 1


def _cmd_db(args: argparse.Namespace) -> int:
    cfg = load_app_config()
    sub = args.db_cmd
    driver = detect_pg_driver()
    if sub == "status":
        configured = bool(cfg.database_url)
        info: dict[str, Any] = {
            "backend": "postgresql",
            "configured": configured,
            "driver": driver,
            "ok": False,
        }
        if configured and driver:
            try:
                store = AuthStore(
                    database_url=cfg.database_url,
                    users_root=cfg.data_dir / "users",
                    session_ttl_hours=cfg.session_ttl_hours,
                    allow_memory_fallback=False,
                )
                info["ok"] = store.ping()
            except Exception as exc:  # noqa: BLE001
                info["error"] = str(exc)
        elif not configured:
            info["error"] = "DATABASE_URL is not set."
        elif not driver:
            info["error"] = "No PostgreSQL driver installed. Install with: pip install \"psycopg[binary]>=3.2\""
        _print_json(info)
        return 0 if info["ok"] else 1
    if sub == "init":
        store = AuthStore(
            database_url=cfg.database_url,
            users_root=cfg.data_dir / "users",
            session_ttl_hours=cfg.session_ttl_hours,
            allow_memory_fallback=False,
        )
        store.init_schema()
        _print_json({"status": "ok", "backend": "postgresql", "driver": driver, "connected": store.ping()})
        return 0
    return 1


def _cmd_users(args: argparse.Namespace) -> int:
    import getpass

    cfg = load_app_config()
    store = AuthStore(
        database_url=cfg.database_url,
        users_root=cfg.data_dir / "users",
        session_ttl_hours=cfg.session_ttl_hours,
        allow_memory_fallback=False,
    )
    sub = args.users_cmd
    if sub == "list":
        _print_json(store.list_users())
        return 0
    if sub == "create":
        pw = args.password if args.password is not None else getpass.getpass("Password (min 8 chars): ")
        user = store.register_user(email=args.email, password=pw, display_name=args.name or "")
        _print_json({"status": "created", "user": user})
        return 0
    if sub == "reset-password":
        pw = args.password if args.password is not None else getpass.getpass("New password (min 8 chars): ")
        ok = store.reset_password(email=args.email, new_password=pw)
        if not ok:
            print(f"Error: user not found for email {args.email!r}", file=sys.stderr)
            return 1
        print(f"Password reset and active sessions revoked for {args.email}")
        return 0
    return 1


def _cmd_serve(args: argparse.Namespace) -> int:
    serve_forever(
        host=args.host,
        port=args.port,
        reports_dir=args.reports_dir,
        refresh_interval=args.refresh_interval,
        no_auto_refresh=args.no_auto_refresh,
        refresh_on_start=args.refresh_on_start,
        open_browser=args.open,
        no_auth=args.no_auth,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m job_finder",
        description="AI Job Finder Agent — Hybrid LinkedIn + Goozali job matching & bilingual interview prep.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # demo
    p_demo = sub.add_parser("demo", help="Run offline end-to-end demo using realistic sample data.")
    p_demo.add_argument("--output-dir", default="reports", help="Output directory for generated HTML reports.")
    p_demo.add_argument("--preferences", default=None, help="Optional preferences JSON path.")
    p_demo.set_defaults(func=_cmd_demo)

    # run
    p_run = sub.add_parser("run", help="Run job matching pipeline against your resume and job data.")
    p_run.add_argument("--resume", default=None, help="Path to resume (.docx/.md/.txt/.pdf). Auto-discovers in resumes/ if omitted.")
    p_run.add_argument("--preferences", default=None, help="Optional preferences JSON path (default: config/preferences.json).")
    p_run.add_argument("--fetch-goozali", action="store_true", help="Fetch fresh jobs from Goozali Jobs API v1.")
    p_run.add_argument("--goozali-file", default=None, help="Path to local Goozali jobs JSON file.")
    p_run.add_argument("--linkedin-file", default=None, help="Path to local LinkedIn jobs JSON file.")
    p_run.add_argument("--career-jobs-file", default=None, help="Path to scraped company career-page jobs JSON file.")
    p_run.add_argument("--output-dir", default="reports", help="Output directory for generated reports.")
    p_run.add_argument("--top-prep", type=int, default=5, help="Number of top jobs for bilingual EN/HE interview prep (default: 5).")
    p_run.set_defaults(func=_cmd_run)

    # goozali
    p_gz = sub.add_parser("goozali", help="Goozali Jobs API v1 commands.")
    gz_sub = p_gz.add_subparsers(dest="goozali_cmd", required=True)

    p_gz_login = gz_sub.add_parser("login", help="Authenticate via Goozali device flow.")
    p_gz_login.add_argument("--start", action="store_true", help="Only start device flow and print verification payload.")
    p_gz_login.add_argument("--finish", action="store_true", help="Poll previously started device flow.")
    p_gz_login.add_argument("--no-browser", action="store_true", help="Do not automatically open the browser.")
    p_gz_login.add_argument("--print-key", action="store_true", help="Print API key to stdout instead of saving credentials.")
    p_gz_login.add_argument("--name", default=None, help="Optional device label.")
    p_gz_login.set_defaults(func=_cmd_goozali)

    p_gz_set_key = gz_sub.add_parser(
        "set-key-file",
        help="Configure goozali_api_key_file in config/settings.json (never prints the key).",
    )
    p_gz_set_key.add_argument("path", help="Path to local Goozali API key file (plain text, KEY=VALUE, or JSON).")
    p_gz_set_key.set_defaults(func=_cmd_goozali)

    p_gz_status = gz_sub.add_parser("status", help="Show Goozali key source, tier, and quota usage.")
    p_gz_status.set_defaults(func=_cmd_goozali)

    p_gz_today = gz_sub.add_parser("today", help="Query Goozali /api/v1/jobs/today.")
    p_gz_today.add_argument("--field", nargs="+", default=None)
    p_gz_today.add_argument("--mode", nargs="+", default=None)
    p_gz_today.add_argument("--seniority", nargs="+", default=None)
    p_gz_today.add_argument("--location", nargs="+", default=None)
    p_gz_today.add_argument("--search", default=None)
    p_gz_today.add_argument("--page", type=int, default=1)
    p_gz_today.set_defaults(func=_cmd_goozali)

    p_gz_fetch = gz_sub.add_parser("fetch", help="Fetch jobs using resume/preferences and save to JSON.")
    p_gz_fetch.add_argument("--max-pages", type=int, default=2)
    p_gz_fetch.add_argument("--out", default="data/goozali_jobs.json")
    p_gz_fetch.set_defaults(func=_cmd_goozali)

    # linkedin
    p_li = sub.add_parser("linkedin", help="Hybrid LinkedIn connection commands.")
    li_sub = p_li.add_subparsers(dest="linkedin_cmd", required=True)

    p_li_status = li_sub.add_parser("status", help="Show LinkedIn OAuth, profile, and jobs status.")
    p_li_status.set_defaults(func=_cmd_linkedin)

    p_li_prof = li_sub.add_parser("import-profile", help="Import LinkedIn profile JSON or export archive.")
    p_li_prof.add_argument("path", help="Path to profile JSON, CSV folder, or .zip.")
    p_li_prof.set_defaults(func=_cmd_linkedin)

    p_li_exp = li_sub.add_parser("import-export", help="Import Official LinkedIn Data Export (.zip or folder of CSVs).")
    p_li_exp.add_argument("path", help="Path to LinkedIn Data Export .zip or directory.")
    p_li_exp.set_defaults(func=_cmd_linkedin)

    p_li_jobs = li_sub.add_parser("import-jobs", help="Import captured LinkedIn jobs JSON into data/linkedin_jobs.json.")
    p_li_jobs.add_argument("path", help="Path to LinkedIn jobs JSON file.")
    p_li_jobs.set_defaults(func=_cmd_linkedin)

    p_li_urls = li_sub.add_parser("search-urls", help="Generate LinkedIn search URLs for Antigravity Browser workflow.")
    p_li_urls.add_argument("--resume", default=None, help="Optional explicit resume path.")
    p_li_urls.set_defaults(func=_cmd_linkedin)

    # preferences
    p_pref = sub.add_parser("preferences", help="Inspect, customize, or reset search preferences.")
    pref_sub = p_pref.add_subparsers(dest="pref_cmd", required=True)

    p_pref_show = pref_sub.add_parser("show", help="Show current search preferences and active mode.")
    p_pref_show.add_argument("--path", default=None, help="Optional preferences JSON path.")
    p_pref_show.set_defaults(func=_cmd_preferences)

    p_pref_set = pref_sub.add_parser("set", help="Set search preferences from flags or a JSON file.")
    p_pref_set.add_argument("--path", default=None, help="Target preferences JSON path.")
    p_pref_set.add_argument("--file", default=None, help="Load complete preferences from a JSON file.")
    p_pref_set.add_argument("--target-roles", nargs="+", default=None)
    p_pref_set.add_argument("--must-have-skills", nargs="+", default=None)
    p_pref_set.add_argument("--nice-to-have-skills", nargs="+", default=None)
    p_pref_set.add_argument("--exclude-keywords", nargs="+", default=None)
    p_pref_set.add_argument("--exclude-companies", nargs="+", default=None)
    p_pref_set.add_argument("--locations", nargs="+", default=None)
    p_pref_set.add_argument("--work-modes", nargs="+", default=None)
    p_pref_set.add_argument("--seniority-levels", nargs="+", default=None)
    p_pref_set.add_argument("--fields", nargs="+", default=None)
    p_pref_set.add_argument("--ai-only", action=argparse.BooleanOptionalAction, default=None)
    p_pref_set.add_argument("--managerial-only", action=argparse.BooleanOptionalAction, default=None)
    p_pref_set.add_argument("--startup-only", action=argparse.BooleanOptionalAction, default=None)
    p_pref_set.add_argument("--max-job-age-days", type=int, default=None)
    p_pref_set.add_argument("--max-applicants", type=int, default=None)
    p_pref_set.add_argument("--min-match-score", type=int, default=None)
    p_pref_set.set_defaults(func=_cmd_preferences)

    p_pref_reset = pref_sub.add_parser("reset", help="Reset preferences back to Resume-Only Mode.")
    p_pref_reset.add_argument("--path", default=None, help="Optional preferences JSON path.")
    p_pref_reset.set_defaults(func=_cmd_preferences)

    # companies
    p_co = sub.add_parser("companies", help="Download and filter Israeli Companies Registrar CSV (data.gov.il).")
    co_sub = p_co.add_subparsers(dest="companies_cmd", required=True)

    for sub_name, sub_help in (
        ("sync", "Download full Companies Registrar CSV (if missing/--force) and filter High-Tech."),
        ("filter", "Filter an already-downloaded local Companies Registrar CSV for High-Tech."),
    ):
        p_co_cmd = co_sub.add_parser(sub_name, help=sub_help)
        if sub_name == "sync":
            p_co_cmd.add_argument("--force", action="store_true", help="Re-download full CSV even if cached.")
        p_co_cmd.add_argument("--include-inactive", action="store_true", help="Include inactive/dissolved companies.")
        p_co_cmd.add_argument("--exclude-violating", action="store_true", help="Exclude violating ('מפרה') companies.")
        p_co_cmd.add_argument("--min-confidence", choices=["high", "medium"], default="medium")
        p_co_cmd.add_argument("--full-csv", default=str(DEFAULT_FULL_CSV_PATH))
        p_co_cmd.add_argument("--output-csv", default=str(DEFAULT_HIGHTECH_CSV_PATH))
        p_co_cmd.add_argument("--summary-json", default=str(DEFAULT_SUMMARY_JSON_PATH))
        p_co_cmd.set_defaults(func=_cmd_companies)

    p_co_intl = co_sub.add_parser(
        "sync-intl",
        help="Fetch US & International High-Tech companies (NASDAQ + SEC EDGAR + Y Combinator).",
    )
    p_co_intl.add_argument("--us-only", action="store_true", help="Keep United States companies only.")
    p_co_intl.add_argument("--public-only", action="store_true", help="Include US exchange-listed public companies only.")
    p_co_intl.add_argument("--yc-only", action="store_true", help="Include Y Combinator startups only.")
    p_co_intl.add_argument("--hiring-only", action="store_true", help="Keep companies marked is_hiring=yes only.")
    p_co_intl.add_argument("--include-biopharma", action="store_true", help="Include pure BioPharma companies.")
    p_co_intl.add_argument("--include-inactive-yc", action="store_true", help="Include inactive/acquired YC startups.")
    p_co_intl.add_argument("--israel-csv", default=str(DEFAULT_ISRAEL_CSV_PATH))
    p_co_intl.add_argument("--no-israel-crossref", action="store_true")
    p_co_intl.add_argument("--output-csv", default=str(DEFAULT_INTL_CSV_PATH))
    p_co_intl.add_argument("--summary-json", default=str(DEFAULT_INTL_SUMMARY_PATH))
    p_co_intl.set_defaults(func=_cmd_companies)

    p_co_careers = co_sub.add_parser(
        "enrich-careers",
        help="Discover career page URLs for Israeli High-Tech companies via free public sources.",
    )
    p_co_careers.add_argument("--csv", default=str(DEFAULT_ICA_CSV_PATH))
    p_co_careers.add_argument("--cache", default=str(DEFAULT_CAREERS_CACHE_PATH))
    p_co_careers.add_argument("--summary-json", default=str(DEFAULT_CAREERS_SUMMARY_PATH))
    p_co_careers.add_argument("--all", action="store_true", help="Process all CSV rows instead of high-signal subset.")
    p_co_careers.add_argument("--min-confidence", choices=["high", "medium"], default="high")
    p_co_careers.add_argument("--min-report-year", type=int, default=2024)
    p_co_careers.add_argument("--include-violating", action="store_true")
    p_co_careers.add_argument("--workers", type=int, default=24)
    p_co_careers.add_argument("--limit", type=int, default=None)
    p_co_careers.add_argument("--force", action="store_true", help="Ignore existing cache and re-check.")
    p_co_careers.add_argument("--refresh-wikidata", action="store_true", help="Re-fetch Wikidata cache.")
    p_co_careers.set_defaults(func=_cmd_companies)

    p_co_scrape = co_sub.add_parser(
        "scrape-jobs",
        help="Scrape open positions from enriched company career URLs into data/career_page_jobs.json.",
    )
    p_co_scrape.add_argument("--csv", default=None, help="Explicit enriched CSV path.")
    p_co_scrape.add_argument("--out", default=str(DEFAULT_CAREER_JOBS_PATH))
    p_co_scrape.add_argument("--summary-json", default=str(DEFAULT_CAREER_JOBS_SUMMARY_PATH))
    p_co_scrape.add_argument("--workers", type=int, default=16)
    p_co_scrape.add_argument("--limit", type=int, default=None)
    p_co_scrape.add_argument("--max-per-company", type=int, default=50)
    p_co_scrape.add_argument("--global-all", action="store_true", help="Do not filter large global boards to Israel/Remote.")
    p_co_scrape.set_defaults(func=_cmd_companies)

    # prep
    p_prep = sub.add_parser("prep", help="Generate bilingual EN/HE interview prep plan on demand for any matched job.")
    p_prep.add_argument("--job-id", default=None, help="Job ID from reports/report_data.json.")
    p_prep.add_argument("--rank", type=int, default=None, help="Job rank number (#1, #2, ...) from reports/index.html.")
    p_prep.add_argument("--reports-dir", default="reports", help="Directory containing report_data.json and index.html.")
    p_prep.add_argument("--no-llm", action="store_true", help="Use offline template instead of Gemini LLM.")
    p_prep.set_defaults(func=_cmd_prep)

    # gemini
    p_gem = sub.add_parser("gemini", help="Manage Google Browser OAuth authentication for Gemini LLM.")
    gem_sub = p_gem.add_subparsers(dest="gemini_cmd", required=True)

    p_gem_status = gem_sub.add_parser("status", help="Show Gemini auth status (Browser OAuth or API Key).")
    p_gem_status.set_defaults(func=_cmd_gemini)

    p_gem_login = gem_sub.add_parser("login", help="Sign in with Google via browser OAuth (no API key needed).")
    p_gem_login.set_defaults(func=_cmd_gemini)

    p_gem_logout = gem_sub.add_parser("logout", help="Sign out from Google Browser OAuth.")
    p_gem_logout.set_defaults(func=_cmd_gemini)

    # refresh
    p_ref = sub.add_parser("refresh", help="Refresh Goozali (quota-aware) + Career Pages, merge LinkedIn, and rebuild HTML report.")
    p_ref.add_argument("--force-goozali", action="store_true", help="Ignore Goozali cooldown and fetch now (respects API errors).")
    p_ref.add_argument("--skip-goozali", action="store_true", help="Keep cached Goozali snapshot.")
    p_ref.add_argument("--skip-careers", action="store_true", help="Keep cached company career-page snapshot.")
    p_ref.add_argument("--workers", type=int, default=None, help="Concurrent career-page scraper workers.")
    p_ref.add_argument("--top-prep", type=int, default=None, help="Number of top jobs for bilingual EN/HE prep.")
    p_ref.add_argument("--output-dir", default=None, help="Output directory for generated HTML reports.")
    p_ref.add_argument("--json", action="store_true", help="Output summary as JSON.")
    p_ref.set_defaults(func=_cmd_refresh)

    # llm
    p_llm = sub.add_parser("llm", help="Manage multi-LLM provider configuration (Gemini, Claude, OpenAI GPT, OpenAI-compatible).")
    llm_sub = p_llm.add_subparsers(dest="llm_cmd", required=True)
    p_llm_status = llm_sub.add_parser("status", help="Show status of all configured LLM providers.")
    p_llm_status.set_defaults(func=_cmd_llm)
    p_llm_set = llm_sub.add_parser("set", help="Select active LLM provider and optional model/base URL/key file.")
    p_llm_set.add_argument("--provider", choices=list(SUPPORTED_PROVIDERS), required=True)
    p_llm_set.add_argument("--model", default=None)
    p_llm_set.add_argument("--base-url", default=None)
    p_llm_set.add_argument("--api-key-file", default=None)
    p_llm_set.set_defaults(func=_cmd_llm)

    # db
    p_db = sub.add_parser("db", help="Initialize or check the PostgreSQL database.")
    db_sub = p_db.add_subparsers(dest="db_cmd", required=True)
    p_db_init = db_sub.add_parser("init", help="Create PostgreSQL tables and indexes if missing.")
    p_db_init.set_defaults(func=_cmd_db)
    p_db_status = db_sub.add_parser("status", help="Check PostgreSQL configuration, driver, and connectivity.")
    p_db_status.set_defaults(func=_cmd_db)

    # users
    p_users = sub.add_parser("users", help="Manage multi-user login accounts (PostgreSQL).")
    users_sub = p_users.add_subparsers(dest="users_cmd", required=True)
    p_u_list = users_sub.add_parser("list", help="List registered users (no secrets).")
    p_u_list.set_defaults(func=_cmd_users)
    p_u_create = users_sub.add_parser("create", help="Create a new user account.")
    p_u_create.add_argument("--email", required=True)
    p_u_create.add_argument("--name", default="")
    p_u_create.add_argument("--password", default=None, help="Optional password (prompts securely if omitted).")
    p_u_create.set_defaults(func=_cmd_users)
    p_u_reset = users_sub.add_parser("reset-password", help="Reset a user's password and revoke existing sessions.")
    p_u_reset.add_argument("--email", required=True)
    p_u_reset.add_argument("--password", default=None, help="Optional new password (prompts securely if omitted).")
    p_u_reset.set_defaults(func=_cmd_users)

    # serve
    p_serve = sub.add_parser("serve", help="Start local Preferences UI, Report server & hourly job refresh scheduler.")
    p_serve.add_argument("--host", default=None, help="Bind host (default 127.0.0.1; remote binds require JOB_FINDER_ALLOW_REMOTE_BIND=1).")
    p_serve.add_argument("--port", type=int, default=None, help="Server port (default: 8765).")
    p_serve.add_argument("--reports-dir", default=None, help="Directory containing generated HTML reports.")
    p_serve.add_argument("--refresh-interval", type=int, default=None, help="Seconds between automatic refreshes (default: 3600 = hourly; 0 disables).")
    p_serve.add_argument("--no-auto-refresh", action="store_true", help="Disable automatic periodic job refresh.")
    p_serve.add_argument("--refresh-on-start", action="store_true", help="Trigger an initial background refresh immediately on startup.")
    p_serve.add_argument("--no-auth", action="store_true", help="Disable login requirement for single-user local usage.")
    p_serve.add_argument("--open", action="store_true", help="Open the dashboard in the default browser.")
    p_serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (AuthError, GeminiAPIError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except GoozaliAPIError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        if exc.retry_after is not None:
            print(f"Retry-After: {exc.retry_after} seconds", file=sys.stderr)
        if exc.quota_headers:
            quota_str = ", ".join(f"{k}={v}" for k, v in exc.quota_headers.items())
            print(f"Quota headers: {quota_str}", file=sys.stderr)
        return 1
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
