"""Turns the Home Assistant app's settings into environment + Config.

The Supervisor writes the Configuration tab to /data/options.json each time
the app starts.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import zipfile
from pathlib import Path

from heatmap import layer_panel
from heatmap.config import ActivityType
from heatmap.config import Config
from heatmap.config import DATA_ROOT

log = logging.getLogger(__name__)

OPTIONS_PATH = DATA_ROOT / "options.json"
SHARE_DIR = Path(os.environ.get("HEATMAP_SHARE_DIR") or "/share/running-heatmap")
STRAVA_DIR = DATA_ROOT / "strava_export"

_TRACK_SUFFIXES = (".fit", ".fit.gz", ".gpx", ".gpx.gz", ".tcx", ".tcx.gz")

_RIDES = [ActivityType.RIDE, ActivityType.MOUNTAIN_BIKE_RIDE, ActivityType.GRAVEL_RIDE]


def load_options() -> dict:
    try:
        return json.loads(OPTIONS_PATH.read_text())
    except FileNotFoundError:
        return {}


def apply_environment(options: dict) -> None:
    """Expose secrets the way the upstream code expects them."""
    key = (options.get("intervals_icu_api_key") or "").strip()
    if key:
        os.environ["INTERVALS_ICU_API_KEY"] = key
        # "0" means "the athlete this API key belongs to".
        os.environ["INTERVALS_ICU_ATHLETE_ID"] = (options.get("intervals_icu_athlete_id") or "").strip() or "0"
    stadia = (options.get("stadia_api_key") or "").strip()
    if stadia:
        os.environ["STADIA_API_KEY"] = stadia


def build_config(options: dict) -> Config:
    profiles = {
        "all": [ActivityType.RUN, ActivityType.TRAIL_RUN, ActivityType.HIKE],
        "runs": [ActivityType.RUN],
        "trail_runs": [ActivityType.TRAIL_RUN],
        "hikes": [ActivityType.HIKE],
    }
    route_types = list(layer_panel.ROUTE_TYPES[:3])
    if options.get("include_walks"):
        profiles["all"].append(ActivityType.WALK)
        profiles["walks"] = [ActivityType.WALK]
        route_types.append(("Walk", "Walks", "#f472b6"))
    if options.get("include_rides"):
        profiles["all"].extend(_RIDES)
        profiles["rides"] = list(_RIDES)
        route_types += [
            ("Ride", "Rides", "#facc15"),
            ("Mountain Bike Ride", "Mountain bike", "#a78bfa"),
            ("Gravel Ride", "Gravel rides", "#f87171"),
        ]
    layer_panel.ROUTE_TYPES[:] = route_types

    return Config(
        activities_dir=str(STRAVA_DIR),
        activity_type_profiles=profiles,
        import_months=options.get("import_months") or "",
        import_from=options.get("import_from") or "",
        max_zoom=int(options.get("max_detail") or 15),
    )


def import_strava_zip() -> None:
    """Unpack the newest Strava export ZIP from the share folder, once."""
    if not SHARE_DIR.is_dir():
        return
    zips = sorted(SHARE_DIR.glob("*.zip"), key=lambda p: p.stat().st_mtime)
    if not zips:
        return
    src = zips[-1]
    stamp = f"{src.name}:{src.stat().st_size}:{src.stat().st_mtime_ns}"
    stamp_path = DATA_ROOT / "strava_import.txt"
    if stamp_path.exists() and stamp_path.read_text() == stamp:
        return

    log.info("Importing Strava export %s", src.name)
    staging = DATA_ROOT / "strava_export.new"
    shutil.rmtree(staging, ignore_errors=True)
    (staging / "activities").mkdir(parents=True)
    try:
        with zipfile.ZipFile(src) as zf:
            names = zf.namelist()
            csv_name = min((n for n in names if n.split("/")[-1] == "activities.csv"), key=len, default=None)
            if csv_name is None:
                log.warning("%s has no activities.csv, so it isn't a Strava export. Skipping it.", src.name)
                return
            prefix = csv_name[: -len("activities.csv")]
            for name in names:
                wanted = name.startswith(f"{prefix}activities/") and name.lower().endswith(_TRACK_SUFFIXES)
                if name != csv_name and not wanted:
                    continue
                # Only the bare file name is used, so nothing can land elsewhere.
                target = staging / "activities.csv" if name == csv_name else staging / "activities" / Path(name).name
                with zf.open(name) as fin, target.open("wb") as fout:
                    shutil.copyfileobj(fin, fout)
    except zipfile.BadZipFile:
        log.warning("%s isn't a complete ZIP file. Copy it again. Skipping it for now.", src.name)
        return
    else:
        shutil.rmtree(STRAVA_DIR, ignore_errors=True)
        staging.rename(STRAVA_DIR)
        stamp_path.write_text(stamp)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
