"""Checks of both imports, shown on the Import test page. They change nothing.

Strava: which export was found, whether it was read, and what it held.
Garmin: asks what Garmin has from the last year and says, for every activity,
what the app does with it.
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
from heatmap.route_store import SHORT
from heatmap.route_store import OK
from heatmap.route_store import RouteStore
from heatmap.sources import garmin as garmin_source
from heatmap.sources import strava_export
from heatmap.sources.strava_csv import read_activities

if TYPE_CHECKING:
    from collections.abc import Callable

    from heatmap.config import Config

DAYS = 365


def garmin(config: Config, say: Callable[[str], None]) -> list[dict]:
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
    first, _ = garmin_source.start_date(cache_dir, strava)
    say(f"✓ Garmin import starts at {first}")

    try:
        with garmin_source.GarminClient(key) as client:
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
    index = {e["id"]: e for e in garmin_source.read_index(config.resolved_garmin_cache_dir())}
    rows = []
    for a in raw:
        e = garmin_source.to_entry(a)
        if not e["start_local"]:
            continue
        state = store.state(garmin_source.route_name(e["id"]))
        if e["id"] in excluded:
            result = "Excluded by you"
        elif garmin_source.in_strava(e, strava):
            result = "Already in your Strava export"
        elif state == SHORT:
            result = SHORT_TEXT
        elif state == NO_GPS or index.get(e["id"], {}).get("skip") or garmin_source.has_no_gps(a):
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


def _indoor(a: dict) -> bool:
    key = str((a.get("activityType") or {}).get("typeKey") or "")
    return any(word in key for word in ("indoor", "treadmill", "virtual", "trainer"))


def _try_download(client: garmin_source.GarminClient, raw: list[dict], say: Callable[[str], None]) -> None:
    sample = next((a for a in raw if not garmin_source.has_no_gps(a) and not _indoor(a)), None)
    if sample is None:
        say("– No activity with GPS to try a download with")
        return
    data = client.download(str(sample["activityId"]))
    track = garmin_source.unpack(data)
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


def strava(config: Config) -> list[str]:
    """What the app knows about the Strava export, line by line."""
    import ha_options  # noqa: PLC0415  (app-level module)

    lines = []
    folders = dict.fromkeys((ha_options.SHARE_DIR, ha_options.SHARE_DIR_ALT))
    newest = ha_options._newest_export()  # noqa: SLF001
    if newest is None:
        where = " or ".join(f"share/{p.name}" for p in folders)
        lines.append(f"– No Strava export in {where}")
    else:
        src, stamp = newest
        size = src.stat().st_size / 2**20
        when = date.fromtimestamp(src.stat().st_mtime)
        lines.append(f"✓ Found {src.parent.name}/{src.name} ({size:.0f} MB, copied {when})")
        stamp_path = ha_options.DATA_ROOT / "strava_import.txt"
        read = stamp_path.exists() and stamp_path.read_text() == stamp
        lines.append("✓ It has been read" if read else "– Not read yet. Press Update now.")

    csv = config.resolved_activities_dir() / "activities.csv"
    if not csv.exists():
        lines.append("– No Strava activities stored")
        return lines
    try:
        df = read_activities(config.resolved_activities_dir())
    except Exception as err:  # noqa: BLE001
        return [*lines, f"✗ Stored export can't be read: {err}"]
    store = RouteStore(config.route_dir())
    states = Counter(store.state(strava_export.route_name(f)) for f in df["Filename"])
    waiting = len(list((config.resolved_activities_dir() / "activities").glob("*")))
    lines.append(f"✓ {len(df)} activities with a file in the export")
    lines.append(f"✓ {states[OK]} with GPS, kept as routes")
    lines.append(f"✓ {states[NO_GPS]} without GPS, left out")
    if states[SHORT]:
        lines.append(f"✓ {states[SHORT]} too short to map (under 200 m), left out")
    other = len(df) - states[OK] - states[NO_GPS] - states[SHORT]
    if other:
        lines.append(f"✗ {other} not read: {waiting} files could not be read")
    with_gps = df[[store.state(strava_export.route_name(f)) == OK for f in df["Filename"]]]
    if not with_gps.empty:
        lines.append(f"✓ From {with_gps['Activity Date'].min().date()} to {with_gps['Activity Date'].max().date()}")
    if newest is not None and not other:
        lines.append("✓ Everything is stored, so the ZIP can be deleted")
    return lines


def left_out(config: Config) -> list[dict]:
    """Activities that aren't on the map: no GPS, too short, excluded or deleted."""
    store = RouteStore(config.route_dir())
    rows = []
    excluded = set(config.all_excluded_strava_ids())
    folder = config.resolved_activities_dir()
    if (folder / "activities.csv").exists():
        try:
            df = read_activities(folder)
        except Exception:  # noqa: BLE001
            df = None
        for _, r in (df.iterrows() if df is not None else []):
            name = strava_export.route_name(r["Filename"])
            state = store.state(name)
            if state == SHORT:
                rows.append(_short(_left(r["Activity Date"], r["Activity Name"], r["Activity Type"], "Strava", False), name))
            elif state == NO_GPS or str(r["Activity ID"]) in excluded:
                rows.append(_left(r["Activity Date"], r["Activity Name"], r["Activity Type"], "Strava", state == NO_GPS))
    excluded = set(config.all_excluded_garmin_ids())
    for e in garmin_source.read_index(config.resolved_garmin_cache_dir()):
        name = garmin_source.route_name(e["id"])
        if store.state(name) == SHORT:
            rows.append(_short(_left(e["start_local"], e.get("name"), e.get("type"), "Garmin", False), name))
        elif e.get("skip") or e["id"] in excluded:
            rows.append(_left(e["start_local"], e.get("name"), e.get("type"), "Garmin", bool(e.get("skip"))))
    for d in store.deleted().values():
        row = _left(d["date"], d["name"], d["type"], d["source"].title(), False)
        rows.append(row | {"reason": "Deleted by you", "restore": {"source": d["source"], "id": d["id"]}})
    return sorted(rows, key=lambda r: r["date"], reverse=True)


SHORT_TEXT = "Too short (under 200 m)"


def _short(row: dict, route: str) -> dict:
    """A route the user can include, though it is small."""
    return row | {"reason": SHORT_TEXT, "include": route}


def _left(when: object, name: object, kind: object, source: str, no_gps: bool) -> dict:  # noqa: FBT001
    return {
        "date": str(when)[:16].replace("T", " "),
        "name": "" if name is None or name != name else str(name),
        "type": "" if kind is None or kind != kind else str(kind),
        "source": source,
        "reason": "No GPS" if no_gps else "Excluded by you",
    }
