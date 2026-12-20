from __future__ import annotations

import matplotlib.colors as mcolors
from matplotlib import colormaps as _mpl_cmaps

from heatmap.constants import CMAP_COUNT_NODES


def build_cmap(name: str, nodes: list) -> mcolors.LinearSegmentedColormap:
    """Build a LinearSegmentedColormap from [(position, (R, G, B, A)), ...] nodes."""
    pos = [n[0] for n in nodes]
    cdict: dict = {}
    for ci, ch in enumerate(("red", "green", "blue", "alpha")):
        vals = [n[1][ci] for n in nodes]
        cdict[ch] = [(pos[i], vals[i], vals[i]) for i in range(len(pos))]
    return mcolors.LinearSegmentedColormap(name, cdict, N=512)


CMAP_COUNT = build_cmap("count", CMAP_COUNT_NODES)
# Recency: matplotlib's viridis (dark blue = old → yellow = recent)
CMAP_RECENCY = _mpl_cmaps["viridis"]
