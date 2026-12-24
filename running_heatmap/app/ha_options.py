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
from datetime import date
from datetime import datetime
from datetime import timedelta
from pathlib import Path

from tqdm import tqdm

from heatmap import layer_panel
from heatmap.config import ActivityType
from heatmap.config import Config
from heatmap.config import DATA_ROOT
from heatmap.config import LOCAL_ZONE
from heatmap.route_store import DELETED
from heatmap.route_store import NO_GPS
from heatmap.route_store import OK
from heatmap.route_store import RouteStore
from heatmap.route_store import SHORT
from heatmap.sources.strava_csv import read_activities
from heatmap.sources.strava_export import route_name

log = logging.getLogger(__name__)

OPTIONS_PATH = DATA_ROOT / "options.json"
SHARE_DIR = Path(os.environ.get("HEATMAP_SHARE_DIR") or "/share/running-heatmap")
# An easy typo, and the folder name of an older app.
SHARE_DIR_ALT = SHARE_DIR.with_name(SHARE_DIR.name.replace("-", "_"))
STRAVA_DIR = DATA_ROOT / "strava_export"

_TRACK_SUFFIXES = (".fit", ".fit.gz", ".gpx", ".gpx.gz", ".tcx", ".tcx.gz")

_RIDES = [ActivityType.RIDE, ActivityType.MOUNTAIN_BIKE_RIDE, ActivityType.GRAVEL_RIDE]


# Name used in this app -> (group, name) in config.yaml.
FIELDS = {
    "garmin_api_key": ("garmin", "api_key"),
    "garmin_key_created": ("garmin", "key_created"),
    "garmin_key_valid": ("garmin", "key_valid"),
    "update_every_hours": ("garmin", "update_every_hours"),
    "goal_year_km": ("goals", "year_km"),
    "goal_month_km": ("goals", "month_km"),
    "goal_week_km": ("goals", "week_km"),
    "goal_week_runs": ("goals", "week_runs"),
    "records_from": ("records", "count_from"),
    "new_record_days": ("records", "new_days"),
    "include_walks": ("map", "include_walks"),
    "include_rides": ("map", "include_rides"),
    "max_detail": ("map", "detail"),
    "stadia_api_key": ("map", "stadia_api_key"),
}


def flatten(options: dict) -> dict:
    """Options as stored -> {name: value}. Before 2.20.0 they had no groups;
    a value still stored that way wins, as the grouped one is only the default."""
    flat = {}
    for name, (group, key) in FIELDS.items():
        inner = options.get(group)
        value = inner.get(key) if isinstance(inner, dict) else None
        if options.get(name) is not None:
            value = options[name]
        if value is not None:
            flat[name] = value
    return flat


def grouped(flat: dict) -> dict:
    """The reverse, as Home Assistant stores it."""
    out: dict = {}
    for name, value in flat.items():
        group, key = FIELDS[name]
        out.setdefault(group, {})[key] = value
    return out


def load_options() -> dict:
    try:
        return flatten(json.loads(OPTIONS_PATH.read_text()))
    except FileNotFoundError:
        return {}


def apply_environment(options: dict) -> None:
    """Hand the keys to the code that uses them."""
    key = (options.get("garmin_api_key") or "").strip()
    if key:
        os.environ["GARMIN_API_KEY"] = key
    stadia = (options.get("stadia_api_key") or "").strip()
    if stadia:
        os.environ["STADIA_API_KEY"] = stadia


# How long a Garmin key can last, as offered on the Garmin Connect website.
KEY_DAYS = {"30 days": 30, "90 days": 90, "180 days": 180, "1 year": 365}
WARN_DAYS = 21


