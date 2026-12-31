"""Quota-aware background hourly job refresh scheduler across Goozali, Career Pages, and LinkedIn."""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from job_finder.career_scraper import (
    DEFAULT_ENRICHED_CSV_CANDIDATES,
    scrape_all_career_pages,
)
from job_finder.goozali_client import (
    GoozaliAPIError,
    GoozaliClient,
    resolve_goozali_api_key,
)
from job_finder.models import ResumeProfile
from job_finder.pipeline import run_pipeline
from job_finder.preferences import load_preferences
from job_finder.report_generator import generate_awaiting_upload_dashboard
from job_finder.resume_parser import discover_latest_resume, parse_resume_file

logger = logging.getLogger("job_finder.scheduler")

DEFAULT_REFRESH_STATE_PATH = Path("data") / "refresh_state.json"
_REFRESH_LOCK = threading.Lock()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _should_fetch_goozali(
    state: dict[str, Any],
    *,
    now: datetime,
    force_goozali: bool,
    min_interval_minutes: int,
) -> tuple[bool, str, int]:
    """Determine whether Goozali should be queried right now without exhausting daily quota."""
    if force_goozali:
        return True, "forced", 2

    plan = str(state.get("goozali_plan") or "").strip().lower()
    calls_today = _safe_int(state.get("goozali_calls_today"), 0)
    daily_limit = _safe_int(state.get("goozali_daily_limit"), 0)
    last_dt = _parse_iso(state.get("goozali_last_fetched_at"))

    is_basic = plan == "basic" or (daily_limit > 0 and daily_limit <= 25)
    same_utc_day = bool(last_dt and last_dt.astimezone(timezone.utc).date() == now.astimezone(timezone.utc).date())

    max_pages = 2
    if is_basic and same_utc_day and daily_limit > 0:
        remaining = daily_limit - calls_today
        if remaining <= 2:
            return False, "daily_quota_guard", 0
        if remaining <= 6:
            max_pages = 1

    if min_interval_minutes > 0:
        cooldown_min = min_interval_minutes
    elif is_basic:
        cooldown_min = 120
    elif plan == "plus":
        cooldown_min = 60
    else:
        # Unknown plan before first call — default conservatively to 120m
        cooldown_min = 120

    if last_dt is None:
        return True, "initial_fetch", max_pages

    elapsed_min = (now - last_dt).total_seconds() / 60.0
    if elapsed_min >= cooldown_min:
        return True, "due", max_pages

    remaining_min = max(1, int(round(cooldown_min - elapsed_min)))
    return False, f"cooldown_{remaining_min}m", 0


