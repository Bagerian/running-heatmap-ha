"""Personal records, speed stats, charts and fun facts for the Records page.

Uses every activity that is on the map. Records are for runs only.
"""

from __future__ import annotations

from collections import Counter
from collections import defaultdict
from datetime import date
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

from heatmap import layer_panel
from heatmap.admin import list_activities
from heatmap.effort_stats import DISTANCES
from heatmap.route_store import RouteStore

if TYPE_CHECKING:
    from heatmap.config import Config

RUN_TYPES = {"Run", "Trail Run"}
TOP = 5

# World-record speeds in m/s. Anything faster is a GPS glitch, not a record.
_LIMIT = {
    "100 m": 10.5, "400 m": 9.3, "0.5 mile": 8.0, "1 km": 7.6, "1 mile": 7.3, "2 km": 7.0,
    "5 km": 6.6, "10 km": 6.4, "12 km": 6.3, "15 km": 6.2, "Half marathon": 6.1, "Marathon": 5.9,
}  # fmt: skip
_TOP_SPEED_LIMIT = {"Walk": 4.0, "Hike": 4.0}  # anything else on foot: 10.5, bikes: 25
_BIKES = {"Ride", "Mountain Bike Ride", "Gravel Ride", "Virtual Ride"}

_BANDS = [(0, 5), (5, 10), (10, 15), (15, 21.1), (21.1, 1000)]
_LENGTHS = [
    (0, 3),
    (3, 5),
    (5, 8),
    (8, 10),
    (10, 15),
    (15, 21.1),
    (21.1, 42.2),
    (42.2, 1000),
]


def build(config: Config) -> dict:
    acts = activities(config)
    runs = [a for a in acts if a["run"]]
    since = date.fromisoformat(f"{config.records_from}-01") if config.records_from else date.min
    recent = [a for a in acts if a["day"] >= since]
    recent_runs = [a for a in recent if a["run"]]
    return {
        "records_from": config.records_from,
        "new_days": config.new_record_days,
        "count": len(acts),
        "runs": len(runs),
        "without_times": sum(1 for a in recent_runs if not a["stats"].get("best")),
        "goals": _goals(config, runs),
        "efforts": _efforts(recent_runs),
        "longest": _longest(runs),
        "speed": _speed(recent, recent_runs),
        "fun": _fun(acts, runs),
        "charts": _charts(acts, recent_runs),
        "colours": build_colours(),
    }


def build_colours() -> dict:
    """Route colour of each activity type, as on the map."""
    return {kind: colour for kind, _, colour in layer_panel.ROUTE_TYPES}


def activities(config: Config) -> list[dict]:
    """Every activity on the map, oldest first, with its stored stats."""
    store = RouteStore(config.route_dir())
    acts = []
    for r in list_activities(config):
        if r["reason"]:
            continue
        stats = store.stats(r["route"]) or {}
        start = datetime.fromisoformat(r["date"])
        metres = r["distance_m"] or stats.get("gps_m") or 0
        secs = r["moving_time_s"] or stats.get("secs") or 0
        acts.append(
            {
                "id": r["id"],
                "source": r["source"],
                "route": r["route"],
                "name": r["name"],
                "type": r["type"],
                "start": start,
                "day": start.date(),
                "km": metres / 1000,
                "secs": secs,
                "elev": r["elevation_gain_m"] or 0,
                "stats": stats,
                "run": r["type"] in RUN_TYPES,
                **_temperature(r, stats),
            }
        )
    acts.sort(key=lambda a: a["start"])
    return acts


