"""intervals.icu source.

Syncs the user's intervals.icu activities into a local cache and loads them
into the canonical DataFrame defined in `heatmap.sources`.

intervals.icu API quirks worth knowing:
- Strava-sourced activities appear in the listing with `source="STRAVA"` but
  cannot be downloaded (the FIT-file endpoint 404s). We skip them — the user
  already has the FIT/GPX in their strava_export.
- Auth is HTTP Basic with username literal `API_KEY` and password = the key.
- Native (Garmin/manual/etc.) activities have IDs starting with "i" and are
  downloadable as FIT via `/api/v1/activity/{id}/fit-file`.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from datetime import date
from datetime import timedelta
from typing import Self
from typing import TYPE_CHECKING

import httpx
import pandas as pd
from tqdm import tqdm

from heatmap.localization import ACTIVITY_TYPE_ALIASES
from heatmap.parsers import parse_track
from heatmap.periods import in_periods
from heatmap.sources import CANONICAL_COLS

if TYPE_CHECKING:
    from pathlib import Path

    from heatmap.periods import Period

log = logging.getLogger(__name__)

BASE_URL = "https://intervals.icu/api/v1"
LISTING_OLDEST_FALLBACK = "2010-01-01"
RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 6
REQUEST_PAUSE_S = 0.5  # stay well clear of the request limit
NO_FILE_STATUSES = {400, 404, 410, 422}
# Listings have been seen cut off at about 183 entries, so stay well below.
LISTING_SPLIT_AT = 100


class IntervalsBusyError(RuntimeError):
    """Too many requests; worth trying again later."""


class IntervalsAuthError(RuntimeError):
    """The API key or athlete ID was rejected."""


@dataclass(frozen=True)
class SyncResult:
    downloaded: int
    activity_types: frozenset[str]


class IntervalsIcuClient:
    def __init__(self, athlete_id: str, api_key: str, timeout: float = 30.0) -> None:
        self.athlete_id = athlete_id
        self._client = httpx.Client(
            base_url=BASE_URL,
            auth=("API_KEY", api_key),
            timeout=timeout,
            headers={"Accept": "application/json"},
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self._client.close()

    def _get(self, path: str, **params: object) -> httpx.Response:
        """GET with exponential backoff on 429/5xx/network errors."""
        time.sleep(REQUEST_PAUSE_S)
        for attempt in range(MAX_ATTEMPTS):
            last = attempt == MAX_ATTEMPTS - 1
            wait = 2**attempt
            try:
                r = self._client.get(path, params=params or None)
            except httpx.TransportError as err:
                if last:
                    raise
                log.warning("intervals.icu %s: %s, retrying in %ds", path, err, wait)
                time.sleep(wait)
                continue
            if r.status_code in RETRY_STATUSES and not last:
                retry_after = r.headers.get("Retry-After", "")
                if retry_after.isdigit():
                    wait = max(wait, min(int(retry_after), 120))
                log.warning("intervals.icu %s → %d, retrying in %ds", path, r.status_code, wait)
                time.sleep(wait)
                continue
            if r.status_code == 429:  # noqa: PLR2004
                raise IntervalsBusyError(
                    "intervals.icu asked the app to slow down. What was downloaded is kept, "
                    "and the app carries on by itself in an hour."
                )
            if r.status_code in (401, 403):
                raise IntervalsAuthError(
                    "intervals.icu refused the login. Check the API key and athlete ID in the app's Configuration tab."
                )
            r.raise_for_status()
            return r
        msg = "unreachable"
        raise RuntimeError(msg)

    def list_activities(self, oldest: str, newest: str) -> list[dict]:
        r = self._get(
            f"/athlete/{self.athlete_id}/activities",
            oldest=oldest,
            newest=newest,
        )
        return r.json()

    def download_fit(self, activity_id: str) -> bytes:
        r = self._get(f"/activity/{activity_id}/fit-file")
        return r.content


def _read_index(cache_dir: Path) -> list[dict]:
    p = cache_dir / "index.json"
    if not p.exists():
        return []
    return json.loads(p.read_text())


def _write_index(cache_dir: Path, entries: list[dict]) -> None:
    tmp = cache_dir / "index.json.tmp"
    tmp.write_text(json.dumps(entries, indent=2))
    tmp.replace(cache_dir / "index.json")


_INDEX_FIELDS = (
    "id",
    "type",
    "name",
    "start_date_local",
    "distance",
    "moving_time",
    "total_elevation_gain",
    "source",
)


def _activity_to_entry(a: dict) -> dict:
    return {k: a.get(k) for k in _INDEX_FIELDS}


def sync(
    cache_dir: Path,
    athlete_id: str,
    api_key: str,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    periods: list[Period] | None = None,
) -> SyncResult:
    """Sync new intervals.icu activities into cache_dir.

    Listing range defaults to (latest cached start_date - 7 days) → today, or
    `date_from` → `date_to` if given. STRAVA-sourced activities are skipped
    (API can't serve their files). `periods` limits which dates are requested.

    Returns download count plus canonical activity types for newly downloaded
    activities.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)
    activities_dir = cache_dir / "activities"
    activities_dir.mkdir(exist_ok=True)

    index = _read_index(cache_dir)
    known_ids = {e["id"] for e in index}

    # Until one full-history sync has finished, keep asking for everything:
    # an interrupted first sync would otherwise leave old activities missing.
    state_path = cache_dir / "sync_state.json"
    # Changing which periods to import also calls for a new full listing.
    period_key = None if periods is None else [lo.isoformat() for lo, _ in periods] + [
        hi.isoformat() for _, hi in periods if hi < date.today()
    ]
    full_listing = date_from is None and _read_state(state_path).get("periods", "never") != period_key

    if date_from is None:
        if index and not full_listing:
            latest = max(e["start_date_local"][:10] for e in index)
            # 7-day overlap to catch late-syncing activities
            date_from = (date.fromisoformat(latest) - timedelta(days=7)).isoformat()
        else:
            date_from = LISTING_OLDEST_FALLBACK
    if date_to is None:
        date_to = date.today().isoformat()

    start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
    ranges = [(start, end)]
    if periods is not None:
        ranges = [(max(lo, start), min(hi, end)) for lo, hi in periods if lo <= end and hi >= start]
        log.info("intervals.icu sync: %d periods of time to check", len(ranges))
    else:
        log.info("intervals.icu sync: %s → %s", date_from, date_to)
    n_new = 0
    new_types: set[str] = set()
    with IntervalsIcuClient(athlete_id, api_key) as client:
        listing = [a for lo, hi in ranges for a in _list_range(client, lo, hi)]
        log.info("intervals.icu returned %d activities in range", len(listing))
        n_strava = sum(1 for a in listing if a.get("source") == "STRAVA")
        if n_strava:
            log.info("intervals.icu: %d came from Strava and can't be downloaded from there", n_strava)

        to_download = [a for a in listing if a.get("source") != "STRAVA" and a["id"] not in known_ids]
        try:
            for a in tqdm(to_download, desc="intervals.icu sync", unit="act"):
                fit_path = activities_dir / f"{a['id']}.fit"
                entry = _activity_to_entry(a)
                if not fit_path.exists():
                    try:
                        data = client.download_fit(a["id"])
                    except httpx.HTTPStatusError as err:
                        if err.response.status_code not in NO_FILE_STATUSES:
                            raise
                        # Manual entries have no recording. Remember that, so
                        # one of them can't stop the sync or be retried daily.
                        log.info("intervals.icu: %s has no file to download, skipping", a["id"])
                        index.append({**entry, "no_file": True})
                        continue
                    tmp = fit_path.with_suffix(".tmp")
                    tmp.write_bytes(data)
                    tmp.replace(fit_path)
                index.append(entry)
                raw_type = a.get("type") or ""
                new_types.add(ACTIVITY_TYPE_ALIASES.get(raw_type, raw_type))
                n_new += 1
                if n_new % 25 == 0:
                    _write_index(cache_dir, index)
        finally:
            # Keep what was downloaded even when the sync is interrupted.
            _write_index(cache_dir, index)

    if full_listing:
        state_path.write_text(json.dumps({"periods": period_key, "strava_only": n_strava}))
    log.info("intervals.icu: downloaded %d new activities", n_new)
    return SyncResult(n_new, frozenset(new_types))


