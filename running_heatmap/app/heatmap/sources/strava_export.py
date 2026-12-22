"""Strava export source.

Reads `activities.csv` + track files from a user's Strava bulk export.
Returns the canonical DataFrame defined in `heatmap.sources`.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pandas as pd

from heatmap.route_store import DELETED
from heatmap.route_store import OK
from heatmap.route_store import SHORT
from heatmap.route_store import RouteStore
from heatmap.sources import CANONICAL_COLS
from heatmap.sources.strava_csv import read_activities

if TYPE_CHECKING:
    from pathlib import Path

    from heatmap.config import Config

log = logging.getLogger(__name__)


def route_name(filename: str) -> str:
    """Name in the route store for a file listed in activities.csv."""
    return "s-" + filename.rsplit("/", 1)[-1]


def _empty() -> pd.DataFrame:
    """Empty canonical frame with typed columns so concat with Garmin
    data preserves dtypes.
    """
    return pd.DataFrame(
        {
            "activity_id": pd.Series(dtype="object"),
            "strava_id": pd.Series(dtype="object"),
            "date": pd.Series(dtype="datetime64[ns]"),
            "type": pd.Series(dtype="object"),
            "name": pd.Series(dtype="object"),
            "distance_m": pd.Series(dtype="float64"),
            "moving_time_s": pd.Series(dtype="float64"),
            "elevation_gain_m": pd.Series(dtype="float64"),
            "file_path": pd.Series(dtype="object"),
            "start_lat": pd.Series(dtype="float64"),
            "start_lon": pd.Series(dtype="float64"),
            "gps_spread_m": pd.Series(dtype="float64"),
        }
    )


def start_times(config: Config) -> pd.Series | None:
    """Start times of activities with GPS in the export, to spot the same ones
    from Garmin. Deleted and too-short ones count too, so their Garmin copy stays out as well.
    None when there is no readable export.
    """
    strava_dir = config.resolved_activities_dir()
    if not (strava_dir / "activities.csv").exists():
        return None
    try:
        df = read_activities(strava_dir)
        store = RouteStore(config.route_dir())
        return df.loc[[store.state(route_name(f)) in (OK, SHORT, DELETED) for f in df["Filename"]], "Activity Date"]
    except Exception as err:  # noqa: BLE001
        log.warning("Strava export not readable: %s", err)
        return None


def load(strava_dir: Path, store: RouteStore, excluded_ids: list[str] | None = None) -> pd.DataFrame:
    """Load all Strava activities with a track file into the canonical schema.

    `excluded_ids` drops the matching activities (by Strava Activity ID, as a
    string) before any further processing. Use when an activity's GPS is
    broken in Strava but corrected on another source.

    Returns an empty (but correctly-typed) frame when `activities.csv` is
    absent — supports Garmin-only setups with no Strava export at all.
    """
    csv_path = strava_dir / "activities.csv"
    if not csv_path.exists():
        log.info("No Strava export at %s — skipping (Garmin only)", strava_dir)
        return _empty()
    raw = read_activities(strava_dir)
    if raw.empty:
        return _empty()
    if excluded_ids:
        before = len(raw)
        raw = raw[~raw["Activity ID"].astype(str).isin(excluded_ids)].copy()
        log.info("Strava: excluded %d activities by id (%d → %d)", before - len(raw), before, len(raw))

    out = pd.DataFrame()
    out["strava_id"] = raw["Activity ID"].astype(str)
    out["activity_id"] = "strava-" + out["strava_id"]
    out["date"] = raw["Activity Date"]
    out["type"] = raw["Activity Type"]
    out["name"] = raw["Activity Name"].fillna("")
    out["distance_m"] = raw["Distance"]
    out["moving_time_s"] = raw["Moving Time"]
    out["elevation_gain_m"] = raw["Elevation Gain"]
    names = [route_name(f) for f in raw["Filename"]]
    has_gps = [store.state(n) == OK for n in names]
    out, names = out[has_gps].copy(), [n for n, ok in zip(names, has_gps, strict=True) if ok]
    out["file_path"] = [store.path(n) for n in names]
    for i, col in enumerate(("start_lat", "start_lon", "gps_spread_m")):
        out[col] = [store.start(n)[i] for n in names]
    log.info("Strava export: %d of %d activities have GPS", len(out), len(raw))
    return out[CANONICAL_COLS]
