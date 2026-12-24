from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pandas as pd

from heatmap.route_store import RouteStore
from heatmap.sources import garmin
from heatmap.sources import strava_export

if TYPE_CHECKING:
    from heatmap.config import Config

log = logging.getLogger(__name__)


def _dedup_key(day: pd.Timestamp, lat: float, lon: float, dist_bucket: int) -> str:
    return f"{day.date()}_{round(lat, 3)}_{round(lon, 3)}_{dist_bucket}"


# Strava's "Activity Type" is sometimes less specific than Garmin's —
# e.g. trail runs get tagged as plain "Run" in Strava but "TrailRun" on
# Garmin. When dedup matches, we promote Strava's type to the Garmin
# value if it falls in this set.
_TYPE_PROMOTIONS: dict[tuple[str, str], str] = {
    ("Run", "Trail Run"): "Trail Run",
    ("Ride", "Mountain Bike Ride"): "Mountain Bike Ride",
    ("Ride", "Gravel Ride"): "Gravel Ride",
}


def _merge(df_strava: pd.DataFrame, df_garmin: pd.DataFrame) -> pd.DataFrame:
    """Concat strava + Garmin. Drop Garmin rows whose activity is
    already in strava_export.

    Match key: (day, start_lat, start_lon, distance_bucket).
    - coords rounded to 3 dp (~100 m grid)
    - distance bucketed to 100 m, with ±1 bucket tolerance for boundary
      cases where two platforms report distances straddling a bucket edge
    - ±1 day tolerance — Strava's date is UTC, Garmin' is local with
      unknown TZ, so runs near midnight UTC fall on different days

    Within-source duplicates are preserved (running the same route every
    day in Strava is 365 distinct activities, not one).

    Type promotion: when a Strava row matches an Garmin row, and the
    Garmin type is more specific (per `_TYPE_PROMOTIONS`), the Strava
    row's type is updated. This catches the common case where Strava
    silently classifies trail runs as plain Run.
    """
    if df_garmin.empty:
        return df_strava.reset_index(drop=True)

    df_strava = df_strava.reset_index(drop=True).copy()

    # Build dedup-key → strava row index, so we can both drop matching
    # Garmin rows AND propagate Garmin types back onto strava rows.
    strava_key_to_idx: dict[str, int] = {}
    for i, r in enumerate(df_strava.itertuples(index=False)):
        if pd.isna(r.start_lat) or pd.isna(r.distance_m):
            continue
        day = r.date.floor("D")
        bucket = round(r.distance_m / 100)
        # Pre-expand by ±2 buckets (~±200 m) — same activity often differs by
        # >100 m between platforms (different start/stop/pause trimming).
        for b_off in (-2, -1, 0, 1, 2):
            strava_key_to_idx.setdefault(_dedup_key(day, r.start_lat, r.start_lon, bucket + b_off), i)

    keep_mask: list[bool] = []
    promotions = 0
    for r in df_garmin.itertuples(index=False):
        if pd.isna(r.start_lat) or pd.isna(r.distance_m):
            keep_mask.append(True)
            continue
        base = r.date.floor("D")
        bucket = round(r.distance_m / 100)
        matched_idx: int | None = None
        for d_off in (-1, 0, 1):
            k = _dedup_key(base + pd.Timedelta(days=d_off), r.start_lat, r.start_lon, bucket)
            if k in strava_key_to_idx:
                matched_idx = strava_key_to_idx[k]
                break
        if matched_idx is None:
            keep_mask.append(True)
            continue

        # Promote the strava row's type if Garmin has a finer label.
        cur = df_strava.at[matched_idx, "type"]
        promoted = _TYPE_PROMOTIONS.get((cur, r.type))
        if promoted and promoted != cur:
            df_strava.at[matched_idx, "type"] = promoted
            promotions += 1
        keep_mask.append(False)

    n_drop = sum(1 for k in keep_mask if not k)
    if n_drop:
        log.info("Dedup: dropped %d Garmin duplicates (already in strava_export)", n_drop)
    if promotions:
        log.info("Type promotion: %d strava rows updated from Garmin type", promotions)
    return pd.concat([df_strava, df_garmin[keep_mask]], ignore_index=True)


def load_all(config: Config) -> pd.DataFrame:
    """Load + merge + dedup + GPS-filter both sources. No activity-type filter."""
    store = RouteStore(config.route_dir())
    strava_dir = config.resolved_activities_dir()
    log.info("Source: strava_export at %s", strava_dir)
    try:
        df_strava = strava_export.load(strava_dir, store, excluded_ids=config.all_excluded_strava_ids())
    except Exception:
        log.exception("Could not read the Strava export. Continuing without it")
        df_strava = strava_export._empty()

    df_garmin = garmin.load(
        config.resolved_garmin_cache_dir(),
        store,
        config.all_excluded_garmin_ids(),
        strava_export.start_times(config),
    )

    df = _merge(df_strava, df_garmin)
    # Routes too short to map were already left out when they were stored, unless
    # the user included them, so only activities without a start remain here.
    df = df[df["start_lat"].notna()].copy()
    log.info("With GPS: %d", len(df))
    return df


def filter_for_profile(df_all: pd.DataFrame, activity_types: list[str]) -> pd.DataFrame:
    """The activities of one profile. An empty type list means all of them."""
    runs = (df_all if not activity_types else df_all[df_all["type"].isin(activity_types)]).copy()
    log.info("Matching activities: %d", len(runs))
    return runs