def garmin_key_expiry(options: dict, today: date | None = None) -> dict | None:
    """When the Garmin key expires. None without a key or a usable date."""
    if not (options.get("garmin_api_key") or "").strip():
        return None
    try:
        created = date.fromisoformat((options.get("garmin_key_created") or "").strip())
    except ValueError:
        return None
    valid = KEY_DAYS.get(options.get("garmin_key_valid"), 365)
    expires = created + timedelta(days=valid)
    left = (expires - (today or datetime.now(LOCAL_ZONE).date())).days
    # Three weeks ahead, or the last week of a 30-day key.
    return {"expires": expires.isoformat(), "days_left": left, "warn": left <= min(WARN_DAYS, valid // 4)}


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
        route_types.append(("Walk", "Walks", "#7c3aed"))
    if options.get("include_rides"):
        profiles["all"].extend(_RIDES)
        profiles["rides"] = list(_RIDES)
        route_types += [
            ("Ride", "Rides", "#dc2626"),
            ("Mountain Bike Ride", "Mountain bike", "#0891b2"),
            ("Gravel Ride", "Gravel rides", "#ca8a04"),
        ]
    layer_panel.ROUTE_TYPES[:] = route_types

    return Config(
        activities_dir=str(STRAVA_DIR),
        activity_type_profiles=profiles,
        records_from=options.get("records_from") or "",
        new_record_days=int(options.get("new_record_days", 14)),
        goal_year_km=float(options.get("goal_year_km") or 0),
        goal_month_km=float(options.get("goal_month_km") or 0),
        goal_week_km=float(options.get("goal_week_km") or 0),
        goal_week_runs=int(options.get("goal_week_runs") or 0),
        max_zoom=int(options.get("max_detail") or 15),
    )


def _newest_export() -> tuple[Path, str] | None:
    """Newest ZIP or unpacked export in the share folder, with a stamp that
    changes when the file does."""
    # Some browsers unpack downloads by themselves, so folders count as well.
    found = [
        path
        for folder in dict.fromkeys((SHARE_DIR, SHARE_DIR_ALT))
        for pattern in ("*.zip", "*/*.zip", "activities.csv", "*/activities.csv")
        for path in folder.glob(pattern)
    ]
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


def import_strava_export(config: Config) -> None:
    """Take over the newest Strava export from the share folder, once."""
    store = RouteStore(config.route_dir())
    if store.recheck_short():
        store.save()
    newest = _newest_export()
    recheck = DATA_ROOT / "recheck_short.done"
    if newest is not None and not recheck.exists():
        # Before 2.11.0 routes under 200 m were stored as "no GPS". Read those
        # again from the ZIP, so the short ones can be told apart and included.
        for name in store.names():
            if name.startswith("s-") and store.state(name) == NO_GPS:
                store.forget(name)
        store.save()
        (DATA_ROOT / "strava_import.txt").unlink(missing_ok=True)
    if newest is not None and not _take_over(*newest, store):
        return
    if newest is not None:
        recheck.touch()
    if not (STRAVA_DIR / "activities.csv").exists():
        return

    # Files left by older versions, or that couldn't be read last time.
    leftovers = sorted((STRAVA_DIR / "activities").glob("*"))
    for path in tqdm(leftovers, desc="Reading Strava files", unit="act", disable=not leftovers):
        if store.state(route_name(path.name)) == DELETED:
            path.unlink(missing_ok=True)
        else:
            store.add(route_name(path.name), path)
    try:
        names = {route_name(f) for f in read_activities(STRAVA_DIR)["Filename"]}
    except Exception as err:
        log.exception("Could not read the Strava export")
        store.save()
        _set_note(f"The Strava export could not be read: {err}")
        return
    for name in store.names():
        if name.startswith("s-") and name not in names:
            store.forget(name)  # no longer in the newest export
    store.save()
    _set_note(f"Strava export: {sum(store.state(n) == OK for n in names)} activities with GPS.")


def _take_over(src: Path, stamp: str, store: RouteStore) -> bool:
    """Read a new export. False when there is a problem, which is reported."""
    stamp_path = DATA_ROOT / "strava_import.txt"
    unchanged = stamp_path.exists() and stamp_path.read_text() == stamp and (STRAVA_DIR / "activities.csv").exists()
    missing = store.needs_stats("s-")
    if unchanged and not missing:
        return True
    if unchanged:
        log.info("Reading the Strava export again for the times of %d activities", missing)
    log.info("Importing Strava export %s", src.name)
    staging = DATA_ROOT / "strava_export.new"
    shutil.rmtree(staging, ignore_errors=True)
    (staging / "activities").mkdir(parents=True)
    try:
        problem = _unzip(src, staging, store) if src.suffix.lower() == ".zip" else _copy_folder(src.parent, staging)
        if problem:
            _set_note(problem)
            return False
        shutil.rmtree(STRAVA_DIR, ignore_errors=True)
        staging.rename(STRAVA_DIR)
        stamp_path.write_text(stamp)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return True


def _unzip(src: Path, dest: Path, store: RouteStore) -> str | None:
    """Read the parts the app uses. Returns a problem to report, if any.

    One file at a time is unpacked, read and deleted, so a large export never
    needs its full size on disk. Activities read before are passed over.
    """
    try:
        with zipfile.ZipFile(src) as zf:
            names = zf.namelist()
            csv_name = min((n for n in names if n.split("/")[-1] == "activities.csv"), key=len, default=None)
            if csv_name is None:
                return f"{src.name} has no activities.csv in it, so it isn't a full Strava export."
            prefix = csv_name[: -len("activities.csv")]
            with zf.open(csv_name) as fin, (dest / "activities.csv").open("wb") as fout:
                shutil.copyfileobj(fin, fout)
            tracks = [n for n in names if n.startswith(f"{prefix}activities/") and n.lower().endswith(_TRACK_SUFFIXES)]
            for name in tqdm(tracks, desc="Reading Strava export", unit="act"):
                # Only the bare file name is used, so nothing can land elsewhere.
                target = dest / "activities" / Path(name).name
                state = store.state(route_name(target.name))
                if state in (NO_GPS, SHORT, DELETED) or (state == OK and store.complete(route_name(target.name))):
                    continue
                with zf.open(name) as fin, target.open("wb") as fout:
                    shutil.copyfileobj(fin, fout)
                store.add(route_name(target.name), target)
            store.save()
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

