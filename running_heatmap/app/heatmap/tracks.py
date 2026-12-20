from __future__ import annotations

import gzip
import json
import logging
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from tqdm import tqdm

from heatmap.parsers import parse_track

if TYPE_CHECKING:
    from pathlib import Path

    import pandas as pd

log = logging.getLogger(__name__)

# Each point: [lat, lon, speed_ms, hr_bpm, alt_m, elapsed_s, cadence_spm, power_w, temperature_c]
_EPOCH = date(1970, 1, 1)


@dataclass
class Track:
    activity_id: str
    activity_type: str
    label: str
    date_days: int  # days since 1970-01-01, for per-pixel max-date tiles
    distance_m: float | None
    moving_time_s: float | None
    elevation_gain_m: float | None
    points: list[list]


class CachedTrack(Track):
    """Track whose points are read from disk on each access.

    Holding every GPS point of every activity in memory takes gigabytes, which
    small Home Assistant devices do not have. Callers use one track at a time,
    so only one activity's points are ever loaded.
    """

    def __init__(self, cache_file: Path, n_points: int, **kwargs: object) -> None:
        self._cache_file = cache_file
        self.n_points = n_points
        super().__init__(points=None, **kwargs)

    @property
    def points(self) -> list[list]:
        return _read_points(self._cache_file) or []

    @points.setter
    def points(self, value: object) -> None:
        pass  # always read from the cache file


def _read_points(cache_file: Path) -> list[list] | None:
    """Cached points, or None when the entry is missing or unreadable."""
    try:
        with gzip.open(cache_file, "rt", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, EOFError, ValueError):
        return None


def _write_points(cache_file: Path, points: list[list]) -> None:
    tmp = cache_file.with_name(cache_file.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", compresslevel=3) as fh:
        json.dump(points, fh, separators=(",", ":"))
    tmp.replace(cache_file)


def track_cache_file(cache_dir: Path, basename: str) -> Path:
    return cache_dir / f"{basename}.json.gz"


def load_tracks(
    runs: pd.DataFrame,
    cache_dir: Path,
) -> list[Track]:
    """Parse track files (FIT / GPX / TCX) with per-activity disk caching.

    Cache files are named after the track file so the same cache works for
    strava_export + intervals.icu sources.
    """
    cache_dir.mkdir(parents=True, exist_ok=True)

    tracks: list[Track] = []
    total_pts = 0
    for _, row in tqdm(runs.iterrows(), total=len(runs), desc="Loading tracks", unit="run"):
        fp = row["file_path"]
        cache_file = track_cache_file(cache_dir, fp.name)

        points = _read_points(cache_file)
        if points is None:
            points = parse_track(fp)
            _write_points(cache_file, points)
        if not points:
            continue

        total_pts += len(points)
        tracks.append(
            CachedTrack(
                cache_file,
                len(points),
                activity_id=str(row["activity_id"]),
                activity_type=str(row["type"]),
                label=f"{row['date'].date()} {row['name']}",
                date_days=(row["date"].date() - _EPOCH).days,
                distance_m=row.get("distance_m"),
                moving_time_s=row.get("moving_time_s"),
                elevation_gain_m=row.get("elevation_gain_m"),
            )
        )

    log.info("Loaded %d tracks, %s GPS points", len(tracks), f"{total_pts:,}")
    return tracks