def _goals(config: Config, runs: list[dict], today: date | None = None) -> dict | None:
    """Progress towards the goals set in the options. Runs only. None without goals."""
    targets = {
        "year_km": config.goal_year_km, "month_km": config.goal_month_km,
        "week_km": config.goal_week_km, "week_runs": config.goal_week_runs,
    }  # fmt: skip
    if not any(targets.values()):
        return None
    today = today or date.today()
    week_start = today - timedelta(days=today.weekday())
    this_year = [a for a in runs if a["day"].year == today.year]
    by_day: dict[int, float] = defaultdict(float)
    for a in this_year:
        by_day[a["day"].timetuple().tm_yday] += a["km"]
    total, cumulative = 0.0, []
    for day in range(1, today.timetuple().tm_yday + 1):
        total += by_day.get(day, 0.0)
        cumulative.append(round(total, 2))
    return {
        "targets": targets,
        "today": today.isoformat(),
        "days_in_year": date(today.year, 12, 31).timetuple().tm_yday,
        "year_km": round(total, 1),
        "cumulative": cumulative,
        "month_km": round(sum(a["km"] for a in this_year if a["day"].month == today.month), 1),
        "week_km": round(sum(a["km"] for a in runs if a["day"] >= week_start), 1),
        "week_runs": sum(1 for a in runs if a["day"] >= week_start),
    }


def _temperature(row: dict, stats: dict) -> dict:
    """Temperature for one activity and where it came from.

    The weather Strava looked up comes first: watches read warm from body heat.
    Then the average the watch recorded in the track file, then the one Strava
    lists for it.
    """
    for value, source in (
        (row.get("temp_weather"), "weather"),
        ((stats.get("temp") or [None, None, None])[2], "watch"),
        (row.get("temp_watch"), "watch"),
    ):
        if value is not None:
            return {"temp": round(value, 1), "temp_from": source}
    return {"temp": None, "temp_from": None}


def _ref(a: dict, **extra: object) -> dict:
    return {
        "id": a["id"],
        "source": a["source"],
        "name": a["name"],
        "type": a["type"],
        "date": a["start"].isoformat(timespec="minutes"),
        **extra,
    }


# Slower than this is walking breaks, not a best effort.
_SLOWEST_PACE = 15 * 60


def _best(a: dict, name: str) -> float | None:
    """A believable best effort, or None.

    GPS can make a route look longer than it was, or jump ahead for a moment,
    so efforts longer than the activity, faster than the world record or
    slower than 15 min/km are left out. A top speed must also fit the same
    run's 400 m.
    """
    best = a["stats"].get("best", {})
    secs, metres = best.get(name), DISTANCES[name]
    if not secs or metres / secs > _LIMIT[name] or secs / metres * 1000 > _SLOWEST_PACE:
        return None
    if a["km"] and metres > a["km"] * 1000 * 1.05:  # noqa: PLR2004
        return None
    if name == "100 m":
        lap = best.get("400 m")
        if not lap or metres / secs > 1.35 * 400 / lap:  # noqa: PLR2004
            return None
    return secs


def _top_speed(a: dict, kind: str) -> float | None:
    """Time for the fastest believable 100 m of any activity type."""
    if kind not in _BIKES and kind not in _TOP_SPEED_LIMIT:
        return _best(a, "100 m")
    best = a["stats"].get("best", {})
    secs, lap = best.get("100 m"), best.get("400 m")
    limit = 25.0 if kind in _BIKES else _TOP_SPEED_LIMIT[kind]
    if not secs or not lap or 100 / secs > limit or 100 / secs > 1.35 * 400 / lap:  # noqa: PLR2004
        return None
    return secs


def _efforts(runs: list[dict]) -> list[dict]:
    out = []
    for name, metres in DISTANCES.items():
        if name == "100 m":
            continue
        found = sorted(
            ((s, a) for a in runs if (s := _best(a, name))), key=lambda x: x[0]
        )
        out.append(
            {
                "name": name,
                "metres": metres,
                "top": [
                    _ref(a, secs=s, pace=s / metres * 1000) for s, a in found[:TOP]
                ],
            }
        )
    return out


