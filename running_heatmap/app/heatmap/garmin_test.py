"""Temporary check of the Garmin connection, shown on its own page.

Asks Garmin what it has from the last year and says, for every activity, what
the app does with it. Changes nothing.
"""

from __future__ import annotations

import os
import tempfile
from collections import Counter
from datetime import date
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from heatmap.parsers import read_track
from heatmap.route_store import NO_GPS
from heatmap.route_store import OK
from heatmap.route_store import RouteStore
from heatmap.sources import garmin
from heatmap.sources import strava_export

if TYPE_CHECKING:
    from collections.abc import Callable

    from heatmap.config import Config

DAYS = 365


def run(config: Config, say: Callable[[str], None]) -> list[dict]:
    """Run the check, reporting line by line. Returns one row per activity."""
    key = os.environ.get("GARMIN_API_KEY")
    if not key:
        say("✗ No Garmin API key. Enter it in the Configuration tab, save, and restart the app.")
        return []
    say(f"✓ API key found ({len(key)} characters)")

    cache_dir = config.resolved_garmin_cache_dir()
    strava = strava_export.start_times(config)
    if strava is None or strava.empty:
        say("– No Strava export, so Garmin import starts 30 days back")
    else:
        say(f"✓ Strava export: {len(strava)} activities, newest {strava.max().date()}")
    first, _ = garmin.start_date(cache_dir, strava)
    say(f"✓ Garmin import starts at {first}")

    try:
        with garmin.GarminClient(key) as client:
            client.connect()
            say("✓ Garmin accepted the key")
            newest = client.list_page(0)
            say(f"✓ Newest page: {len(newest)} activities" if newest else "✗ Garmin lists no activities at all")
            raw = client.list_activities(date.today() - timedelta(days=DAYS))
            say(f"✓ Garmin lists {len(raw)} activities in the last {DAYS} days ({client.pages} pages read)")
            rows = _explain(raw, config, strava, first)
            _try_download(client, raw, say)
    except httpx.HTTPStatusError as err:
        say(f"✗ Garmin answered {err.response.status_code} for {err.request.url.path}")
        return []
    except Exception as err:  # noqa: BLE001
        say(f"✗ {type(err).__name__}: {err}")
        return []

    missed = {str(a["activityId"]) for a in newest} - {r["id"] for r in rows}
    missed_recent = [
        a for a in newest if str(a["activityId"]) in missed and _day(a) >= date.today() - timedelta(days=DAYS)
    ]
    if missed_recent:
        say(f"✗ {len(missed_recent)} recent activities are missing from the date search")
    say("")
    say("What happens to them:")
    for result, n in Counter(r["result"] for r in rows).most_common():
        say(f"  {n} × {result}")
    say("")
    say("Types: " + ", ".join(f"{k} {n}" for k, n in Counter(r["garmin_type"] for r in rows).most_common()))
    if raw:
        say("Fields: " + ", ".join(sorted(k for k, v in raw[0].items() if v is not None)))
    return rows


def _day(a: dict) -> date:
    return date.fromisoformat(str(a.get("startTimeLocal") or a.get("startTimeGMT"))[:10])


def _explain(raw: list[dict], config: Config, strava: object, first: date) -> list[dict]:
    shown = {str(getattr(t, "value", t)) for t in next(iter(config.resolved_profiles().values()))}
    excluded = set(config.all_excluded_garmin_ids())
    store = RouteStore(config.route_dir())
    index = {e["id"]: e for e in garmin.read_index(config.resolved_garmin_cache_dir())}
    rows = []
    for a in raw:
        e = garmin.to_entry(a)
        if not e["start_local"]:
            continue
        state = store.state(garmin.route_name(e["id"]))
        if e["id"] in excluded:
            result = "Excluded by you"
        elif garmin.in_strava(e, strava):
            result = "Already in your Strava export"
        elif state == NO_GPS or index.get(e["id"], {}).get("skip") or garmin.has_no_gps(a):
            result = "No GPS, left out"
        elif shown and e["type"] not in shown:
            result = f"{e['type']}: type turned off"
        elif state == OK:
            result = "On the map"
        elif _day(a) < first:
            result = f"Before the start date ({first})"
        elif e["id"] in index:
            result = "Downloaded, but the file could not be read"
        else:
            result = "Not imported yet (press Update now)"
        rows.append(
            {
                "id": e["id"],
                "date": e["start_local"][:16].replace("T", " "),
                "name": e["name"],
                "garmin_type": str((a.get("activityType") or {}).get("typeKey") or "unknown"),
                "km": round((e["distance"] or 0) / 1000, 1),
                "result": result,
            }
        )
    return rows


def _try_download(client: garmin.GarminClient, raw: list[dict], say: Callable[[str], None]) -> None:
    sample = next((a for a in raw if not garmin.has_no_gps(a)), None)
    if sample is None:
        say("– No activity with GPS to try a download with")
        return
    data = client.download(str(sample["activityId"]))
    track = garmin.unpack(data)
    if track is None:
        say(f"✗ Test download: {len(data)} bytes, but no activity file in it (starts with {data[:4]!r})")
        return
    suffix, content = track
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"test{suffix}"
        path.write_bytes(content)
        points = read_track(path)
    mark = "✓" if points else "✗"
    say(f"{mark} Test download: {suffix[1:].upper()} file, {len(content) // 1024} kB, {len(points)} GPS points")