def _read_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _list_range(client: IntervalsIcuClient, start: date, end: date) -> list[dict]:
    """List activities between two dates (inclusive), newest range included.

    The API silently truncates long listings, so ask year by year and split
    any period that comes back suspiciously full.
    """
    found: dict[str, dict] = {}

    def fetch(lo: date, hi: date) -> None:
        batch = client.list_activities(lo.isoformat(), hi.isoformat())
        if len(batch) >= LISTING_SPLIT_AT and hi > lo:
            mid = lo + (hi - lo) // 2
            fetch(lo, mid)
            fetch(mid + timedelta(days=1), hi)
            return
        for a in batch:
            found[a["id"]] = a

    lo = start
    while lo <= end:
        hi = min(end, lo + timedelta(days=364))
        fetch(lo, hi)
        lo = hi + timedelta(days=1)
    return list(found.values())


def load(
    cache_dir: Path, excluded_ids: list[str] | None = None, periods: list[Period] | None = None
) -> pd.DataFrame:
    """Read the local intervals.icu cache into the canonical DataFrame.

    Returns an empty (well-typed) DataFrame if the cache doesn't exist yet.
    `excluded_ids` drops rows by intervals activity id (`iXXXX...`).
    """
    if not (cache_dir / "index.json").exists():
        return pd.DataFrame(columns=CANONICAL_COLS)

    index = _read_index(cache_dir)
    # STRAVA-sourced rows should not be in the index (sync skips them) but
    # filter defensively in case an older cache contains them.
    index = [e for e in index if e.get("source") != "STRAVA" and not e.get("no_file")]
    index = [e for e in index if in_periods(date.fromisoformat(e["start_date_local"][:10]), periods)]
    if excluded_ids:
        excl = set(excluded_ids)
        before = len(index)
        index = [e for e in index if e["id"] not in excl]
        log.info("intervals.icu: excluded %d activities by id (%d → %d)",
                 before - len(index), before, len(index))

    activities_dir = cache_dir / "activities"
    rows = []
    for e in index:
        fit_path = activities_dir / f"{e['id']}.fit"
        if not fit_path.exists():
            log.warning("intervals.icu: %s in index but file missing, skipping", e["id"])
            continue
        rows.append(
            {
                "strava_id": None,
                "activity_id": f"icu-{e['id']}",
                "date": pd.to_datetime(e["start_date_local"]),
                "type": ACTIVITY_TYPE_ALIASES.get(e.get("type") or "", e.get("type") or ""),
                "name": e.get("name") or "",
                "distance_m": e.get("distance"),
                "moving_time_s": e.get("moving_time"),
                "elevation_gain_m": e.get("total_elevation_gain"),
                "file_path": fit_path,
                "start_lat": None,
                "start_lon": None,
                "gps_spread_m": None,
            }
        )

    if not rows:
        return pd.DataFrame(columns=CANONICAL_COLS)
    df = pd.DataFrame(rows)
    df = _resolve_starts(df, cache_dir)
    log.info("intervals.icu cache: %d activities", len(df))
    return df[CANONICAL_COLS]


