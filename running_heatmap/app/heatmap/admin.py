"""Backend of the Activities page: list, exclude and re-download."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from heatmap.sources import garmin
from heatmap.sources import strava_export
from heatmap.sources.strava_csv import read_activities
from heatmap.tracks import track_cache_file

if TYPE_CHECKING:
    from heatmap.config import Config

log = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Overrides file (read/write)
# --------------------------------------------------------------------------- #


def _load_overrides(path: Path) -> dict:
    if not path.exists():
        return {"excluded_strava_ids": [], "excluded_garmin_ids": []}
    raw = json.loads(path.read_text())
    return {
        "excluded_strava_ids": list(raw.get("excluded_strava_ids", [])),
        "excluded_garmin_ids": list(raw.get("excluded_garmin_ids", [])),
    }


def _save_overrides(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True))


# --------------------------------------------------------------------------- #
# Activity listing
# --------------------------------------------------------------------------- #


def _strava_rows(strava_dir: Path) -> list[dict]:
    if not (strava_dir / "activities.csv").exists():
        return []
    try:
        df = read_activities(strava_dir)
    except Exception:
        log.exception("Could not read the Strava export")
        return []
    gps = _gps_cache(strava_dir / "_gps_cache.json")
    rows = []
    for _, r in df.iterrows():
        fn = str(r["Filename"])
        rows.append(
            {
                "source": "strava",
                "id": str(r["Activity ID"]),
                "date": r["Activity Date"].isoformat(),
                "name": (str(r.get("Activity Name")) if pd.notna(r.get("Activity Name")) else ""),
                "type": str(r["Activity Type"]),
                "distance_m": _opt_float(r.get("Distance")),
                "moving_time_s": _opt_float(r.get("Moving Time")),
                "elevation_gain_m": _opt_float(r.get("Elevation Gain")),
                "has_file": (strava_dir / fn).exists(),
                "gps": gps.get(fn),
            }
        )
    return rows


def _garmin_rows(cache_dir: Path, strava_starts: pd.Series | None) -> list[dict]:
    gps = _gps_cache(cache_dir / "_gps_cache.json")
    rows = []
    for e in garmin.read_index(cache_dir):
        if garmin.in_strava(e, strava_starts):
            continue  # listed once, as the Strava one
        path = garmin.track_file(cache_dir, e)
        rows.append(
            {
                "source": "garmin",
                "id": e["id"],
                "date": e["start_local"],
                "name": e["name"],
                "type": e["type"],
                "distance_m": _opt_float(e["distance"]),
                "moving_time_s": _opt_float(e["moving_time"]),
                "elevation_gain_m": _opt_float(e["elevation_gain"]),
                "has_file": path is not None and path.exists(),
                "gps": gps.get(f"garmin-{e['id']}"),
            }
        )
    return rows


def _opt_float(v: object) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return None if f != f else f  # nan check


def _gps_cache(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _add_reasons(rows: list[dict], config: Config) -> None:
    """Set r["reason"]: empty when on the map, else why it isn't."""
    types = {str(getattr(t, "value", t)) for t in next(iter(config.resolved_profiles().values()))}
    for r in rows:
        start = r.pop("gps", None)
        if r["excluded"]:
            reason = "Excluded by you"
        elif not r["has_file"]:
            reason = "No file"
        elif types and r["type"] not in types:
            reason = f"{r['type'] or 'Unknown'}: type not shown"
        elif start is None:
            reason = "Not processed yet"
        elif start[0] is None or start[2] < config.gps_spread_min_m:
            reason = "No GPS (indoor)"
        else:
            reason = ""
        r["reason"] = reason


def list_activities(config: Config) -> list[dict]:
    """Return every activity across both sources with current exclude state.

    The `excluded` flag reflects the merged Config + overrides-file state.
    Toggling in the UI only writes the file, so a row excluded by Config but
    not the file stays excluded after an "include" click — rare and obvious.
    """
    excl_s = set(config.all_excluded_strava_ids())
    excl_g = set(config.all_excluded_garmin_ids())

    rows = _strava_rows(config.resolved_activities_dir())
    rows += _garmin_rows(config.resolved_garmin_cache_dir(), strava_export.start_times(config))
    for r in rows:
        r["excluded"] = (
            r["id"] in excl_s if r["source"] == "strava" else r["id"] in excl_g
        )
    _add_reasons(rows, config)
    rows.sort(key=lambda r: r["date"], reverse=True)
    return rows


# --------------------------------------------------------------------------- #
# Mutations
# --------------------------------------------------------------------------- #


def set_excluded(config: Config, source: str, ids: list[str], excluded: bool) -> dict:
    """Add or remove activity ids from the per-source excluded set."""
    if source not in ("strava", "garmin"):
        msg = f"unknown source: {source}"
        raise ValueError(msg)
    key = "excluded_strava_ids" if source == "strava" else "excluded_garmin_ids"

    overrides = _load_overrides(config.overrides_path())
    current = set(overrides[key])
    if excluded:
        current.update(ids)
    else:
        current.difference_update(ids)
    overrides[key] = sorted(current)
    _save_overrides(config.overrides_path(), overrides)
    return overrides


# --------------------------------------------------------------------------- #
# Download again (Garmin only)
# --------------------------------------------------------------------------- #


def reimport_garmin(config: Config, activity_id: str) -> dict:
    """Drop one activity's stored file and download it again."""
    api_key = os.environ.get("GARMIN_API_KEY")
    if not api_key:
        return {"ok": False, "error": "No Garmin API key is set in the Configuration tab."}
    cache_dir = config.resolved_garmin_cache_dir()
    garmin.forget_file(cache_dir, activity_id)
    for suffix in (".fit", ".gpx", ".tcx"):
        track_cache_file(config.track_cache_path(), f"{activity_id}{suffix}").unlink(missing_ok=True)
    with patched_env("HEATMAP_FULL_SYNC", "1"):
        n = garmin.sync(cache_dir, api_key, strava_export.start_times(config))
    return {"ok": True, "downloaded": n}


@contextmanager
def patched_env(name: str, value: str) -> Iterator[None]:
    old = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if old is None:
            del os.environ[name]
        else:
            os.environ[name] = old
