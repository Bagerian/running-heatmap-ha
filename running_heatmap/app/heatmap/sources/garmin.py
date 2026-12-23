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
from heatmap.route_store import DELETED
from heatmap.route_store import NO_GPS
from heatmap.route_store import OK
from heatmap.sources import CANONICAL_COLS

if TYPE_CHECKING:
    from pathlib import Path

    from heatmap.route_store import RouteStore

log = logging.getLogger(__name__)

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
SEARCH_PATH = "/activitylist-service/activities/search/activities"
DOWNLOAD_PATH = "/download-service/files/activity/{id}"

# Exactly what Garmin's own client sends. Anything less gets "406 Not Acceptable".
DOWNLOAD_ACCEPT = "application/zip, application/x-zip-compressed, application/octet-stream"

PAGE_SIZE = 20
MAX_PAGES = 500
MAX_ATTEMPTS = 5
MAX_FAILED = 10  # give up on downloads after this many refusals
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
        self.pages = 0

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

    def connect(self) -> None:
        """Swap the key for an access token."""
        r = self._request("POST", TOKEN_PATH, f"ApiKey {self._api_key}", "*/*")
        self._token = r.text.strip().strip('"')

    def list_page(self, start: int) -> list[dict]:
        """One page of the newest activities, without a date filter."""
        r = self._get(SEARCH_PATH, start=start, limit=PAGE_SIZE)
        return r.json() if r.content else []

    def _get(self, path: str, accept: str = "application/json", **params: object) -> httpx.Response:
        if self._token is None:
            self.connect()
        return self._request("GET", path, f"Bearer {self._token}", accept, params or None)

    def list_activities(self, since: date) -> list[dict]:
        """All activities that started on or after `since`."""
        found: dict[str, dict] = {}
        position = 0
        for page in range(MAX_PAGES):
            r = self._get(SEARCH_PATH, start=position, limit=PAGE_SIZE, startDate=since.isoformat())
            batch = r.json() if r.content else []
            position += len(batch)
            before = len(found)
            found.update({str(a["activityId"]): a for a in batch})
            self.pages = page + 1
            # Only an empty page, or one with nothing new, is the end. Garmin
            # may send fewer than asked for.
            if len(found) == before:
                break
        return list(found.values())

    def download(self, activity_id: str) -> bytes:
        path = DOWNLOAD_PATH.format(id=activity_id)
        try:
            return self._get(path, accept=DOWNLOAD_ACCEPT).content
        except httpx.HTTPStatusError as err:
            if err.response.status_code != 406:  # noqa: PLR2004
                raise
            return self._get(path, accept="*/*").content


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


def route_name(activity_id: str) -> str:
    """Name in the route store."""
    return f"g-{activity_id}"


def has_no_gps(a: dict) -> bool:
    """Whether Garmin's own summary shows there is no route, so the file isn't
    needed. Strength training and the like have no distance."""
    if a.get("hasPolyline") is False and a.get("startLatitude") is None:
        return True
    return not a.get("distance") and a.get("startLatitude") is None


def _activity_type(a: dict) -> str:
    key = str((a.get("activityType") or {}).get("typeKey") or "").lower()
    for word, kind in _TYPE_WORDS:
        if word in key:
            return str(kind)
    return key.replace("_", " ").capitalize()


def to_entry(a: dict) -> dict:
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


def unpack(data: bytes) -> tuple[str, bytes] | None:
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


def start_date(cache_dir: Path, strava_starts: pd.Series | None) -> tuple[date, bool]:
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


