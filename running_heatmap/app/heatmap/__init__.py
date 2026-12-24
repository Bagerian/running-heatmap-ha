from __future__ import annotations

import json
import logging
import math as _math
import os
import shutil
import warnings
from hashlib import sha256
from pathlib import Path

import pandas as pd

from heatmap.activities import filter_for_profile
from heatmap.activities import load_all
from heatmap.config import Config
from heatmap.render import build_and_save
from heatmap.route_store import RouteStore
from heatmap.routes import save_routes
from heatmap.sources import garmin
from heatmap.sources import strava_export
from heatmap.stats_panel import load_stats_panel_data
from heatmap.stats_panel import save_stats_panel_data
from heatmap.stats_panel import stats_panel_data_from_tracks
from heatmap.tiles import build_pyramid
from heatmap.tiles import load_pyramid_metadata
from heatmap.tiles import lonlat_to_global_px
from heatmap.tiles import TILE_SIZE
from heatmap.tracks import load_tracks
from heatmap.tracks import Track

warnings.filterwarnings("ignore")

log = logging.getLogger(__name__)

__all__ = ["Config", "configure_logging", "run", "sync_garmin"]


def sync_garmin(config: Config) -> int:
    """Download new Garmin activities. Does nothing without an API key."""
    api_key = os.environ.get("GARMIN_API_KEY")
    if not api_key:
        log.info("No Garmin API key set, skipping Garmin")
        return 0
    return garmin.sync(
        config.resolved_garmin_cache_dir(), RouteStore(config.route_dir()), api_key, strava_export.start_times(config)
    )


def configure_logging(level: int = logging.INFO) -> None:
    """Initialise root logger formatting. Idempotent."""
    root = logging.getLogger()
    if root.handlers:
        return
    logging.basicConfig(level=level, format="%(levelname)-7s %(name)s: %(message)s")


def _union_min_zoom_from_df(df_all: object, config: Config) -> int | None:
    """Compute auto-min-zoom from the union bbox of all activities' start points.

    Cheap proxy for the per-profile painter heuristic, but yields the same
    answer for the widest-spread profile (which would be `runs` in a typical
    setup). Used so every profile builds down to the same bottom zoom.

    Returns None if `config.min_zoom` is set (user override wins).
    """
    if config.min_zoom is not None:
        return config.min_zoom
    if not isinstance(df_all, pd.DataFrame) or df_all.empty:
        return None

    lat = df_all["start_lat"].dropna()
    lon = df_all["start_lon"].dropna()
    if lat.empty or lon.empty:
        return None

    z_max = config.max_zoom
    x_lo, y_hi = lonlat_to_global_px(float(lat.max()), float(lon.min()), z_max)
    x_hi, y_lo = lonlat_to_global_px(float(lat.min()), float(lon.max()), z_max)
    span_px = max(abs(x_hi - x_lo), abs(y_hi - y_lo))
    target_px = config.min_zoom_target_px

    if span_px <= target_px or span_px <= TILE_SIZE:
        return z_max
    return max(0, _math.ceil(z_max - _math.log2(span_px / target_px)))


def _profile_type_values(types: list[str]) -> set[str]:
    return {str(getattr(t, "value", t)) for t in types}


_FINGERPRINT_CONFIG_FIELDS = (
    "min_zoom",
    "max_zoom",
    "min_zoom_target_px",
    "blur_sigma_px",
    "recency_gamma",
)


def _file_fingerprint(path: object) -> dict[str, object]:
    p = os.fspath(path)
    st = os.stat(p)
    return {"path": p, "size": st.st_size, "mtime_ns": st.st_mtime_ns}


def _profile_input_fingerprint(
    profile: str,
    types: list[str],
    runs: pd.DataFrame,
    config: Config,
    forced_min_zoom: int | None,
) -> str:
    payload = {
        "version": 6,
        "profile": profile,
        "types": sorted(_profile_type_values(types)),
        "forced_min_zoom": forced_min_zoom,
        "config": {field: getattr(config, field) for field in _FINGERPRINT_CONFIG_FIELDS},
        "activities": [
            {
                "activity_id": str(row.activity_id),
                "date": row.date.isoformat(),
                "type": str(row.type),
                "distance_m": row.distance_m,
                "moving_time_s": row.moving_time_s,
                "elevation_gain_m": row.elevation_gain_m,
                "file": _file_fingerprint(row.file_path),
            }
            for row in runs.sort_values("activity_id").itertuples(index=False)
        ],
    }
    data = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode()
    return sha256(data).hexdigest()


