"""Everything about one activity, for the detail panel."""

from __future__ import annotations

from typing import TYPE_CHECKING

from heatmap import records
from heatmap.admin import list_activities
from heatmap.route_store import RouteStore
from heatmap.route_store import read_route

if TYPE_CHECKING:
    from heatmap.config import Config

# The panel's map needs no more detail than this.
MAX_POINTS = 1500
PLACES = ["Best", "2nd best", "3rd best", "4th best", "5th best"]


def build(config: Config, activity_id: str) -> dict | None:
    """activity_id as on the map: "strava-123" or "garmin-456". None if unknown."""
    source, _, number = activity_id.partition("-")
    row = next((r for r in list_activities(config) if r["source"] == source and r["id"] == number), None)
    if row is None:
        return None
    store = RouteStore(config.route_dir())
    stats = store.stats(row["route"]) or {}
    points = read_route(store.path(row["route"]))
    if len(points) > MAX_POINTS:
        step = len(points) / MAX_POINTS
        points = [points[int(i * step)] for i in range(MAX_POINTS)] + [points[-1]]
    metres = row["distance_m"] or stats.get("gps_m") or 0
    secs = row["moving_time_s"] or stats.get("secs") or 0
    temp = records._temperature(row, stats)  # noqa: SLF001
    return {
        "id": number,
        "source": source,
        "name": row["name"],
        "type": row["type"],
        "colour": records.build_colours().get(row["type"], "#db2777"),
        "date": row["date"],
        "km": round(metres / 1000, 2),
        "secs": secs,
        "elev": row["elevation_gain_m"],
        "hr": stats.get("hr"),
        "temp": temp["temp"],
        "temp_from": temp["temp_from"],
        "on_map": not row["reason"],
        "reason": row["reason"],
        "points": [[round(p[0], 5), round(p[1], 5)] for p in points],
        "splits": stats.get("splits") or [],
        "rest": stats.get("rest"),
        "elev_profile": stats.get("elev") or [],
        "hr_profile": stats.get("hrp") or [],
        "has_detail": "dv" in stats,
        "records": _records_held(config, source, number),
        "new_days": config.new_record_days,
    }


def _records_held(config: Config, source: str, number: str) -> list[dict]:
    """Places this activity holds on the Records page, like "2nd best 5 km"."""
    try:
        data = records.build(config)
    except Exception:  # noqa: BLE001
        return []
    held = []
    for effort in data["efforts"]:
        for place, top in enumerate(effort["top"]):
            if top["source"] == source and top["id"] == number:
                held.append({"text": f"{PLACES[place]} {effort['name']}", "date": top["date"]})
    for item in data["longest"]:
        a = item["activity"]
        if a["source"] == source and a["id"] == number:
            held.append({"text": item["label"], "date": a["date"]})
    return held