def _longest(runs: list[dict]) -> list[dict]:
    out = []
    for label, key, unit in (
        ("Longest run", "km", "km"),
        ("Longest time on feet", "secs", "s"),
        ("Most climbing", "elev", "m"),
    ):
        best = max(runs, key=lambda a: a[key], default=None)
        if best and best[key]:
            out.append(
                {
                    "label": label,
                    "value": best[key],
                    "unit": unit,
                    "activity": _ref(best, km=best["km"], secs=best["secs"], elev=best["elev"]),
                }
            )
    return out


def _speed(acts: list[dict], runs: list[dict]) -> dict:
    top = sorted(((s, a) for a in runs if (s := _best(a, "100 m"))), key=lambda x: x[0])
    fastest_pace = sorted(
        ((a["secs"] / a["km"], a) for a in runs if a["km"] >= 5 and a["secs"]),
        key=lambda x: x[0],  # noqa: PLR2004
    )
    timed = [a for a in runs if a["secs"] and a["km"]]
    bands = []
    for lo, hi in _BANDS:
        inside = [a for a in runs if lo <= a["km"] < hi and a["secs"]]
        if inside:
            km = sum(a["km"] for a in inside)
            bands.append(
                {
                    "from": lo,
                    "to": hi,
                    "runs": len(inside),
                    "pace": sum(a["secs"] for a in inside) / km,
                }
            )
    by_type = []
    for kind in sorted({a["type"] for a in acts}):
        group = [a for a in acts if a["type"] == kind and a["secs"]]
        if not group:
            continue
        tops = [100 / s for a in group if (s := _top_speed(a, kind))]
        km = sum(a["km"] for a in group)
        hours = sum(a["secs"] for a in group) / 3600
        by_type.append(
            {
                "type": kind,
                "count": len(group),
                "avg_kmh": km / hours if hours else 0,
                "top_kmh": max(tops) * 3.6 if tops else None,
            }
        )
    return {
        "top_speed": [_ref(a, secs=s, kmh=100 / s * 3.6) for s, a in top[:TOP]],
        "fastest_pace": [_ref(a, pace=p, km=a["km"]) for p, a in fastest_pace[:TOP]],
        "pace_by_length": bands,
        "usual_pace": sum(a["secs"] for a in timed) / sum(a["km"] for a in timed) if timed else None,
        "by_type": by_type,
    }


def _fun(acts: list[dict], runs: list[dict]) -> dict:
    if not acts:
        return {}
    days = sorted({a["day"] for a in acts})

    streak = _longest_streak(days, timedelta(days=1))
    weeks = sorted({d - timedelta(days=d.weekday()) for d in days})
    week_streak = _longest_streak(weeks, timedelta(weeks=1))
    km_week: dict[date, float] = defaultdict(float)
    km_month: dict[str, float] = defaultdict(float)
    for a in acts:
        km_week[a["day"] - timedelta(days=a["day"].weekday())] += a["km"]
        km_month[a["day"].strftime("%Y-%m")] += a["km"]
    big_week = max(km_week.items(), key=lambda kv: kv[1])
    big_months = sorted(km_month.items(), key=lambda kv: kv[1], reverse=True)[:3]

    minutes = [(a["start"].hour * 60 + a["start"].minute, a) for a in runs]
    finishes = [
        (
            (a["start"] + timedelta(seconds=a["secs"]))
            - a["start"].replace(hour=0, minute=0)
        ).total_seconds()
        / 60
        for a in runs
    ]
    latest = max(zip(finishes, runs, strict=True), key=lambda x: x[0], default=None)
    earliest = min(minutes, key=lambda x: x[0], default=None)

    lengths = Counter(round(a["km"]) for a in runs if a["km"] >= 1)
    with_temp = [a for a in acts if a["temp"] is not None]
    cold = min(with_temp, key=lambda a: a["temp"], default=None)
    hot = max(with_temp, key=lambda a: a["temp"], default=None)
    with_hr = [a for a in runs if a["stats"].get("hr")]

    def when(a: dict) -> dict:
        return _ref(a)

    return {
        "km_all": sum(a["km"] for a in acts),
        "km_runs": sum(a["km"] for a in runs),
        "climb_m": sum(a["elev"] for a in acts),
        "secs": sum(a["secs"] for a in acts),
        "streak_days": streak,
        "streak_weeks": week_streak,
        "biggest_week": {"start": big_week[0].isoformat(), "km": big_week[1]},
        "biggest_months": [{"month": m, "km": km} for m, km in big_months],
        "earliest_start": {"minutes": earliest[0], "activity": when(earliest[1])}
        if earliest
        else None,
        "latest_finish": {"minutes": latest[0], "activity": when(latest[1])}
        if latest
        else None,
        "weekdays": Counter(a["start"].strftime("%A") for a in acts).most_common(),
        "usual_km": lengths.most_common(1)[0] if lengths else None,
        "coldest": _ref(cold, temp=cold["temp"], temp_from=cold["temp_from"]) if with_temp else None,
        "hottest": _ref(hot, temp=hot["temp"], temp_from=hot["temp_from"]) if with_temp else None,
        "highest_hr": _ref(
            best := max(with_hr, key=lambda a: a["stats"]["hr"][0]),
            hr=best["stats"]["hr"][0],
        )
        if with_hr
        else None,
    }


