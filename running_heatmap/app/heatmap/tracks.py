from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

from heatmap.route_store import read_route

if TYPE_CHECKING:
    from pathlib import Path

    import pandas as pd

log = logging.getLogger(__name__)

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
    points: list[list]  # [lat, lon, …]


class StoredTrack(Track):
    """Track whose points are read from disk on each access.

    Holding every GPS point of every activity in memory takes gigabytes, which
    small Home Assistant devices do not have. Callers use one track at a time,
    so only one activity's points are ever loaded.
    """

    def __init__(self, path: Path, **kwargs: object) -> None:
        self._path = path
        super().__init__(points=None, **kwargs)

    @property
    def points(self) -> list[list]:
        return read_route(self._path)

    @points.setter
    def points(self, value: object) -> None:
        pass  # always read from the file


def load_tracks(runs: pd.DataFrame) -> list[Track]:
    """One Track per row. `file_path` is the stored route."""
    tracks: list[Track] = [
        StoredTrack(
            row["file_path"],
            activity_id=str(row["activity_id"]),
            activity_type=str(row["type"]),
            label=f"{row['date'].date()} {row['name']}",
            date_days=(row["date"].date() - _EPOCH).days,
            distance_m=row.get("distance_m"),
            moving_time_s=row.get("moving_time_s"),
            elevation_gain_m=row.get("elevation_gain_m"),
        )
        for _, row in runs.iterrows()
    ]
    log.info("Loaded %d tracks", len(tracks))
    return tracks
