"""A summary of one year, for the Year in review tab."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from datetime import timedelta
from typing import TYPE_CHECKING

from heatmap import places as places_
from heatmap import records
from heatmap.config import DATA_ROOT
from heatmap.effort_stats import DISTANCES
from heatmap.route_store import OK
from heatmap.route_store import RouteStore
from heatmap.route_store import read_route

if TYPE_CHECKING:
    from heatmap.config import Config

# Points per route in the small map; enough to see its shape.
THUMB_POINTS = 60


def build(config: Config, year: int | None = None) -> dict:
    acts = records.activities(config)
    years = sorted({a["day"].year for a in acts}, reverse=True)
    if not years:
        return {"years": [], "year": None}
    year = year if year in years else years[0]
    this = [a for a in acts if a["day"].year == year]
    runs = [a for a in this if a["run"]]
    months = [0.0] * 12
    for a in this:
        months[a["day"].month - 1] += a["km"]
    biggest = max(range(12), key=lambda m: months[m])
    days = sorted({a["day"] for a in this})
    counts: dict[str, int] = defaultdict(int)
    for a in this:
        counts[a["type"]] += 1
    return {
        "years": years,
        "year": year,
        "km": round(sum(a["km"] for a in this), 1),
        "km_runs": round(sum(a["km"] for a in runs), 1),
        "hours": round(sum(a["secs"] for a in this) / 3600, 1),
        "climb_m": round(sum(a["elev"] for a in this)),
        "count": len(this),
        "types": sorted(counts.items(), key=lambda kv: -kv[1]),
        "active_days": len(days),
        "months": [round(m, 1) for m in months],
        "months_before": _months(acts, year - 1),
        "days": {d.isoformat(): round(km, 1) for d, km in _per_day(this).items()},
        "start_hours": _hours(this),
        "places": _places(config, this),
        "biggest_month": {"month": biggest + 1, "km": round(months[biggest], 1)} if this else None,
        "streak": records._longest_streak(days, timedelta(days=1)),  # noqa: SLF001
        "longest": _longest(runs),
        "best_5k": _best_two_years(acts, year, "5 km"),
        "new_bests": _new_bests(config, acts, year),
        "routes": _routes(config, this),
        "colours": records.build_colours(),
    }


def _months(acts: list[dict], year: int) -> list[float] | None:
    """Distance per month of another year, or None when there were no activities."""
    months = [0.0] * 12
    for a in acts:
        if a["day"].year == year:
            months[a["day"].month - 1] += a["km"]
    return [round(m, 1) for m in months] if any(months) else None


def _per_day(acts: list[dict]) -> dict:
    days: dict = defaultdict(float)
    for a in acts:
        days[a["day"]] += a["km"]
    return days


def _hours(acts: list[dict]) -> list[int]:
    """How many activities started in each hour of the day."""
    hours = [0] * 24
    for a in acts:
        hours[a["start"].hour] += 1
    return hours


def _places(config: Config, acts: list[dict]) -> list[dict]:
    """Where the activities were, most first: name, count and distance."""
    store = RouteStore(config.route_dir())
    with_start = [(a, store.start(a["route"])) for a in acts if store.state(a["route"]) == OK]
    index = places_.group([(s[0], s[1]) for _, s in with_start])
    groups: dict[int, dict] = {}
    for (a, s), i in zip(with_start, index, strict=True):
        g = groups.setdefault(i, {"lat": s[0], "lon": s[1], "names": [], "count": 0, "km": 0.0})
        g["names"].append(a["name"])
        g["count"] += 1
        g["km"] += a["km"]
    ranked = sorted(groups.values(), key=lambda g: -g["count"])
    places_.name_places(ranked[:8], DATA_ROOT / "place_names.json")
    return [
        {"name": g.get("name") or f"Place {i + 1}", "count": g["count"], "km": round(g["km"], 1),
         "lat": round(g["lat"], 3), "lon": round(g["lon"], 3)}
        for i, g in enumerate(ranked[:8])
    ]  # fmt: skip


def _longest(runs: list[dict]) -> dict | None:
    if not runs:
        return None
    a = max(runs, key=lambda a: a["km"])
    return {"km": round(a["km"], 2), "date": a["day"].isoformat()}


def _best_two_years(acts: list[dict], year: int, distance: str) -> dict | None:
    """Fastest time over a distance this year, and the year before for comparison."""

    def best(y: int) -> float | None:
        times = [b for a in acts if a["run"] and a["day"].year == y and (b := records._best(a, distance))]  # noqa: SLF001
        return min(times) if times else None

    now = best(year)
    return {"secs": now, "before": best(year - 1)} if now else None


def _new_bests(config: Config, acts: list[dict], year: int) -> int:
    """How often a run this year beat the best time so far over a distance."""
    since = date.fromisoformat(f"{config.records_from}-01") if config.records_from else date.min
    best: dict[str, float] = {}
    count = 0
    for a in acts:
        if not a["run"] or a["day"] < since:
            continue
        for name in DISTANCES:
            if name == "100 m":  # top speed, not a record on the Records page
                continue
            secs = records._best(a, name)  # noqa: SLF001
            if not secs:
                continue
            if name in best and secs < best[name] and a["day"].year == year:
                count += 1
            best[name] = min(secs, best.get(name, secs))
    return count


def _routes(config: Config, acts: list[dict]) -> list[dict]:
    store = RouteStore(config.route_dir())
    out = []
    for a in acts:
        name = a["route"]
        points = read_route(store.path(name))
        if len(points) < 2:  # noqa: PLR2004
            continue
        step = max(1, len(points) // THUMB_POINTS)
        thin = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
        out.append({"type": a["type"], "points": [[round(p[0], 4), round(p[1], 4)] for p in thin]})
    return out