def _longest_streak(points: list[date], step: timedelta) -> dict:
    best = (1, points[0], points[0]) if points else (0, None, None)
    run_start = points[0] if points else None
    length = 1
    for prev, cur in zip(points, points[1:], strict=False):
        if cur - prev == step:
            length += 1
        else:
            length, run_start = 1, cur
        if length > best[0]:
            best = (length, run_start, cur)
    return {
        "count": best[0],
        "from": best[1] and best[1].isoformat(),
        "to": best[2] and best[2].isoformat(),
    }


def _months(first: date, last: date) -> list[str]:
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append(f"{y}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)  # noqa: PLR2004
    return out


def _charts(acts: list[dict], recent_runs: list[dict]) -> dict:
    runs = [a for a in acts if a["run"]]
    if not acts:
        return {}
    today = date.today()
    recent = _months(date(today.year - 2, today.month, 1) + timedelta(days=32), today)
    by_month: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for a in acts:
        by_month[a["day"].strftime("%Y-%m")][a["type"]] += a["km"]
    monthly = {"months": recent, "types": {}}
    for kind in sorted({a["type"] for a in acts}):
        monthly["types"][kind] = [round(by_month[m][kind], 1) for m in recent]

    years: dict[int, list] = defaultdict(list)
    totals: dict[int, float] = defaultdict(float)
    for a in acts:
        y = a["day"].year
        totals[y] += a["km"]
        years[y].append([a["day"].timetuple().tm_yday, round(totals[y], 1)])

    progression = {}
    for name in ("1 km", "5 km", "10 km"):
        best, points = None, []
        for a in recent_runs:
            s = _best(a, name)
            if s and (best is None or s < best):
                best = s
                points.append(
                    [a["day"].isoformat(), round(s / DISTANCES[name] * 1000, 1)]
                )
        progression[name] = points

    day_km: dict[str, float] = defaultdict(float)
    for a in acts:
        if (today - a["day"]).days < 371:  # noqa: PLR2004
            day_km[a["day"].isoformat()] += a["km"]

    lengths = []
    for lo, hi in _LENGTHS:
        lengths.append(
            {"from": lo, "to": hi, "runs": sum(1 for a in runs if lo <= a["km"] < hi)}
        )

    return {
        "monthly": monthly,
        "years": {str(y): pts for y, pts in sorted(years.items())},
        "progression": progression,
        "calendar": {
            "today": today.isoformat(),
            "km": {d: round(k, 1) for d, k in day_km.items()},
        },
        "lengths": lengths,
    }
