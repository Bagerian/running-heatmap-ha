"""Keeps only what the map needs from each activity: its route line.

A watch file holds heart rate, power and much more, typically 100 to 500 kB.
The route alone is a few kB. So every file is read once, its route is stored,
and the file is deleted. An activity without GPS leaves only its name in the
index, so it is never downloaded or read again. The same goes for one the
user deleted, which keeps its date, name and type so it can be listed.
"""

from __future__ import annotations

import json
import logging
import math
import zlib
from pathlib import Path

import numpy as np

from heatmap import effort_stats
from heatmap.parsers import read_track

log = logging.getLogger(__name__)

# A route is too short when it stays within MIN_EXTENT_M and is shorter than
# MIN_PATH_M, or stays within JITTER_M however long it is: usually an indoor
# session where the GPS wandered. Such routes are kept but left off the map,
# and the user can include them one by one. The path length lets a real walk
# that went there and back through.
MIN_EXTENT_M = 200.0
MIN_PATH_M = 400.0
JITTER_M = 100.0

OK, NO_GPS, SHORT, UNREADABLE, DELETED = "ok", "no_gps", "short", "unreadable", "deleted"


class RouteStore:
    """Index: name → [start lat, start lon, extent in m], [] without GPS,
    {"short": [...]} for a route too small to show unless the user includes it,
    or {"deleted": {date, name, type}} for one the user deleted."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        try:
            self._index: dict[str, list[float]] = json.loads((folder / "index.json").read_text())
        except (OSError, ValueError):
            self._index = {}
        try:
            self._stats: dict[str, dict] = json.loads((folder / "stats.json").read_text())
        except (OSError, ValueError):
            self._stats = {}
        self._unsaved = 0

    def path(self, name: str) -> Path:
        return self.folder / f"{name}.route"

    def state(self, name: str) -> str | None:
        """OK, NO_GPS, SHORT, DELETED, or None when the activity hasn't been read yet."""
        meta = self._index.get(name)
        if meta is None:
            return None
        if isinstance(meta, dict):
            if "short" not in meta:
                return DELETED
            return SHORT if self.path(name).exists() else None
        if not meta:
            return NO_GPS
        return OK if self.path(name).exists() else None

    def start(self, name: str) -> list[float]:
        return self._index[name]

    def stats(self, name: str) -> dict | None:
        """Best efforts and the like, or None when not worked out yet."""
        s = self._stats.get(name)
        return s if s and s.get("v") == effort_stats.VERSION else None

    def names(self) -> list[str]:
        return list(self._index)

    def add(self, name: str, raw: Path, *, delete: bool = True) -> str:
        """Take the route out of a track file, then delete the file.

        A file that can't be read is kept, so a later version can try again.
        """
        try:
            points = read_track(raw)
        except Exception as err:  # noqa: BLE001
            log.warning("%s could not be read: %s", raw.name, err)
            return UNREADABLE
        meta = _meta(points)
        short = bool(meta) and _too_short(points, meta[2])
        self._index[name] = {"short": meta} if short else meta
        if meta:
            self.folder.mkdir(parents=True, exist_ok=True)
            tmp = self.path(name).with_suffix(".tmp")
            tmp.write_bytes(_pack(points))
            tmp.replace(self.path(name))
            self._stats[name] = effort_stats.compute(points)
        else:
            self.path(name).unlink(missing_ok=True)
        self._unsaved += 1
        if self._unsaved >= 25:  # noqa: PLR2004
            self.save()
        if delete:
            raw.unlink(missing_ok=True)
        return SHORT if short else OK if meta else NO_GPS

    def complete(self, name: str) -> bool:
        """Whether the stats include everything the current version shows."""
        s = self.stats(name)
        return bool(s) and s.get("dv") == effort_stats.DETAIL_VERSION

    def needs_stats(self, prefix: str) -> int:
        """How many stored routes of a source still lack (some of) their stats."""
        return sum(1 for n in self._index if n.startswith(prefix) and self.state(n) == OK and not self.complete(n))

    def include(self, name: str) -> bool:
        """Put a route that was too short on the map after all."""
        if self.state(name) != SHORT:
            return False
        self._index[name] = self._index[name]["short"]
        return True

    def recheck_short(self) -> int:
        """Look at the routes left out as too short again, after the rule changed."""
        freed = 0
        for name in self.short():
            meta = self._index[name]["short"]
            points = read_route(self.path(name))
            if points and not _too_short(points, meta[2]):
                self._index[name] = meta
                freed += 1
        if freed:
            log.info("%d routes are no longer too short", freed)
        return freed

    def short(self) -> list[str]:
        """Names of the routes left out for being too short."""
        return [n for n in self._index if self.state(n) == SHORT]

    def delete(self, name: str, info: dict) -> None:
        """Drop the route for good: it is never read or downloaded again."""
        self.forget(name)
        self._index[name] = {"deleted": info}

    def deleted(self) -> dict[str, dict]:
        """Name → {date, name, type} of every activity the user deleted."""
        return {n: m["deleted"] for n, m in self._index.items() if isinstance(m, dict) and "deleted" in m}

    def forget(self, name: str) -> None:
        self._index.pop(name, None)
        self._stats.pop(name, None)
        self.path(name).unlink(missing_ok=True)

    def save(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / "index.json.tmp"
        tmp.write_text(json.dumps(self._index, separators=(",", ":")))
        tmp.replace(self.folder / "index.json")
        tmp = self.folder / "stats.json.tmp"
        tmp.write_text(json.dumps(self._stats, separators=(",", ":")))
        tmp.replace(self.folder / "stats.json")
        self._unsaved = 0


def _meta(points: list[list]) -> list[float]:
    if not points:
        return []
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    mid = math.radians((min(lats) + max(lats)) / 2)
    extent = max(max(lats) - min(lats), (max(lons) - min(lons)) * math.cos(mid)) * 111_000
    return [round(lats[0], 6), round(lons[0], 6), round(extent)]


def _too_short(points: list[list], extent: float) -> bool:
    return extent < JITTER_M or (extent < MIN_EXTENT_M and _path_m(points) < MIN_PATH_M)


def _path_m(points: list[list]) -> float:
    """Length of the route in metres."""
    if len(points) < 2:  # noqa: PLR2004
        return 0.0
    p = np.radians(np.array([[q[0], q[1]] for q in points], dtype=float))
    dlat = np.diff(p[:, 0])
    dlon = np.diff(p[:, 1]) * np.cos((p[1:, 0] + p[:-1, 0]) / 2)
    return float(np.hypot(dlat, dlon).sum() * 6_371_000)


def _pack(points: list[list]) -> bytes:
    """Positions to 0.1 m, stored as the small steps between them."""
    fixed = np.round(np.array([[p[0], p[1]] for p in points]) * 1e6).astype("<i4")
    return zlib.compress(np.diff(fixed, axis=0, prepend=np.zeros((1, 2), "<i4")).astype("<i4").T.tobytes(), 9)


def read_route(path: Path) -> list[list[float]]:
    """[[lat, lon], …] of a stored route. Empty when missing or damaged."""
    try:
        steps = np.frombuffer(zlib.decompress(path.read_bytes()), "<i4").reshape(2, -1).T
    except (OSError, ValueError, zlib.error):
        return []
    return (np.cumsum(steps, axis=0) / 1e6).tolist()