def _read_json_job_count(path: Path) -> tuple[int, str | None]:
    if not path.exists():
        return 0, None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        jobs = data.get("jobs", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
        return len(jobs), mtime
    except (OSError, json.JSONDecodeError):
        return 0, None


def _find_enriched_csv(data_dir: Path) -> Path | None:
    for candidate in DEFAULT_ENRICHED_CSV_CANDIDATES:
        local = data_dir / candidate.name
        if local.exists():
            return local
    for candidate in DEFAULT_ENRICHED_CSV_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def _load_saved_report_resume(reports_dir: Path) -> ResumeProfile | None:
    data_file = reports_dir / "report_data.json"
    if not data_file.exists():
        return None
    try:
        rd = json.loads(data_file.read_text(encoding="utf-8"))
        r = rd.get("resume")
        if not isinstance(r, dict):
            return None
        src = str(r.get("source_file") or "")
        if not src or src == "<awaiting-upload>":
            return None
        return ResumeProfile(
            source_file=src,
            candidate_name=str(r.get("candidate_name") or "Candidate"),
            raw_text=str(r.get("raw_text") or ""),
            skills=list(r.get("skills") or []),
            titles=list(r.get("titles") or []),
            seniority=str(r.get("seniority") or "Mid"),
            years_experience=r.get("years_experience"),
            domains=list(r.get("domains") or []),
            locations=list(r.get("locations") or []),
            work_modes=list(r.get("work_modes") or []),
            has_metrics=bool(r.get("has_metrics", False)),
            has_summary=bool(r.get("has_summary", False)),
            has_links=bool(r.get("has_links", False)),
            word_count=int(r.get("word_count") or 0),
            linkedin_headline=str(r.get("linkedin_headline") or ""),
        )
    except (OSError, json.JSONDecodeError, TypeError, ValueError):
        return None


def _read_report_generated_at(reports_dir: Path) -> str | None:
    data_file = reports_dir / "report_data.json"
    if not data_file.exists():
        return None
    try:
        rd = json.loads(data_file.read_text(encoding="utf-8"))
        val = str(rd.get("generated_at") or "").strip()
        return val or None
    except (OSError, json.JSONDecodeError):
        return None


def refresh_all_sources(
    *,
    reports_dir: str | Path = "reports",
    data_dir: str | Path = "data",
    preferences_path: str | Path | None = None,
    settings_path: str | Path | None = None,
    state_path: str | Path | None = None,
    include_goozali: bool = True,
    force_goozali: bool = False,
    include_careers: bool = True,
    career_workers: int = 16,
    career_max_per_company: int = 50,
    goozali_min_interval_minutes: int = 0,
    top_prep: int = 5,
) -> dict[str, Any]:
    """Refresh Goozali (quota-aware), Career Pages, merge cached LinkedIn, and rebuild HTML reports."""
    if not _REFRESH_LOCK.acquire(blocking=False):
        return {"status": "already_running", "message": "A job refresh is already in progress."}

    r_dir = Path(reports_dir)
    d_dir = Path(data_dir)
    st_path = Path(state_path) if state_path is not None else (d_dir / "refresh_state.json")
    s_path = Path(settings_path) if settings_path is not None else None
    p_path = Path(preferences_path) if preferences_path is not None else None
    gz_file = d_dir / "goozali_jobs.json"
    li_file = d_dir / "linkedin_jobs.json"
    cp_file = d_dir / "career_page_jobs.json"
    cp_summary_file = d_dir / "career_jobs_summary.json"

    now = _utc_now()
    state = _load_state(st_path)
    state["running"] = True
    state["last_started_at"] = now.isoformat()
    _write_json_atomic(st_path, state)

    warnings: list[str] = []
    sources_report: dict[str, Any] = {}

    try:
        prefs = load_preferences(p_path)
        latest_resume_path = discover_latest_resume("resumes")
        saved_resume = None if latest_resume_path else _load_saved_report_resume(r_dir)
        resume_for_goozali: ResumeProfile | None = None
        if latest_resume_path:
            try:
                resume_for_goozali = parse_resume_file(latest_resume_path)
            except Exception:  # noqa: BLE001
                resume_for_goozali = None
        elif saved_resume is not None:
            resume_for_goozali = saved_resume

        # 1. Goozali (quota-aware)
        gz_key, _gz_src = resolve_goozali_api_key(settings_path=s_path)
        if not include_goozali:
            gz_count, _ = _read_json_job_count(gz_file)
            sources_report["goozali"] = {"status": "skipped", "reason": "disabled_by_flag", "cached_count": gz_count}
        elif not gz_key:
            gz_count, _ = _read_json_job_count(gz_file)
            sources_report["goozali"] = {"status": "skipped", "reason": "not_configured", "cached_count": gz_count}
        else:
            should_fetch, reason, max_pages = _should_fetch_goozali(
                state,
                now=now,
                force_goozali=force_goozali,
                min_interval_minutes=goozali_min_interval_minutes,
            )
            if should_fetch:
                try:
                    client = GoozaliClient(settings_path=s_path)
                    gz_jobs, gz_meta = client.fetch_jobs(
                        preferences=prefs,
                        resume=resume_for_goozali,
                        max_pages=max_pages,
                    )
                    _write_json_atomic(
                        gz_file,
                        {
                            "attribution": "Jobs data: Goozali",
                            "fetched_at": now.isoformat(),
                            "meta": gz_meta,
                            "jobs": [j.to_dict() for j in gz_jobs],
                        },
                    )
                    headers = gz_meta.get("headers") or {}
                    state["goozali_last_fetched_at"] = now.isoformat()
                    if headers.get("X-Goozali-Plan"):
                        state["goozali_plan"] = str(headers["X-Goozali-Plan"]).lower()
                    if headers.get("X-Goozali-Calls-Today") is not None:
                        state["goozali_calls_today"] = _safe_int(headers["X-Goozali-Calls-Today"], 0)
                    if headers.get("X-Goozali-Daily-Limit") is not None:
                        state["goozali_daily_limit"] = _safe_int(headers["X-Goozali-Daily-Limit"], 0)
                    if gz_meta.get("fallback_402"):
                        warnings.append("Goozali Basic plan detected: used /api/v1/jobs/today.")
                    if gz_meta.get("rate_limit_warning"):
                        warnings.append(str(gz_meta["rate_limit_warning"]))
                    sources_report["goozali"] = {
                        "status": "updated",
                        "reason": reason,
                        "count": len(gz_jobs),
                        "plan": state.get("goozali_plan", ""),
                        "calls_today": state.get("goozali_calls_today"),
                        "daily_limit": state.get("goozali_daily_limit"),
                    }
                except GoozaliAPIError as exc:
                    gz_count, _ = _read_json_job_count(gz_file)
                    msg = f"Goozali refresh failed (using {gz_count} cached): {exc}"
                    warnings.append(msg)
                    logger.warning("%s", msg)
                    sources_report["goozali"] = {"status": "error", "error": str(exc), "cached_count": gz_count}
            else:
                gz_count, _ = _read_json_job_count(gz_file)
                sources_report["goozali"] = {
                    "status": "skipped",
                    "reason": reason,
                    "cached_count": gz_count,
                    "plan": state.get("goozali_plan", ""),
                    "calls_today": state.get("goozali_calls_today"),
                    "daily_limit": state.get("goozali_daily_limit"),
                }

        # 2. Company Career Pages (unlimited public ATS/JSON-LD/HTML)
        if not include_careers:
            cp_count, _ = _read_json_job_count(cp_file)
            sources_report["career_pages"] = {"status": "skipped", "reason": "disabled_by_flag", "cached_count": cp_count}
        else:
            enriched_csv = _find_enriched_csv(d_dir)
            if enriched_csv is None:
                cp_count, _ = _read_json_job_count(cp_file)
                sources_report["career_pages"] = {"status": "skipped", "reason": "no_enriched_csv", "cached_count": cp_count}
            else:
                try:
                    cp_summary = scrape_all_career_pages(
                        csv_path=enriched_csv,
                        output_json=cp_file,
                        summary_json=cp_summary_file,
                        workers=career_workers,
                        max_per_company=career_max_per_company,
                    )
                    sources_report["career_pages"] = {
                        "status": "updated",
                        "count": int(cp_summary.get("jobs_total") or 0),
                        "companies_with_jobs": int(cp_summary.get("companies_with_jobs") or 0),
                    }
                except Exception as exc:  # noqa: BLE001
                    cp_count, _ = _read_json_job_count(cp_file)
                    msg = f"Career pages refresh failed (using {cp_count} cached): {exc}"
                    warnings.append(msg)
                    logger.warning("%s", msg)
                    sources_report["career_pages"] = {"status": "error", "error": str(exc), "cached_count": cp_count}

        # 3. LinkedIn (policy-safe: reads latest imported snapshot, never headless scraping)
        li_count, li_mtime = _read_json_job_count(li_file)
        sources_report["linkedin"] = {
            "status": "cached",
            "count": li_count,
            "updated_at": li_mtime,
        }

        # 4. Rebuild pipeline & HTML dashboard
        pipeline_info: dict[str, Any] = {}
        if latest_resume_path is not None or saved_resume is not None:
            report = run_pipeline(
                resume_path=latest_resume_path,
                resume_override=None if latest_resume_path else saved_resume,
                preferences_path=p_path,
                fetch_goozali=False,
                goozali_file=gz_file,
                linkedin_file=li_file,
                career_jobs_file=cp_file,
                output_dir=r_dir,
                use_samples=False,
                top_n_prep=top_prep,
            )
            pipeline_info = {
                "rebuilt": True,
                "candidate_name": report.resume.candidate_name,
                "raw_total": report.dedup_stats.raw_total,
                "unique_total": report.dedup_stats.unique_total,
                "duplicates_removed": report.dedup_stats.duplicates_removed,
                "matched_count": len(report.matched_jobs),
                "generated_at": report.generated_at,
            }
        else:
            generate_awaiting_upload_dashboard(r_dir)
            pipeline_info = {
                "rebuilt": False,
                "reason": "no_resume_yet",
            }

        completed_at = _utc_now().isoformat()
        final_status = "partial" if warnings else "ok"
        summary = {
            "status": final_status,
            "completed_at": completed_at,
            "attribution": "Jobs data: Goozali",
            "sources": sources_report,
            "pipeline": pipeline_info,
            "warnings": warnings,
        }
        state.update(
            {
                "running": False,
                "last_completed_at": completed_at,
                "last_status": final_status,
                "warnings": warnings,
                "last_summary": summary,
            }
        )
        _write_json_atomic(st_path, state)
        logger.info("Job refresh finished (%s): %s", final_status, pipeline_info)
        return summary
    except Exception as exc:  # noqa: BLE001
        completed_at = _utc_now().isoformat()
        state.update(
            {
                "running": False,
                "last_completed_at": completed_at,
                "last_status": "error",
                "warnings": [str(exc)],
            }
        )
        _write_json_atomic(st_path, state)
        logger.exception("Job refresh failed unexpectedly")
        return {"status": "error", "error": str(exc), "completed_at": completed_at}
    finally:
        _REFRESH_LOCK.release()


class JobRefreshScheduler:
    """Background daemon scheduler that refreshes job sources on a fixed interval (default hourly)."""

    def __init__(
        self,
        *,
        interval_seconds: int = 3600,
        reports_dir: str | Path = "reports",
        data_dir: str | Path = "data",
        preferences_path: str | Path | None = None,
        settings_path: str | Path | None = None,
        state_path: str | Path | None = None,
        refresh_on_start: bool = False,
        goozali_min_interval_minutes: int = 0,
        career_workers: int = 16,
        career_max_per_company: int = 50,
        top_prep: int = 5,
    ) -> None:
        self.interval_seconds = max(0, int(interval_seconds))
        self.reports_dir = Path(reports_dir)
        self.data_dir = Path(data_dir)
        self.preferences_path = Path(preferences_path) if preferences_path is not None else None
        self.settings_path = Path(settings_path) if settings_path is not None else None
        self.state_path = Path(state_path) if state_path is not None else (self.data_dir / "refresh_state.json")
        self.refresh_on_start = bool(refresh_on_start)
        self.goozali_min_interval_minutes = int(goozali_min_interval_minutes)
        self.career_workers = int(career_workers)
        self.career_max_per_company = int(career_max_per_company)
        self.top_prep = int(top_prep)

        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._meta_lock = threading.Lock()
        self._next_run_at: datetime | None = None
        self._manual_pending: dict[str, Any] | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._wake_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="job-refresh-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def trigger_now(
        self,
        *,
        force_goozali: bool = False,
        include_goozali: bool = True,
        include_careers: bool = True,
    ) -> tuple[bool, dict[str, Any]]:
        """Trigger an immediate background refresh without blocking the HTTP request thread."""
        if _REFRESH_LOCK.locked():
            return False, self.get_status()
        with self._meta_lock:
            self._manual_pending = {
                "force_goozali": bool(force_goozali),
                "include_goozali": bool(include_goozali),
                "include_careers": bool(include_careers),
            }
        # Ensure thread exists even when periodic interval is 0 (manual-only mode)
        if self._thread is None or not self._thread.is_alive():
            t = threading.Thread(
                target=self._execute_once,
                kwargs=dict(self._manual_pending or {}),
                name="job-refresh-manual",
                daemon=True,
            )
            with self._meta_lock:
                self._manual_pending = None
            t.start()
        else:
            self._wake_event.set()
        return True, self.get_status()

    def _execute_once(
        self,
        *,
        force_goozali: bool = False,
        include_goozali: bool = True,
        include_careers: bool = True,
    ) -> dict[str, Any]:
        return refresh_all_sources(
            reports_dir=self.reports_dir,
            data_dir=self.data_dir,
            preferences_path=self.preferences_path,
            settings_path=self.settings_path,
            state_path=self.state_path,
            include_goozali=include_goozali,
            force_goozali=force_goozali,
            include_careers=include_careers,
            career_workers=self.career_workers,
            career_max_per_company=self.career_max_per_company,
            goozali_min_interval_minutes=self.goozali_min_interval_minutes,
            top_prep=self.top_prep,
        )

    def _run_loop(self) -> None:
        if self.refresh_on_start and not self._stop_event.is_set():
            self._execute_once()

        while not self._stop_event.is_set():
            if self.interval_seconds <= 0:
                break
            next_dt = _utc_now() + timedelta(seconds=self.interval_seconds)
            with self._meta_lock:
                self._next_run_at = next_dt

            woke = self._wake_event.wait(timeout=self.interval_seconds)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break

            with self._meta_lock:
                opts = self._manual_pending or {}
                self._manual_pending = None

            if woke and opts:
                self._execute_once(**opts)
            else:
                self._execute_once()

    def get_status(self) -> dict[str, Any]:
        state = _load_state(self.state_path)
        with self._meta_lock:
            next_iso = self._next_run_at.isoformat() if self._next_run_at else None
        is_running = bool(_REFRESH_LOCK.locked() or state.get("running"))
        return {
            "enabled": self.interval_seconds > 0,
            "interval_seconds": self.interval_seconds,
            "running": is_running,
            "next_run_at": next_iso,
            "last_started_at": state.get("last_started_at"),
            "last_completed_at": state.get("last_completed_at"),
            "last_status": state.get("last_status"),
            "warnings": state.get("warnings") or [],
            "goozali_plan": state.get("goozali_plan"),
            "goozali_calls_today": state.get("goozali_calls_today"),
            "goozali_daily_limit": state.get("goozali_daily_limit"),
            "goozali_last_fetched_at": state.get("goozali_last_fetched_at"),
            "last_summary": state.get("last_summary"),
            "report_generated_at": _read_report_generated_at(self.reports_dir),
            "attribution": "Jobs data: Goozali",
        }
