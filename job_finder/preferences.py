"""Load, validate, save, and reset optional SearchPreferences with Resume-Only fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from job_finder.models import DEFAULT_SCORING_WEIGHTS, SearchPreferences

DEFAULT_PREFERENCES_PATH = Path("config") / "preferences.json"
VALID_WORK_MODES = {"Remote", "Hybrid", "On-site"}


def validate_preferences_dict(data: dict[str, Any]) -> tuple[SearchPreferences, list[str]]:
    """Validate raw preferences dict and return normalized SearchPreferences + warnings."""
    if not isinstance(data, dict):
        raise ValueError("Preferences payload must be a JSON object.")

    warnings: list[str] = []

    # Validate work modes gently (normalize case)
    if "work_modes" in data and isinstance(data["work_modes"], list):
        normalized_modes: list[str] = []
        mode_map = {
            "remote": "Remote",
            "hybrid": "Hybrid",
            "on-site": "On-site",
            "onsite": "On-site",
            "office": "On-site",
            "in-office": "On-site",
        }
        for item in data["work_modes"]:
            key = str(item).strip().lower()
            if key in mode_map:
                val = mode_map[key]
                if val not in normalized_modes:
                    normalized_modes.append(val)
            elif str(item).strip():
                warnings.append(f"Unrecognized work_mode '{item}' ignored.")
        data = dict(data)
        data["work_modes"] = normalized_modes

    # Validate numeric bounds explicitly so callers get clean 400 errors on bad input
    for num_field in ("max_job_age_days", "max_applicants"):
        val = data.get(num_field)
        if val is not None and val != "":
            try:
                num = int(val)
                if num < 0:
                    raise ValueError(f"{num_field} must be >= 0.")
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{num_field} must be a non-negative integer.") from exc

    if "min_match_score" in data and data["min_match_score"] not in (None, ""):
        try:
            score = int(data["min_match_score"])
            if not (0 <= score <= 100):
                raise ValueError("min_match_score must be between 0 and 100.")
        except (TypeError, ValueError) as exc:
            raise ValueError("min_match_score must be an integer between 0 and 100.") from exc

    if "scoring_weights" in data and data["scoring_weights"] is not None:
        rw = data["scoring_weights"]
        if not isinstance(rw, dict):
            raise ValueError("scoring_weights must be an object.")
        total = 0.0
        for key in DEFAULT_SCORING_WEIGHTS:
            val = rw.get(key, DEFAULT_SCORING_WEIGHTS[key])
            try:
                fval = float(val)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"scoring_weights.{key} must be numeric.") from exc
            if fval < 0:
                raise ValueError(f"scoring_weights.{key} must be >= 0.")
            total += fval
        if total <= 0:
            raise ValueError("Sum of scoring_weights must be > 0.")

    prefs = SearchPreferences.from_dict(data)
    return prefs, warnings


def load_preferences(path: str | Path | None = None) -> SearchPreferences:
    """Load preferences from JSON file, or return Resume-Only defaults if absent/empty."""
    target = Path(path) if path is not None else DEFAULT_PREFERENCES_PATH
    if not target.exists():
        return SearchPreferences()

    raw_text = target.read_text(encoding="utf-8").strip()
    if not raw_text:
        return SearchPreferences()

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in preferences file '{target}': {exc}") from exc

    if not isinstance(data, dict) or not data:
        return SearchPreferences()

    prefs, _ = validate_preferences_dict(data)
    return prefs


def save_preferences(
    prefs: SearchPreferences,
    path: str | Path | None = None,
) -> Path:
    """Persist validated SearchPreferences as formatted UTF-8 JSON."""
    target = Path(path) if path is not None else DEFAULT_PREFERENCES_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    normalized, _ = validate_preferences_dict(prefs.to_dict())
    target.write_text(
        json.dumps(normalized.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target


def reset_preferences(path: str | Path | None = None) -> SearchPreferences:
    """Delete preferences file so the system cleanly returns to Resume-Only Mode."""
    target = Path(path) if path is not None else DEFAULT_PREFERENCES_PATH
    if target.exists():
        target.unlink()
    return SearchPreferences()