def sync(cache_dir: Path, store: RouteStore, api_key: str, strava_starts: pd.Series | None = None) -> int:
    """Download new activities. Returns how many routes were added."""
    raw_dir = cache_dir / "activities"
    raw_dir.mkdir(parents=True, exist_ok=True)
    index = {e["id"]: e for e in read_index(cache_dir)}
    first, further_back = start_date(cache_dir, strava_starts)
    # Before 2.11.0 routes under 200 m were stored as "no GPS". Look at every
    # left-out activity again, once, so the short ones can be included.
    recheck = not _read_json(cache_dir / "state.json", {}).get("recheck_short")
    if recheck:
        for e in [e for e in index.values() if e.get("skip")]:
            del index[e["id"]]
            if store.state(route_name(e["id"])) == NO_GPS:
                store.forget(route_name(e["id"]))
    since = first
    # Older activities whose stats are missing need the full listing too.
    if index and not further_back and not recheck and not os.environ.get("HEATMAP_FULL_SYNC") and not store.needs_stats("g-"):
        newest = max(date.fromisoformat(e["start_local"][:10]) for e in index.values())
        since = max(first, newest - timedelta(days=OVERLAP_DAYS))

    n_new = 0
    failed: list[int] = []
    with GarminClient(api_key) as client:
        listing = [a for a in client.list_activities(since) if a.get("startTimeLocal") or a.get("startTimeGMT")]
        log.info("Garmin: %d activities since %s", len(listing), since)
        todo = []
        for a in listing:
            e = to_entry(a)
            name = route_name(e["id"])
            if store.state(name) == DELETED:
                continue
            if index.get(e["id"], {}).get("skip") or store.state(name) == NO_GPS or has_no_gps(a):
                _skip(index, e)
                continue
            index[e["id"]] = e
            needs_file = store.state(name) is None or not store.complete(name)
            if needs_file and not in_strava(e, strava_starts):
                todo.append(e)
        try:
            for e in tqdm(todo, desc="Garmin download", unit="act"):
                try:
                    track = unpack(client.download(e["id"]))
                except httpx.HTTPStatusError as err:
                    if err.response.status_code not in NO_FILE_STATUSES:
                        # Try this one again next time, and carry on with the rest.
                        log.warning("Garmin answered %d for activity %s", err.response.status_code, e["id"])
                        failed.append(err.response.status_code)
                        if len(failed) >= MAX_FAILED:
                            break
                        continue
                    track = None
                if track is None:
                    _skip(index, e)  # manual entries have no recording
                    continue
                suffix, data = track
                path = raw_dir / f"{e['id']}{suffix}"
                path.write_bytes(data)
                state = store.add(route_name(e["id"]), path)
                if state == NO_GPS:
                    _skip(index, e)
                elif state == OK:
                    n_new += 1
        finally:
            # Keep what was downloaded even when interrupted.
            store.save()
            _write_json(cache_dir / "index.json", list(index.values()))

    _write_json(cache_dir / "state.json", {"since": first.isoformat(), "recheck_short": True})
    log.info("Garmin: added %d new activities, %d could not be downloaded", n_new, len(failed))
    return n_new


def _skip(index: dict[str, dict], e: dict) -> None:
    """Remember an activity without a route, with just enough to recognise it."""
    index[e["id"]] = {k: e[k] for k in ("id", "start_local", "name", "type")} | {"skip": True}


def load(
    cache_dir: Path, store: RouteStore, excluded_ids: list[str], strava_starts: pd.Series | None = None
) -> pd.DataFrame:
    """Activities with a route, minus those in the Strava export."""
    skip = set(excluded_ids)
    rows = []
    for e in read_index(cache_dir):
        name = route_name(e["id"])
        if e.get("skip") or e["id"] in skip or store.state(name) != OK or in_strava(e, strava_starts):
            continue
        lat, lon, extent = store.start(name)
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
                "file_path": store.path(name),
                "start_lat": lat,
                "start_lon": lon,
                "gps_spread_m": extent,
            }
        )
    log.info("Garmin: %d activities", len(rows))
    return pd.DataFrame(rows, columns=CANONICAL_COLS)


def forget(cache_dir: Path, store: RouteStore, activity_id: str) -> None:
    """Drop one activity so the next sync downloads it again."""
    _write_json(cache_dir / "index.json", [e for e in read_index(cache_dir) if e["id"] != activity_id])
    store.forget(route_name(activity_id))
    store.save()
