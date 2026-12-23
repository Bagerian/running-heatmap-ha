"""Where activities happen: starts close together form a place, with a town name.

The name comes from the activities themselves first: Garmin calls an activity
after its town, like "Kępno Chodzenie". A place that never got such a name is
looked up once on OpenStreetMap (only its rough position, ~1 km), and the
answer is kept so it is never asked again.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from collections import Counter
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

# Starts closer than this are one place.
RADIUS_KM = 30.0
# Words that name the kind of activity or the time of day, never a town.
_NOT_A_PLACE = {
    "bieg", "bieganie", "biegi", "chodzenie", "spacer", "marsz", "wędrówka", "wedrowka", "trucht",
    "rower", "rowerem", "kolarstwo", "jazda", "na", "rowerze", "trail", "górski", "gorski", "przełajowy",
    "run", "running", "walk", "walking", "hike", "hiking", "ride", "cycling", "bike", "treadmill", "trail run",
    "lauf", "laufen", "gehen", "wandern", "radfahren",
    "poranny", "popołudniowy", "popoludniowy", "wieczorny", "nocny", "lunch", "morning", "afternoon", "evening", "night",
    "garmin", "strava", "activity", "aktywność", "aktywnosc",
}  # fmt: skip
LOOKUPS_PER_CALL = 5
_USER_AGENT = "running-heatmap-ha (Home Assistant app; https://github.com/Bagerian/running-heatmap-ha)"


def group(starts: list[tuple[float, float]]) -> list[int]:
    """Index of the place of each start. Places are numbered in order of first use."""
    centres: list[list[float]] = []  # [lat, lon, count]
    out = []
    for lat, lon in starts:
        best = next((i for i, c in enumerate(centres) if _km(lat, lon, c[0], c[1]) < RADIUS_KM), None)
        if best is None:
            centres.append([lat, lon, 0])
            best = len(centres) - 1
        c = centres[best]
        c[0] = (c[0] * c[2] + lat) / (c[2] + 1)
        c[1] = (c[1] * c[2] + lon) / (c[2] + 1)
        c[2] += 1
        out.append(best)
    return out


def town_from_name(name: str | None) -> str | None:
    """'Kępno Chodzenie' → 'Kępno'. None when the name has no town in it."""
    if not name:
        return None
    words = re.sub(r"[,\-–:|0-9]+", " ", name).split()
    while words and words[-1].lower() in _NOT_A_PLACE:
        words.pop()
    if not words or any(w.lower() in _NOT_A_PLACE for w in words) or not words[0][:1].isupper():
        return None
    town = " ".join(words)
    return town if len(town) <= 40 else None  # noqa: PLR2004


def name_places(groups: list[dict], cache_file: Path) -> None:
    """Give every group {lat, lon, names} a "name": from its activities, else looked up."""
    cache = _read(cache_file)
    asked = 0
    for g in groups:
        towns = Counter(t for n in g["names"] if (t := town_from_name(n)))
        if towns:
            g["name"] = towns.most_common(1)[0][0]
            continue
        key = f"{g['lat']:.2f},{g['lon']:.2f}"
        if key not in cache and asked < LOOKUPS_PER_CALL:
            found = _look_up(g["lat"], g["lon"])
            if found is not False:  # a failed lookup is tried again next time
                cache[key] = found
            asked += 1
            time.sleep(1.1)  # OpenStreetMap asks for at most one lookup a second
        g["name"] = cache.get(key)
    if asked:
        cache_file.write_text(json.dumps(cache, ensure_ascii=False, indent=1))


def _look_up(lat: float, lon: float) -> str | None | bool:
    """The town's name, None when OpenStreetMap has none, False when the lookup failed."""
    try:
        r = httpx.get(
            "https://nominatim.openstreetmap.org/reverse",
            params={"lat": f"{lat:.2f}", "lon": f"{lon:.2f}", "zoom": 10, "format": "jsonv2", "accept-language": "pl,en"},
            headers={"User-Agent": _USER_AGENT},
            timeout=6,
        )
        r.raise_for_status()
        a = r.json().get("address", {})
        return a.get("city") or a.get("town") or a.get("village") or a.get("municipality") or a.get("county")
    except Exception as err:  # noqa: BLE001
        log.info("Could not look up a place name: %s", err)
        return False


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    x = math.radians(lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(math.radians(lat2 - lat1), x) * 6371