def _load_cached_profile(
    output_dir: object,
    profile: str,
    expected_fingerprint: str,
) -> tuple[object, object] | None:
    try:
        pyramid = load_pyramid_metadata(output_dir / "tiles" / profile)
    except FileNotFoundError:
        return None
    if pyramid.input_fingerprint != expected_fingerprint:
        return None
    return pyramid, load_stats_panel_data(output_dir, profile)


def _build_profile(
    profile: str,
    tracks: list[Track],
    output_dir: object,
    config: Config,
    forced_min_zoom: int | None,
    input_fingerprint: str | None,
) -> tuple[str, object, object]:
    """Build one profile's tile pyramid + stats."""
    pyramid = build_pyramid(
        tracks,
        output_dir,
        config,
        profile=profile,
        force_min_zoom=forced_min_zoom,
        input_fingerprint=input_fingerprint,
    )
    stats_data = stats_panel_data_from_tracks(tracks)
    save_stats_panel_data(stats_data, output_dir, profile=profile)
    return profile, pyramid, stats_data


def run(config: Config) -> str:
    """Full pipeline: import → load → tile pyramids → page.

    Returns the path to the saved HTML file.
    """
    configure_logging()
    profiles = config.resolved_profiles()

    sync_garmin(config)
    df_all = load_all(config)
    if df_all.empty:
        msg = "No activities loaded — check sources."
        raise ValueError(msg)

    # Union min_zoom across all profiles: the lowest zoom any profile would
    # auto-pick if built alone. Forces every profile down to that depth so
    # the smaller-bbox profiles (e.g. trail runs) don't appear pixelated /
    # shrunk when the user zooms out below their natural min.
    forced_min_zoom = _union_min_zoom_from_df(df_all, config)

    out_dir = config.output_dir()
    results: dict[str, tuple[object, object]] = {}
    runs_by_profile: dict[str, pd.DataFrame] = {}
    fingerprints_by_profile: dict[str, str] = {}

    # Phase 1 (sequential): filter + fingerprint per profile. This is cheap
    # enough to run every time and lets unchanged profiles skip track parsing.
    for profile, types in profiles.items():
        log.info("==== profile %r (types=%s) ====", profile, types)
        runs = filter_for_profile(df_all, types)
        if runs.empty:
            log.warning("profile %r: no activities, skipping", profile)
            continue

        fingerprint = _profile_input_fingerprint(profile, types, runs, config, forced_min_zoom)
        cached = _load_cached_profile(out_dir, profile, fingerprint)
        if cached is not None:
            results[profile] = cached
            log.info("profile %r: input unchanged, reusing cached tile pyramid", profile)
            continue

        fingerprints_by_profile[profile] = fingerprint
        runs_by_profile[profile] = runs

    if not runs_by_profile and not results:
        msg = "No profile produced activities — check filters."
        raise ValueError(msg)

    default_profile = next(iter(profiles))

    def load_profile(profile: str) -> list[Track]:
        tracks = load_tracks(runs_by_profile[profile])
        if not tracks:
            log.warning("profile %r: no tracks, skipping", profile)
            return []
        if profile == default_profile:
            save_routes(tracks, out_dir, input_fingerprint=fingerprints_by_profile[profile])
        return tracks

    # Phase 2: one profile at a time, so memory use stays low.
    for profile in runs_by_profile:
        tracks = load_profile(profile)
        if tracks:
            _, pyr, stats_data = _build_profile(
                profile, tracks, out_dir, config, forced_min_zoom, fingerprints_by_profile[profile]
            )
            results[profile] = (pyr, stats_data)

    # Keep the configured order for the activity buttons.
    pyramid_by_profile: dict[str, object] = {}
    stats_by_profile: dict[str, object] = {}
    for profile in profiles:
        if profile in results:
            pyramid_by_profile[profile], stats_by_profile[profile] = results[profile]

    if not pyramid_by_profile:
        msg = "No profile produced tiles — check filters."
        raise ValueError(msg)

    _remove_unused_profiles(out_dir, set(pyramid_by_profile))
    return build_and_save(pyramid_by_profile, config, stats_by_profile=stats_by_profile)


def _remove_unused_profiles(out_dir: Path, keep: set[str]) -> None:
    """Delete map images of activity types that have no activities any more."""
    tiles = out_dir / "tiles"
    for folder in tiles.iterdir() if tiles.is_dir() else []:
        if folder.is_dir() and folder.name not in keep:
            log.info("Removing map images of %r, which has no activities now", folder.name)
            shutil.rmtree(folder, ignore_errors=True)
    for path in out_dir.glob("_activities_*.json"):
        if path.stem.removeprefix("_activities_") not in keep:
            path.unlink(missing_ok=True)
