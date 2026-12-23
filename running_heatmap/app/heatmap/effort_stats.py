"""Numbers worked out once per activity, while its file is read.

Only these numbers are kept, so records need no original files later:
fastest time over each distance, the two halves, heart rate and temperature,
plus what the activity detail panel shows: the time of every kilometre and
small elevation and heart-rate profiles.
"""

from __future__ import annotations

import math

import numpy as np

VERSION = 1
# Stats without this "dv" are from before the detail panel and get filled in
# when the file can be read again.
DETAIL_VERSION = 1
PROFILE_POINTS = 80

# Name → metres. Names are what the Records page shows.
DISTANCES: dict[str, float] = {
    "100 m": 100,
    "400 m": 400,
    "0.5 mile": 804.672,
    "1 km": 1000,
    "1 mile": 1609.344,
    "2 km": 2000,
    "5 km": 5000,
    "10 km": 10000,
    "12 km": 12000,
    "15 km": 15000,
    "Half marathon": 21097.5,
    "Marathon": 42195,
}

# A jump faster than this between two points is a GPS glitch.
MAX_STEP_SPEED = 15.0
_R = 6_371_000.0


def compute(points: list[list]) -> dict:
    """Stats for one activity. Points: [lat, lon, speed, hr, alt, elapsed_s, cadence, power, temp]."""
    out: dict = {"v": VERSION, "dv": DETAIL_VERSION, "best": {}}
    out.update(_profiles(points))
    hr = [p[3] for p in points if len(p) > 3 and p[3] and p[3] > 0]  # noqa: PLR2004
    if hr:
        out["hr"] = [round(sum(hr) / len(hr)), round(max(hr))]
    temp = [p[8] for p in points if len(p) > 8 and p[8] is not None]  # noqa: PLR2004
    if temp:
        out["temp"] = [round(min(temp), 1), round(max(temp), 1), round(sum(temp) / len(temp), 1)]

    timed = [(p[0], p[1], p[5]) for p in points if len(p) > 5 and p[5] is not None]  # noqa: PLR2004
    lat, lon, t = _clean(timed)
    if len(t) < 2:  # noqa: PLR2004
        return out
    step = _distances(lat, lon)
    cum = np.concatenate(([0.0], np.cumsum(step)))
    total = float(cum[-1])
    out["gps_m"] = round(total)
    out["secs"] = round(float(t[-1] - t[0]))

    for name, metres in DISTANCES.items():
        starts = cum <= total - metres
        if not starts.any():
            break
        finish = np.interp(cum[starts] + metres, cum, t)
        out["best"][name] = round(float((finish - t[starts]).min()), 1)

    if total >= 1000:  # noqa: PLR2004
        half = float(np.interp(total / 2, cum, t) - t[0])
        out["half"] = [round(half), round(float(t[-1] - t[0]) - half)]
        marks = np.interp(np.arange(1000, total + 1e-6, 1000), cum, t)
        out["splits"] = [round(float(s)) for s in np.diff(np.concatenate(([t[0]], marks)))]
        rest = total - 1000 * len(marks)
        if rest >= 50:  # noqa: PLR2004
            out["rest"] = [round(rest), round(float(t[-1] - marks[-1] if len(marks) else t[-1] - t[0]))]
    return out


def _profiles(points: list[list]) -> dict:
    """Elevation and heart rate along the route: [[km, value], …], at most PROFILE_POINTS."""
    pts = [p for p in points if p[0] is not None and p[1] is not None]
    if len(pts) < 2:  # noqa: PLR2004
        return {}
    cum = np.concatenate(([0.0], np.cumsum(_distances(np.array([p[0] for p in pts]), np.array([p[1] for p in pts])))))
    out = {}
    for key, index, digits in (("elev", 4, 0), ("hrp", 3, 0)):
        have = [(c, p[index]) for c, p in zip(cum, pts, strict=True) if len(p) > index and p[index] is not None and (index != 3 or p[index] > 0)]
        if len(have) < 2 or have[-1][0] - have[0][0] < 100:  # noqa: PLR2004
            continue
        at, values = np.array([h[0] for h in have]), np.array([h[1] for h in have], dtype=float)
        grid = np.linspace(at[0], at[-1], min(PROFILE_POINTS, len(have)))
        out[key] = [[round(float(g) / 1000, 2), round(float(v), digits)] for g, v in zip(grid, np.interp(grid, at, values), strict=True)]
    return out


def _clean(timed: list[tuple]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Points in time order, without repeats in time and without GPS jumps."""
    kept: list[tuple] = []
    for lat, lon, t in timed:
        if kept:
            plat, plon, pt = kept[-1]
            if t <= pt:
                continue
            d = float(_distances(np.array([plat, lat]), np.array([plon, lon]))[0])
            if d / (t - pt) > MAX_STEP_SPEED:
                continue
        kept.append((lat, lon, t))
    if not kept:
        return np.array([]), np.array([]), np.array([])
    arr = np.array(kept, dtype=float)
    return arr[:, 0], arr[:, 1], arr[:, 2]


def _distances(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    la, lo = np.radians(lat), np.radians(lon)
    a = np.sin(np.diff(la) / 2) ** 2 + np.cos(la[:-1]) * np.cos(la[1:]) * np.sin(np.diff(lo) / 2) ** 2
    return 2 * _R * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def pace(seconds: float, metres: float) -> float:
    """Seconds per km."""
    return seconds / metres * 1000 if metres else math.inf
