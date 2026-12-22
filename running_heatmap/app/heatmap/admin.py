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

from heatmap.config import LOCAL_ZONE
from heatmap.config import DATA_ROOT
from heatmap.route_store import DELETED
from heatmap.route_store import NO_GPS
from heatmap.route_store import SHORT
from heatmap.route_store import OK
from heatmap.route_store import RouteStore
from heatmap.sources import garmin
from heatmap.sources import strava_export
from heatmap.sources.strava_csv import read_activities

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


def _strava_rows(strava_dir: Path, store: RouteStore) -> list[dict]:
    if not (strava_dir / "activities.csv").exists():
        return []
    try:
        df = read_activities(strava_dir)
    except Exception:
        log.exception("Could not read the Strava export")
        return []
    rows = []
    for _, r in df.iterrows():
        fn = str(r["Filename"])
        rows.append(
            {
                "source": "strava",
                "id": str(r["Activity ID"]),
                "date": r["Activity Date"].tz_localize("UTC").tz_convert(LOCAL_ZONE).tz_localize(None).isoformat(),
                "route": strava_export.route_name(fn),
                "name": (str(r.get("Activity Name")) if pd.notna(r.get("Activity Name")) else ""),
                "type": str(r["Activity Type"]),
                "distance_m": _opt_float(r.get("Distance")),
                "moving_time_s": _opt_float(r.get("Moving Time")),
                "elevation_gain_m": _opt_float(r.get("Elevation Gain")),
                "temp_watch": _opt_float(r.get("Watch Temperature")),
                "temp_weather": _opt_float(r.get("Weather Temperature")),
                "has_file": (strava_dir / fn).exists(),
                "state": store.state(strava_export.route_name(fn)),
            }
        )
    return rows


def _garmin_rows(cache_dir: Path, store: RouteStore, strava_starts: pd.Series | None) -> list[dict]:
    rows = []
    for e in garmin.read_index(cache_dir):
        # Activities in both are listed once, as the Strava one.
        if e.get("skip") or garmin.in_strava(e, strava_starts):
            continue
        rows.append(
            {
                "source": "garmin",
                "id": e["id"],
                "date": e["start_local"].replace(" ", "T"),
                "route": garmin.route_name(e["id"]),
                "name": e["name"],
                "type": e["type"],
                "distance_m": _opt_float(e["distance"]),
                "moving_time_s": _opt_float(e["moving_time"]),
                "elevation_gain_m": _opt_float(e["elevation_gain"]),
                "has_file": any((cache_dir / "activities").glob(f"{e['id']}.*")),
                "state": store.state(garmin.route_name(e["id"])),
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


def _add_reasons(rows: list[dict], config: Config) -> None:
    """Set r["reason"]: empty when on the map, else why it isn't."""
    types = {str(getattr(t, "value", t)) for t in next(iter(config.resolved_profiles().values()))}
    for r in rows:
        state, has_file = r.pop("state"), r.pop("has_file")
        if r["excluded"]:
            reason = "Excluded by you"
        elif types and r["type"] not in types:
            reason = f"{r['type'] or 'Unknown'}: type not shown"
        elif state == OK:
            reason = ""
        else:
            reason = "File could not be read" if has_file else "No file"
        r["reason"] = reason


def count_without_gps(config: Config) -> int:
    """How many activities are left out because they have no route."""
    store = RouteStore(config.route_dir())
    names = {n for n in store.names() if store.state(n) == NO_GPS}
    names |= {garmin.route_name(e["id"]) for e in garmin.read_index(config.resolved_garmin_cache_dir()) if e.get("skip")}
    return len(names)


def list_activities(config: Config) -> list[dict]:
    """Return every activity with GPS, from both sources, and its exclude state.

    The `excluded` flag reflects the merged Config + overrides-file state.
    Toggling in the UI only writes the file, so a row excluded by Config but
    not the file stays excluded after an "include" click — rare and obvious.
    """
    excl_s = set(config.all_excluded_strava_ids())
    excl_g = set(config.all_excluded_garmin_ids())

    store = RouteStore(config.route_dir())
    rows = _strava_rows(config.resolved_activities_dir(), store)
    rows += _garmin_rows(config.resolved_garmin_cache_dir(), store, strava_export.start_times(config))
    rows = [r for r in rows if r["state"] not in (NO_GPS, SHORT, DELETED)]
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
# Delete and restore
# --------------------------------------------------------------------------- #

# Written when a Strava export has been read; without it the next update reads
# the export again, which brings restored activities back.
STRAVA_STAMP = DATA_ROOT / "strava_import.txt"


def delete_activity(config: Config, source: str, activity_id: str) -> dict:
    """Remove an activity for good. It is not imported again unless restored."""
    store = RouteStore(config.route_dir())
    row = next((r for r in list_activities(config) if r["source"] == source and r["id"] == activity_id), None)
    if row is None:
        return {"ok": False, "error": "That activity wasn't found. Reload the page and try again."}
    if source == "garmin":
        cache_dir = config.resolved_garmin_cache_dir()
        garmin.forget(cache_dir, store, activity_id)
        for path in (cache_dir / "activities").glob(f"{activity_id}.*"):
            path.unlink(missing_ok=True)
    info = {"source": source, "id": activity_id, "date": row["date"], "name": row["name"], "type": row["type"]}
    store.delete(row["route"], info)
    store.save()
    set_excluded(config, source, [activity_id], excluded=False)
    return {"ok": True}


def deleted_activities(config: Config) -> list[dict]:
    return sorted(RouteStore(config.route_dir()).deleted().values(), key=lambda d: d["date"], reverse=True)


def include_short(config: Config, routes: list[str]) -> dict:
    """Put routes that were left out for being too short on the map."""
    store = RouteStore(config.route_dir())
    done = sum(store.include(name) for name in routes)
    store.save()
    return {"ok": True, "included": done}


def restore_activity(config: Config, source: str, activity_id: str) -> dict:
    """Undo a delete. The activity is imported again at the next update."""
    store = RouteStore(config.route_dir())
    name = next((n for n, d in store.deleted().items() if d["source"] == source and d["id"] == activity_id), None)
    if name is None:
        return {"ok": False, "error": "That activity isn't deleted."}
    store.forget(name)
    store.save()
    if source == "strava":
        STRAVA_STAMP.unlink(missing_ok=True)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# Download again (Garmin only)
# --------------------------------------------------------------------------- #


def reimport_garmin(config: Config, activity_id: str) -> dict:
    """Drop one activity's stored file and download it again."""
    api_key = os.environ.get("GARMIN_API_KEY")
    if not api_key:
        return {"ok": False, "error": "No Garmin API key is set in the Configuration tab."}
    cache_dir = config.resolved_garmin_cache_dir()
    store = RouteStore(config.route_dir())
    garmin.forget(cache_dir, store, activity_id)
    with patched_env("HEATMAP_FULL_SYNC", "1"):
        n = garmin.sync(cache_dir, store, api_key, strava_export.start_times(config))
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
