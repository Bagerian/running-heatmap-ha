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
from heatmap.sources.strava_csv import read_activities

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


def _newest_export() -> tuple[Path, str] | None:
    """Newest ZIP or unpacked export in the share folder, with a stamp that
    changes when the file does."""
    if not SHARE_DIR.is_dir():
        return None
    # Some browsers unpack downloads by themselves, so folders count as well.
    found = [*SHARE_DIR.glob("*.zip"), *SHARE_DIR.glob("activities.csv"), *SHARE_DIR.glob("*/activities.csv")]
    if not found:
        return None
    src = max(found, key=lambda p: p.stat().st_mtime)
    return src, f"{src.name}:{src.stat().st_size}:{src.stat().st_mtime_ns}"


def _set_note(text: str) -> None:
    """Shown at the top of the Activities page."""
    log.info("%s", text)
    (DATA_ROOT / "strava_note.txt").write_text(text)


def strava_note() -> str:
    try:
        return (DATA_ROOT / "strava_note.txt").read_text()
    except OSError:
        return ""


def import_strava_export() -> None:
    """Take over the newest Strava export from the share folder, once."""
    newest = _newest_export()
    if newest is None:
        return
    src, stamp = newest
    stamp_path = DATA_ROOT / "strava_import.txt"
    if not (stamp_path.exists() and stamp_path.read_text() == stamp and (STRAVA_DIR / "activities.csv").exists()):
        log.info("Importing Strava export %s", src.name)
        staging = DATA_ROOT / "strava_export.new"
        shutil.rmtree(staging, ignore_errors=True)
        (staging / "activities").mkdir(parents=True)
        try:
            problem = _unzip(src, staging) if src.suffix.lower() == ".zip" else _copy_folder(src.parent, staging)
            if problem:
                _set_note(problem)
                return
            shutil.rmtree(STRAVA_DIR, ignore_errors=True)
            staging.rename(STRAVA_DIR)
            stamp_path.write_text(stamp)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    try:
        n = len(read_activities(STRAVA_DIR))
    except Exception as err:
        log.exception("Could not read the Strava export")
        _set_note(f"The Strava export {src.name} could not be read: {err}")
        return
    _set_note(f"Strava export {src.name}: {n} activities with a file found. The ones in your chosen months are below.")


def _unzip(src: Path, dest: Path) -> str | None:
    """Unpack the parts the app uses. Returns a problem to report, if any."""
    try:
        with zipfile.ZipFile(src) as zf:
            names = zf.namelist()
            csv_name = min((n for n in names if n.split("/")[-1] == "activities.csv"), key=len, default=None)
            if csv_name is None:
                return f"{src.name} has no activities.csv in it, so it isn't a full Strava export."
            prefix = csv_name[: -len("activities.csv")]
            for name in names:
                wanted = name.startswith(f"{prefix}activities/") and name.lower().endswith(_TRACK_SUFFIXES)
                if name != csv_name and not wanted:
                    continue
                # Only the bare file name is used, so nothing can land elsewhere.
                target = dest / "activities.csv" if name == csv_name else dest / "activities" / Path(name).name
                with zf.open(name) as fin, target.open("wb") as fout:
                    shutil.copyfileobj(fin, fout)
    except zipfile.BadZipFile:
        return f"{src.name} isn't a complete ZIP file. Copy it again, wait for it to finish, then press Update now."
    return None


def _copy_folder(src: Path, dest: Path) -> str | None:
    shutil.copyfile(src / "activities.csv", dest / "activities.csv")
    if not (src / "activities").is_dir():
        return f"The folder {src.name} has no activities folder in it, so it isn't a full Strava export."
    for path in (src / "activities").iterdir():
        if path.is_file() and path.name.lower().endswith(_TRACK_SUFFIXES):
            shutil.copyfile(path, dest / "activities" / path.name)
    return None
