"""Garmin Connect source, through Garmin's official Personal API.

The user creates a key at connect.garmin.com > Settings > Personal API Key.
The key is swapped for an access token, which then lists activities and
downloads each original file (a ZIP holding a FIT file). Addresses and fields
follow github.com/garmin/connect-personal-api-python.

Meant for new activities: older ones come from a Strava export, and anything
that is already in that export is not downloaded again.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import math
import os
import time
import zipfile
from datetime import date
from datetime import timedelta
from typing import Self
from typing import TYPE_CHECKING

import httpx
import pandas as pd
from tqdm import tqdm

from heatmap.config import ActivityType
from heatmap.parsers import parse_track
from heatmap.sources import CANONICAL_COLS

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
SEARCH_PATH = "/activitylist-service/activities/search/activities"
DOWNLOAD_PATH = "/download-service/files/activity/{id}"

PAGE_SIZE = 20
MAX_PAGES = 500
MAX_ATTEMPTS = 5
REQUEST_PAUSE_S = 0.5
RETRY_STATUSES = {429, 500, 502, 503, 504}
NO_FILE_STATUSES = {400, 404, 410, 422}
# Re-check the last days: a watch can sync late.
OVERLAP_DAYS = 7
# How far to look back when there is no Strava export to continue from.
DEFAULT_LOOKBACK_DAYS = 30
SAME_START_S = 90

# Words in Garmin's activity type keys. First hit wins.
_TYPE_WORDS = [
    ("trail_running", ActivityType.TRAIL_RUN),
    ("running", ActivityType.RUN),
    ("hiking", ActivityType.HIKE),
    ("mountaineering", ActivityType.HIKE),
    ("walking", ActivityType.WALK),
    ("virtual_ride", ActivityType.VIRTUAL_RIDE),
    ("mountain_biking", ActivityType.MOUNTAIN_BIKE_RIDE),
    ("gravel", ActivityType.GRAVEL_RIDE),
    ("cycling", ActivityType.RIDE),
    ("biking", ActivityType.RIDE),
    ("swimming", ActivityType.SWIM),
]


class GarminAuthError(RuntimeError):
    """The key was rejected."""


class GarminBusyError(RuntimeError):
    """Too many requests; worth trying again later."""


class GarminClient:
    def __init__(self, api_key: str, timeout: float = 60.0) -> None:
        self._api_key = api_key
        self._client = httpx.Client(base_url=BASE_URL, timeout=timeout, follow_redirects=True)
        self._token: str | None = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self._client.close()

    def _request(self, method: str, path: str, auth: str, accept: str, params: dict | None = None) -> httpx.Response:
        """One call with a pause before it and retries on temporary errors."""
        time.sleep(REQUEST_PAUSE_S)
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            wait = 2 ** (attempt + 1)
            try:
                r = self._client.request(
                    method, path, params=params, headers={"Authorization": auth, "Accept": accept}
                )
            except httpx.TransportError as err:
                if last:
                    raise
                log.warning("Garmin: %s, retrying in %ds", type(err).__name__, wait)
                time.sleep(wait)
                continue
            if r.status_code in RETRY_STATUSES and not last:
                retry_after = r.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    wait = max(wait, min(int(retry_after), 120))
                log.warning("Garmin answered %d, retrying in %ds", r.status_code, wait)
                time.sleep(wait)
                continue
            if r.status_code == 429:  # noqa: PLR2004
                raise GarminBusyError(
                    "Garmin asked the app to slow down. What was downloaded is kept, "
                    "and the app carries on by itself in an hour."
                )
            if r.status_code in (401, 403):
                raise GarminAuthError(
                    "Garmin refused the API key. It may have expired. Create a new one at connect.garmin.com "
                    "(Settings > Personal API Key) and enter it in the app's Configuration tab."
                )
            r.raise_for_status()
            return r
        raise RuntimeError("unreachable")

    def _get(self, path: str, accept: str = "application/json", **params: object) -> httpx.Response:
        if self._token is None:
            r = self._request("POST", TOKEN_PATH, f"ApiKey {self._api_key}", "*/*")
            self._token = r.text.strip().strip('"')
        return self._request("GET", path, f"Bearer {self._token}", accept, params or None)

    def list_activities(self, since: date) -> list[dict]:
        """All activities that started on or after `since`."""
        found: dict[str, dict] = {}
        for page in range(MAX_PAGES):
            r = self._get(SEARCH_PATH, start=page * PAGE_SIZE, limit=PAGE_SIZE, startDate=since.isoformat())
            batch = r.json() if r.content else []
            before = len(found)
            found.update({str(a["activityId"]): a for a in batch})
            if len(batch) < PAGE_SIZE or len(found) == before:
                break
        return list(found.values())

    def download(self, activity_id: str) -> bytes:
        return self._get(DOWNLOAD_PATH.format(id=activity_id), accept="application/zip, application/octet-stream").content


# --------------------------------------------------------------------------- #
# Files on disk
# --------------------------------------------------------------------------- #


def _read_json(path: Path, default: object) -> object:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _write_json(path: Path, data: object) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def read_index(cache_dir: Path) -> list[dict]:
    """Every Garmin activity the app knows about, with or without a file."""
    return _read_json(cache_dir / "index.json", [])


def track_file(cache_dir: Path, entry: dict) -> Path | None:
    return cache_dir / "activities" / entry["file"] if entry.get("file") else None


def _activity_type(a: dict) -> str:
    key = str((a.get("activityType") or {}).get("typeKey") or "").lower()
    for word, kind in _TYPE_WORDS:
        if word in key:
            return str(kind)
    return key.replace("_", " ").capitalize()


def _to_entry(a: dict) -> dict:
    return {
        "id": str(a["activityId"]),
        "name": a.get("activityName") or "",
        "type": _activity_type(a),
        "start_local": a.get("startTimeLocal") or a.get("startTimeGMT"),
        "start_gmt": a.get("startTimeGMT"),
        "distance": a.get("distance"),
        "moving_time": a.get("movingDuration") or a.get("duration"),
        "elevation_gain": a.get("elevationGain"),
    }


def _unpack(data: bytes) -> tuple[str, bytes] | None:
    """(extension, data) of the track inside a Garmin download."""
    candidates = [data]
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                candidates = [zf.read(n) for n in zf.namelist()]
        except zipfile.BadZipFile:
            return None
    for raw in candidates:
        content = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
        if content[8:12] == b".FIT":
            return ".fit", content
        head = content[:4000].lower()
        if b"<gpx" in head:
            return ".gpx", content
        if b"<trainingcenterdatabase" in head:
            return ".tcx", content
    return None


# --------------------------------------------------------------------------- #
# Sync + load
# --------------------------------------------------------------------------- #


def in_strava(entry: dict, strava_starts: pd.Series | None) -> bool:
    """Whether the Strava export already has this activity.

    Strava exports give start times in UTC. The local time is compared too, in
    case an export ever uses that.
    """
    if strava_starts is None or strava_starts.empty:
        return False
    for key in ("start_gmt", "start_local"):
        if entry.get(key):
            gap = (strava_starts - pd.Timestamp(entry[key]).tz_localize(None)).abs().min()
            if gap <= pd.Timedelta(seconds=SAME_START_S):
                return True
    return False


def _start_date(cache_dir: Path, strava_starts: pd.Series | None) -> tuple[date, bool]:
    """(first day to ask for, whether that reaches further back than before).

    Continues where the Strava export ends. The earliest day ever used is
    remembered, so a newer export never makes the app forget a gap.
    """
    today = date.today()
    if strava_starts is None or strava_starts.empty:
        first = today - timedelta(days=DEFAULT_LOOKBACK_DAYS)
    else:
        first = strava_starts.max().date() - timedelta(days=OVERLAP_DAYS)
    known = _read_json(cache_dir / "state.json", {}).get("since")
    if known and date.fromisoformat(known) <= first:
        return date.fromisoformat(known), False
    return first, True


def sync(cache_dir: Path, api_key: str, strava_starts: pd.Series | None = None) -> int:
    """Download new activities. Returns how many files were added."""
    (cache_dir / "activities").mkdir(parents=True, exist_ok=True)
    index = {e["id"]: e for e in read_index(cache_dir)}

    first, further_back = _start_date(cache_dir, strava_starts)
    since = first
    if index and not further_back and not os.environ.get("HEATMAP_FULL_SYNC"):
        newest = max(date.fromisoformat(e["start_local"][:10]) for e in index.values())
        since = max(first, newest - timedelta(days=OVERLAP_DAYS))

    n_new = 0
    with GarminClient(api_key) as client:
        listing = [_to_entry(a) for a in client.list_activities(since)]
        listing = [e for e in listing if e["start_local"]]
        log.info("Garmin: %d activities since %s", len(listing), since)
        todo = []
        for e in listing:
            old = index.get(e["id"], {})
            have = track_file(cache_dir, old)
            if have and have.exists():
                e["file"] = old["file"]
            elif old.get("no_file"):
                e["no_file"] = True
            elif not in_strava(e, strava_starts):
                todo.append(e)
            index[e["id"]] = e
        try:
            for e in tqdm(todo, desc="Garmin download", unit="act"):
                try:
                    track = _unpack(client.download(e["id"]))
                except httpx.HTTPStatusError as err:
                    if err.response.status_code not in NO_FILE_STATUSES:
                        raise
                    track = None
                if track is None:
                    e["no_file"] = True  # manual entries have no recording
                    continue
                suffix, data = track
                path = cache_dir / "activities" / f"{e['id']}{suffix}"
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(path)
                e["file"] = path.name
                n_new += 1
        finally:
            # Keep what was downloaded even when interrupted.
            _write_json(cache_dir / "index.json", list(index.values()))

    _write_json(cache_dir / "state.json", {"since": first.isoformat()})
    log.info("Garmin: downloaded %d new activities", n_new)
    return n_new


def load(cache_dir: Path, excluded_ids: list[str], strava_starts: pd.Series | None = None) -> pd.DataFrame:
    """Downloaded activities in the canonical layout, minus those in Strava."""
    skip = set(excluded_ids)
    rows = []
    for e in read_index(cache_dir):
        path = track_file(cache_dir, e)
        if path is None or not path.exists() or e["id"] in skip or in_strava(e, strava_starts):
            continue
        rows.append(
            {
                "strava_id": None,
                "activity_id": f"garmin-{e['id']}",
                "date": pd.Timestamp(e["start_local"]).tz_localize(None),
                "type": e["type"],
                "name": e["name"],
                "distance_m": e["distance"],
                "moving_time_s": e["moving_time"],
                "elevation_gain_m": e["elevation_gain"],
                "file_path": path,
            }
        )
    if not rows:
        return pd.DataFrame(columns=CANONICAL_COLS)
    df = _resolve_starts(pd.DataFrame(rows), cache_dir)
    log.info("Garmin: %d activities", len(df))
    return df[CANONICAL_COLS]


def _resolve_starts(df: pd.DataFrame, cache_dir: Path) -> pd.DataFrame:
    """Add start position and extent, cached by activity."""
    cache_path = cache_dir / "_gps_cache.json"
    cache = _read_json(cache_path, {})
    starts = []
    for aid, fp in zip(df["activity_id"], df["file_path"], strict=True):
        if not cache.get(aid) or cache[aid][0] is None:
            points = parse_track(fp)
            if points:
                lats, lons = [p[0] for p in points], [p[1] for p in points]
                mid = math.radians((min(lats) + max(lats)) / 2)
                spread = max((max(lats) - min(lats)), (max(lons) - min(lons)) * math.cos(mid)) * 111_000
                cache[aid] = [lats[0], lons[0], spread]
            else:
                cache[aid] = [None, None, None]
        starts.append(cache[aid])
    _write_json(cache_path, cache)
    df["start_lat"], df["start_lon"], df["gps_spread_m"] = (list(c) for c in zip(*starts, strict=True))
    return df


def forget_file(cache_dir: Path, activity_id: str) -> None:
    """Drop one activity's file so the next sync downloads it again."""
    index = read_index(cache_dir)
    for e in index:
        if e["id"] == activity_id:
            path = track_file(cache_dir, e)
            if path:
                path.unlink(missing_ok=True)
            e.pop("file", None)
            e.pop("no_file", None)
    _write_json(cache_dir / "index.json", index)
    gps = _read_json(cache_dir / "_gps_cache.json", {})
    gps.pop(f"garmin-{activity_id}", None)
    _write_json(cache_dir / "_gps_cache.json", gps)
