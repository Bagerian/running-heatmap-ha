"""Every route with its date, thinned out, for the Time-lapse tab."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from heatmap import records
from heatmap.route_store import read_route
from heatmap.route_store import RouteStore

if TYPE_CHECKING:
    from heatmap.config import Config

# Points per route. The animation draws hundreds of routes at once, so it
# needs their shape, not every turn.
MAX_POINTS = 150


def build(config: Config) -> dict:
    store = RouteStore(config.route_dir())
    out = []
    for a in records.activities(config):
        points = read_route(store.path(a["route"]))
        if len(points) < 2:  # noqa: PLR2004
            continue
        step = max(1, len(points) // MAX_POINTS)
        thin = points[::step] + ([points[-1]] if (len(points) - 1) % step else [])
        out.append({
            "start": a["start"].isoformat(),
            "type": a["type"],
            "km": round(a["km"], 1),
            "points": [[round(p[0], 5), round(p[1], 5)] for p in thin],
        })
    return {"activities": out, "colours": records.build_colours(), "stadia_key": os.environ.get("STADIA_API_KEY", "")}