def _resolve_starts(df: pd.DataFrame, cache_dir: Path) -> pd.DataFrame:
    """Disk-cached GPS start resolution keyed by activity_id."""
    cache_path = cache_dir / "_gps_cache.json"
    cache = json.loads(cache_path.read_text()) if cache_path.exists() else {}

    starts: list[tuple[float | None, float | None, float | None]] = []
    for aid, fp in tqdm(
        zip(df["activity_id"], df["file_path"], strict=True),
        total=len(df),
        desc="intervals.icu GPS starts",
        unit="run",
    ):
        cached = cache.get(aid)
        if cached is None or cached[0] is None:
            points = parse_track(fp)
            if not points:
                cache[aid] = [None, None, None]
            else:
                lats = [p[0] for p in points]
                lons = [p[1] for p in points]
                mid_lat = (min(lats) + max(lats)) / 2
                spread_m = max(
                    (max(lats) - min(lats)) * 111_000,
                    (max(lons) - min(lons)) * 111_000 * math.cos(math.radians(mid_lat)),
                )
                cache[aid] = [lats[0], lons[0], spread_m]
        lat, lon, spread = cache[aid]
        starts.append((lat, lon, spread))

    cache_path.write_text(json.dumps(cache))
    df["start_lat"] = [s[0] for s in starts]
    df["start_lon"] = [s[1] for s in starts]
    df["gps_spread_m"] = [s[2] for s in starts]
    return df
