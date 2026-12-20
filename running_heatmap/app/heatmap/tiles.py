"""Tile pyramid generation via sparse per-tile rendering.

Memory scales with the number of *occupied* tiles, not with the data's
bounding box. This is the only architecture that scales to worldwide-spread
data at z=14: a user with runs in Europe + USA + Asia might span 4 million
pixels horizontally at z=14, but only 1000-2000 tiles actually contain data.

Pipeline:
  1. Paint all tracks into a sparse dict[(tx, ty)] -> SparseTile at z=max.
  2. For each zoom from z=max down to z=min:
       a. Compute global stats (count_max, percentile ranges) across all
          occupied tiles at this zoom.
       b. For each tile: blur (with neighbor assembly), normalize, save PNG.
       c. Downsample (2x2 sum) to build the next-lower zoom's sparse dict.
       d. Drop the current zoom's data.

Tile coordinates follow OSM / Google convention:
  - NW origin
  - At zoom z, the world is 2^z x 2^z tiles of TILE_SIZE pixels each.
"""

from __future__ import annotations

import json
import logging
import math
import shutil
from collections import defaultdict
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import replace
from datetime import date as _date
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter
from scipy.ndimage import maximum_filter
from tqdm import tqdm

from heatmap.colormaps import CMAP_COUNT
from heatmap.colormaps import CMAP_RECENCY

if TYPE_CHECKING:
    import matplotlib.colors as mcolors

    from heatmap.config import Config
    from heatmap.tracks import Track

log = logging.getLogger(__name__)

TILE_SIZE = 256
PRESENCE_PCT = 10
RECENCY_WINDOW_DAYS_3MO = 90
RECENCY_WINDOW_DAYS_2W = 14
RECENCY_WINDOW_DAYS_12MO = 365
RECENCY_WINDOW_DAYS_36MO = 365 * 3

# Sum-semantic channels (downsample = sum, blur with Gaussian). Date_max has
# max semantics and is handled separately.
_CHANNELS = (
    "count",
    "recent_count_3mo",
    "recent_count",
    "recent_count_36mo",
)


# --------------------------------------------------------------------------- #
# Tile coordinate math
# --------------------------------------------------------------------------- #


def lonlat_to_global_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Lat/lon → global pixel coordinates at zoom z (NW-origin)."""
    n = (2**z) * TILE_SIZE
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def lonlat_to_global_px_array(
    lats: np.ndarray,
    lons: np.ndarray,
    z: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorised lat/lon → global pixel coordinates at zoom z."""
    n = (2**z) * TILE_SIZE
    x = (lons + 180.0) / 360.0 * n
    lat_rad = np.radians(lats)
    y = (1.0 - np.log(np.tan(lat_rad) + 1.0 / np.cos(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def global_px_to_lonlat(x: float, y: float, z: int) -> tuple[float, float]:
    """Inverse of lonlat_to_global_px: pixel → lat/lon at zoom z."""
    n = (2**z) * TILE_SIZE
    lon = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n)))
    lat = math.degrees(lat_rad)
    return lat, lon


# --------------------------------------------------------------------------- #
# Sparse tile storage
# --------------------------------------------------------------------------- #


@dataclass
class SparseTile:
    """A single tile's raw accumulator channels (just the 256x256 core).

    Sum-semantic channels listed in _CHANNELS combine via 2x2 sum on
    downsample. `date_max` is max-semantic (per-pixel: most recent activity
    that touched the pixel, in days-since-epoch; 0 = no visit).
    """

    count: np.ndarray
    recent_count_3mo: np.ndarray
    recent_count: np.ndarray
    recent_count_36mo: np.ndarray
    date_max: np.ndarray

    @classmethod
    def empty(cls) -> SparseTile:
        def _z() -> np.ndarray:
            return np.zeros((TILE_SIZE, TILE_SIZE), dtype=np.float32)

        return cls(
            count=_z(),
            recent_count_3mo=_z(),
            recent_count=_z(),
            recent_count_36mo=_z(),
            date_max=_z(),
        )


SparseTiles = dict[tuple[int, int], SparseTile]


# --------------------------------------------------------------------------- #
# Painting (z=max)
# --------------------------------------------------------------------------- #


def _paint_point(  # noqa: PLR0913
    tiles: SparseTiles,
    gx: int,
    gy: int,
    date_days: int,
    in_recent_3: bool,
    in_recent_12: bool,
    in_recent_36: bool,
) -> None:
    tx, ty = gx // TILE_SIZE, gy // TILE_SIZE
    lx, ly = gx - tx * TILE_SIZE, gy - ty * TILE_SIZE
    key = (tx, ty)
    tile = tiles.get(key)
    if tile is None:
        tile = SparseTile.empty()
        tiles[key] = tile
    tile.count[ly, lx] += 1
    tile.date_max[ly, lx] = max(tile.date_max[ly, lx], date_days)
    if in_recent_3:
        tile.recent_count_3mo[ly, lx] += 1
    if in_recent_12:
        tile.recent_count[ly, lx] += 1
    if in_recent_36:
        tile.recent_count_36mo[ly, lx] += 1


def _paint_segment_sparse(  # noqa: PLR0913
    tiles: SparseTiles,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    date_days: int,
    in_recent_3: bool,
    in_recent_12: bool,
    in_recent_36: bool,
) -> None:
    dx, dy = x2 - x1, y2 - y1
    n_steps = max(int(max(abs(dx), abs(dy))) + 1, 1)
    for i in range(n_steps + 1):
        t = i / n_steps
        gx = round(x1 + t * dx)
        gy = round(y1 + t * dy)
        tx, ty = gx // TILE_SIZE, gy // TILE_SIZE
        lx, ly = gx - tx * TILE_SIZE, gy - ty * TILE_SIZE
        key = (tx, ty)
        tile = tiles.get(key)
        if tile is None:
            tile = SparseTile.empty()
            tiles[key] = tile
        tile.date_max[ly, lx] = max(tile.date_max[ly, lx], date_days)
        if in_recent_3:
            tile.recent_count_3mo[ly, lx] += 1
        if in_recent_12:
            tile.recent_count[ly, lx] += 1
        if in_recent_36:
            tile.recent_count_36mo[ly, lx] += 1


def paint_tracks(  # noqa: PLR0913
    tracks: list[Track],
    zoom: int,
    recent_cutoff_3mo_days: int,
    recent_cutoff_12mo_days: int,
    recent_cutoff_36mo_days: int,
) -> SparseTiles:
    """Paint all tracks into sparse z=max tiles.

    Cutoffs gate the 3-, 12-, and 36-month freshness counters; a track
    crossing a shorter cutoff also crosses longer cutoffs.
    """
    tiles: SparseTiles = {}

    for t in tqdm(tracks, desc=f"Painting z={zoom}", unit="track"):
        pts = t.points
        if not pts:
            continue
        lats = np.array([p[0] for p in pts])
        lons = np.array([p[1] for p in pts])
        gxs, gys = lonlat_to_global_px_array(lats, lons, zoom)
        in_recent_3 = t.date_days >= recent_cutoff_3mo_days
        in_recent_12 = t.date_days >= recent_cutoff_12mo_days
        in_recent_36 = t.date_days >= recent_cutoff_36mo_days

        # Per-point: count + date_max + recent_count{,_36mo}.
        for i in range(len(pts)):
            _paint_point(tiles, round(gxs[i]), round(gys[i]), t.date_days, in_recent_3, in_recent_12, in_recent_36)

        if len(pts) < 2:  # noqa: PLR2004
            continue

        # Per-segment: date_max + freshness, so gaps between points are filled.
        for i in range(len(pts) - 1):
            _paint_segment_sparse(
                tiles,
                gxs[i],
                gys[i],
                gxs[i + 1],
                gys[i + 1],
                t.date_days,
                in_recent_3,
                in_recent_12,
                in_recent_36,
            )

    return tiles


# --------------------------------------------------------------------------- #
# Blur with cross-tile neighbor assembly
# --------------------------------------------------------------------------- #


def _assemble_with_neighbors(
    tiles: SparseTiles,
    tx: int,
    ty: int,
    attr: str,
    margin: int,
) -> np.ndarray:
    """Build a (TILE_SIZE + 2*margin)² grid centred on tile (tx, ty)."""
    exp = TILE_SIZE + 2 * margin
    out = np.zeros((exp, exp), dtype=np.float32)
    for dtx in (-1, 0, 1):
        for dty in (-1, 0, 1):
            nb = tiles.get((tx + dtx, ty + dty))
            if nb is None:
                continue
            src = getattr(nb, attr)
            ax0 = margin + dtx * TILE_SIZE
            ay0 = margin + dty * TILE_SIZE
            ax_lo, ay_lo = max(0, ax0), max(0, ay0)
            ax_hi, ay_hi = min(exp, ax0 + TILE_SIZE), min(exp, ay0 + TILE_SIZE)
            sx_lo, sy_lo = ax_lo - ax0, ay_lo - ay0
            sx_hi, sy_hi = ax_hi - ax0, ay_hi - ay0
            out[ay_lo:ay_hi, ax_lo:ax_hi] = src[sy_lo:sy_hi, sx_lo:sx_hi]
    return out


def _blur_tile_channels(
    tiles: SparseTiles,
    tx: int,
    ty: int,
    attrs: tuple[str, ...],
    sigma: float,
    margin: int,
) -> dict[str, np.ndarray]:
    """Blur several same-(sigma, margin) channels through one shared neighbour
    assembly + a single Gaussian call.

    The 3x3 neighbour grid is the same for every channel, so assemble it once,
    stack the channels into a (C, exp, exp) array, and blur with
    ``sigma=(0, sigma, sigma)`` — the zero on the channel axis stops any blur leaking
    between channels. Bit-identical to blurring each channel separately, but
    skips C-1 redundant neighbour assemblies and Gaussian calls.

    Returns {attr: centre TILE_SIZE x TILE_SIZE blurred array}.
    """
    exp = TILE_SIZE + 2 * margin
    stack = np.zeros((len(attrs), exp, exp), dtype=np.float32)
    for dtx in (-1, 0, 1):
        for dty in (-1, 0, 1):
            nb = tiles.get((tx + dtx, ty + dty))
            if nb is None:
                continue
            ax0 = margin + dtx * TILE_SIZE
            ay0 = margin + dty * TILE_SIZE
            ax_lo, ay_lo = max(0, ax0), max(0, ay0)
            ax_hi, ay_hi = min(exp, ax0 + TILE_SIZE), min(exp, ay0 + TILE_SIZE)
            sx_lo, sy_lo = ax_lo - ax0, ay_lo - ay0
            sx_hi, sy_hi = ax_hi - ax0, ay_hi - ay0
            for i, attr in enumerate(attrs):
                stack[i, ay_lo:ay_hi, ax_lo:ax_hi] = getattr(nb, attr)[sy_lo:sy_hi, sx_lo:sx_hi]
    blurred = gaussian_filter(stack, sigma=(0, sigma, sigma))
    centre = blurred[:, margin : margin + TILE_SIZE, margin : margin + TILE_SIZE]
    return {attr: centre[i] for i, attr in enumerate(attrs)}


# Channel groups blurred together (one shared assembly per group).
_SIGMA_BLUR_ATTRS = (
    "count",
    "recent_count_3mo",
    "recent_count",
    "recent_count_36mo",
)
_STATS_BLUR_ATTRS = ("count", "recent_count_3mo", "recent_count", "recent_count_36mo")


def _max_filter_tile_attr(  # noqa: PLR0913
    tiles: SparseTiles,
    tx: int,
    ty: int,
    attr: str,
    size: int,
    margin: int,
) -> np.ndarray:
    """Max-filter this tile with neighbour context (for max-semantic fields).

    Spreads the per-pixel max across a small window so the layer matches the
    visual thickness of the Gaussian-blurred layers without averaging dates.
    """
    assembled = _assemble_with_neighbors(tiles, tx, ty, attr, margin)
    filtered = maximum_filter(assembled, size=size)
    return filtered[margin : margin + TILE_SIZE, margin : margin + TILE_SIZE]


# --------------------------------------------------------------------------- #
# Downsample to next zoom
# --------------------------------------------------------------------------- #


def _downsample_quadrant(arr: np.ndarray) -> np.ndarray:
    """256x256 → 128x128 by 2x2 sum."""
    return arr.reshape(128, 2, 128, 2).sum(axis=(1, 3))


def _downsample_quadrant_max(arr: np.ndarray) -> np.ndarray:
    """256x256 → 128x128 by 2x2 max (for max-semantic fields like date_max)."""
    return arr.reshape(128, 2, 128, 2).max(axis=(1, 3))


def downsample_tiles(child_tiles: SparseTiles) -> SparseTiles:
    """Build the next-lower-zoom sparse dict by combining 2x2 children into parents.

    Pops each child from `child_tiles` after use so it gets garbage-collected
    during the downsample rather than at function return. Cuts peak memory
    roughly in half at high zoom levels (matters at z=17+).
    """
    by_parent: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for cx, cy in child_tiles:
        by_parent[(cx // 2, cy // 2)].append((cx, cy))

    parent_tiles: SparseTiles = {}
    for (px, py), kids in by_parent.items():
        parent = SparseTile.empty()
        for cx, cy in kids:
            child = child_tiles.pop((cx, cy))
            qdx, qdy = cx & 1, cy & 1
            qx_lo, qy_lo = qdx * 128, qdy * 128
            for attr in _CHANNELS:
                src = getattr(child, attr)
                ds = _downsample_quadrant(src)
                getattr(parent, attr)[qy_lo : qy_lo + 128, qx_lo : qx_lo + 128] = ds
            # date_max uses max semantics across the 2x2 quadrant.
            parent.date_max[qy_lo : qy_lo + 128, qx_lo : qx_lo + 128] = _downsample_quadrant_max(child.date_max)
            del child  # release the array refs now, not at function return
        parent_tiles[(px, py)] = parent
    return parent_tiles


# --------------------------------------------------------------------------- #
# Global stats (per zoom, from raw tile data)
# --------------------------------------------------------------------------- #


@dataclass
class ZoomStats:
    count_max: float
    date_range: tuple[float, float]
    recent_count_3mo_max: float
    recent_count_max: float
    recent_count_36mo_max: float


def _compute_zoom_stats(  # noqa: PLR0913
    tiles: SparseTiles,
    sigma: float,
    margin: int,
) -> ZoomStats:
    """Approximate global ranges from raw (unblurred) tile data.

    Cheap: walks each tile once, never materialises a global array.
    """
    blurred_count_max = 0.0
    blurred_recent_count_3mo_max = 0.0
    blurred_recent_count_max = 0.0
    blurred_recent_count_36mo_max = 0.0
    date_min = math.inf
    date_max_val = -math.inf
    # One pass: blur each tile to find the true post-blur maxima.
    for (tx, ty), tile in tiles.items():
        b = _blur_tile_channels(tiles, tx, ty, _STATS_BLUR_ATTRS, sigma, margin)
        blurred_count_max = max(blurred_count_max, float(b["count"].max()))
        blurred_recent_count_3mo_max = max(blurred_recent_count_3mo_max, float(b["recent_count_3mo"].max()))
        blurred_recent_count_max = max(blurred_recent_count_max, float(b["recent_count"].max()))
        blurred_recent_count_36mo_max = max(blurred_recent_count_36mo_max, float(b["recent_count_36mo"].max()))

        nonzero_dates = tile.date_max[tile.date_max > 0]
        if nonzero_dates.size:
            date_min = min(date_min, float(nonzero_dates.min()))
            date_max_val = max(date_max_val, float(nonzero_dates.max()))


    count_max = max(blurred_count_max, 1e-6)

    if not math.isfinite(date_min):
        date_min, date_max_val = 0.0, 1.0

    return ZoomStats(
        count_max=count_max,
        date_range=(date_min, date_max_val),
        recent_count_3mo_max=max(blurred_recent_count_3mo_max, 1e-6),
        recent_count_max=max(blurred_recent_count_max, 1e-6),
        recent_count_36mo_max=max(blurred_recent_count_36mo_max, 1e-6),
    )


# --------------------------------------------------------------------------- #
# Per-tile RGBA assembly + save
# --------------------------------------------------------------------------- #


def _to_rgba_u8(norm: np.ndarray, cmap: mcolors.LinearSegmentedColormap, alpha: np.ndarray | None = None) -> np.ndarray:
    rgba = cmap(norm).copy()
    if alpha is not None:
        rgba[:, :, 3] = alpha
    return (rgba * 255).clip(0, 255).astype(np.uint8)


def _presence_alpha_for_tile(n_grid_blurred: np.ndarray, n_grid_raw: np.ndarray) -> np.ndarray:
    """Alpha = blurred presence normalised so the n=1 baseline is solid.

    Uses raw n_grid (this tile) to find a saturation point. For tile-local
    consistency; cross-tile differences are within ~5%.
    """
    binary_blurred = n_grid_blurred
    present = binary_blurred[n_grid_raw > 0]
    sat = float(np.percentile(present, PRESENCE_PCT)) if present.size else 0.0
    return np.clip(binary_blurred / sat, 0, 1) if sat > 0 else binary_blurred


def _save_tile_pngs(  # noqa: PLR0913
    tiles: SparseTiles,
    zoom: int,
    sigma: float,
    margin: int,
    stats: ZoomStats,
    output_root: Path,
    recency_gamma: float = 1.0,
) -> int:
    """Blur, normalize, colour-map, and save PNGs for every tile at this zoom."""
    d_lo, d_hi = stats.date_range
    d_span = max(d_hi - d_lo, 1.0)
    # Spread date_max across a small window so the recency layer matches the
    # Gaussian-blurred layers' visual thickness. Size ≈ 2*margin + 1.
    date_filter_size = max(3, 2 * margin + 1)
    g_recency = max(recency_gamma, 0.1)

    saved = 0
    iter_tiles = list(tiles.keys())
    for tx, ty in tqdm(iter_tiles, desc=f"Saving z={zoom}", unit="tile", leave=False):
        raw = tiles[(tx, ty)]

        # All same-sigma channels share one neighbour assembly + Gaussian call.
        b = _blur_tile_channels(tiles, tx, ty, _SIGMA_BLUR_ATTRS, sigma, margin)

        # Frequency layers
        b_count = b["count"]
        if b_count.max() == 0 and raw.count.max() == 0:
            continue
        cnorm = b_count / max(stats.count_max, 1e-9)
        cnorm_clip = np.clip(cnorm, 0, 1)
        top_routes_norm = cnorm_clip**0.75
        clog = np.log1p(b_count) / np.log1p(max(stats.count_max, 1e-9))
        clog = np.clip(clog, 0, 1)

        # Recency (max-filtered, viridis on normalised date_max).
        # Gamma > 1 compresses older dates into the dark end so the recent
        # half of the date span gets more of the colormap.
        r_date = _max_filter_tile_attr(tiles, tx, ty, "date_max", date_filter_size, margin)
        date_norm_raw = np.clip((r_date - d_lo) / d_span, 0, 1)
        date_norm = date_norm_raw**g_recency
        # alpha: presence of any activity (reuse blurred count) — recency
        # only meaningful where the heatmap has data
        alpha_recency = _presence_alpha_for_tile(b_count, raw.count) * (r_date > 0)

        # Freshness 3 mo. Last 14 days clamp high so brand-new runs stand out.
        b_recent_3 = b["recent_count_3mo"]
        fresh3_norm = np.log1p(b_recent_3) / np.log1p(max(stats.recent_count_3mo_max, 1e-9))
        fresh3_norm = np.clip(fresh3_norm, 0, 1)
        recent_2w_cutoff = (_date.today() - _date(1970, 1, 1)).days - RECENCY_WINDOW_DAYS_2W
        fresh3_norm = np.where(r_date >= recent_2w_cutoff, np.maximum(fresh3_norm, 0.72), fresh3_norm)

        # Freshness 12 mo (blurred recent_count, log scale)
        b_recent = b["recent_count"]
        fresh_norm = np.log1p(b_recent) / np.log1p(max(stats.recent_count_max, 1e-9))
        fresh_norm = np.clip(fresh_norm, 0, 1)

        # Freshness 36 mo
        b_recent_36 = b["recent_count_36mo"]
        fresh36_norm = np.log1p(b_recent_36) / np.log1p(max(stats.recent_count_36mo_max, 1e-9))
        fresh36_norm = np.clip(fresh36_norm, 0, 1)

        # Colour-map and save
        layer_imgs = {
            "count": _to_rgba_u8(top_routes_norm, CMAP_COUNT),
            "count_log": _to_rgba_u8(clog, CMAP_COUNT),
            "recency": _to_rgba_u8(date_norm, CMAP_RECENCY, alpha_recency),
            "freshness_3mo": _to_rgba_u8(fresh3_norm, CMAP_COUNT),
            "freshness": _to_rgba_u8(fresh_norm, CMAP_COUNT),
            "freshness_36mo": _to_rgba_u8(fresh36_norm, CMAP_COUNT),
        }

        for layer_name, img in layer_imgs.items():
            if img[..., 3].max() == 0:
                continue
            out_dir = output_root / layer_name / str(zoom) / str(tx)
            out_dir.mkdir(parents=True, exist_ok=True)
            Image.fromarray(img, mode="RGBA").save(out_dir / f"{ty}.png", compress_level=3)
            saved += 1
    return saved


# --------------------------------------------------------------------------- #
# Pyramid driver
# --------------------------------------------------------------------------- #


@dataclass
class PyramidResult:
    tiles_dir: Path
    min_zoom: int
    max_zoom: int
    bounds_latlon: list[list[float]]
    centre_latlon: list[float]
    count_max: float
    date_range_days: tuple[float, float]
    recent_count_3mo_max: float
    recent_count_max: float
    recent_count_36mo_max: float
    input_fingerprint: str | None = None


def _occupied_bbox_latlon(
    tiles: SparseTiles,
    zoom: int,
) -> tuple[list[list[float]], list[float]]:
    """Return ([[south, west], [north, east]], [centre_lat, centre_lon])."""
    txs = [k[0] for k in tiles]
    tys = [k[1] for k in tiles]
    tx_min, tx_max = min(txs), max(txs)
    ty_min, ty_max = min(tys), max(tys)
    lat_nw, lon_nw = global_px_to_lonlat(tx_min * TILE_SIZE, ty_min * TILE_SIZE, zoom)
    lat_se, lon_se = global_px_to_lonlat((tx_max + 1) * TILE_SIZE, (ty_max + 1) * TILE_SIZE, zoom)
    return [[lat_se, lon_nw], [lat_nw, lon_se]], [(lat_nw + lat_se) / 2, (lon_nw + lon_se) / 2]


def _auto_min_zoom(tiles: SparseTiles, z_max: int, target_px: int) -> int:
    """Lowest zoom where the data span on screen >= target_px.

    Stops the user zooming out further than makes sense — a continent-spanning
    dataset at z=2 is still just a small dot on the screen.
    """
    txs = [k[0] for k in tiles]
    tys = [k[1] for k in tiles]
    span_tiles = max(max(txs) - min(txs) + 1, max(tys) - min(tys) + 1)
    span_px_at_zmax = span_tiles * TILE_SIZE
    if span_px_at_zmax <= target_px:
        return z_max
    return max(0, math.ceil(z_max - math.log2(span_px_at_zmax / target_px)))


# One SparseTile is 5 float32 grids of 256x256 px (1.25 MB).
_TILE_BYTES = 5 * TILE_SIZE * TILE_SIZE * 4


def available_memory_bytes() -> int | None:
    """Memory this process can still use, or None when it can't be determined."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def _tile_counts_by_zoom(tracks: list[Track], z_max: int) -> dict[int, int]:
    """Number of distinct map tiles the tracks touch, per zoom level."""
    occupied: set[tuple[int, int]] = set()
    for t in tracks:
        pts = t.points
        if not pts:
            continue
        gxs, gys = lonlat_to_global_px_array(
            np.array([p[0] for p in pts]), np.array([p[1] for p in pts]), z_max
        )
        tiles = np.unique(np.stack([gxs // TILE_SIZE, gys // TILE_SIZE], axis=1).astype(np.int64), axis=0)
        occupied.update(map(tuple, tiles.tolist()))
    counts = {}
    for z in range(z_max, -1, -1):
        counts[z] = len(occupied)
        occupied = {(x // 2, y // 2) for x, y in occupied}
    return counts


def fit_zoom_to_memory(tracks: list[Track], z_max: int, available: int | None) -> int:
    """Highest zoom <= z_max whose raw tiles fit in half the free memory.

    Building a level briefly holds it together with the next one down
    (about a quarter of the size), so half leaves a safe margin.
    """
    if available is None:
        return z_max
    counts = _tile_counts_by_zoom(tracks, z_max)
    z = z_max
    while z > 10 and counts[z] * _TILE_BYTES * 1.25 > available * 0.5:  # noqa: PLR2004
        z -= 1
    if z < z_max:
        log.warning(
            "Not enough free memory for detail level %d (%d map tiles). Using %d instead.",
            z_max,
            counts[z_max],
            z,
        )
    return z


def build_pyramid(
    tracks: list[Track],
    output_dir: Path,
    config: Config,
    profile: str = "all",
    force_min_zoom: int | None = None,
    input_fingerprint: str | None = None,
) -> PyramidResult:
    """End-to-end: paint sparse → for each zoom: stats → blur → save → downsample.

    Each profile's PNGs live under `outputs/tiles/<profile>/<layer>/...` so
    multiple profiles can coexist; the viewer swaps profile via radio.

    `force_min_zoom` overrides the auto-detect heuristic — used in
    multi-profile builds so every profile reaches the same bottom zoom and
    no profile gets upscaled-from-higher-zoom when the user zooms out.
    """
    final_dir = output_dir / "tiles" / profile
    # Build next to the live tiles and swap at the end: the old map stays
    # usable during a rebuild, and survives one that fails.
    tiles_dir = output_dir / "tiles" / f".{profile}.new"
    if tiles_dir.exists():
        shutil.rmtree(tiles_dir)
    tiles_dir.mkdir(parents=True)

    z_max = fit_zoom_to_memory(tracks, config.max_zoom, available_memory_bytes())
    sigma = config.blur_sigma_px
    margin = math.ceil(sigma * 3)  # 3 * sigma Gaussian footprint

    today_days = (_date.today() - _date(1970, 1, 1)).days
    recent_cutoff_3mo = today_days - RECENCY_WINDOW_DAYS_3MO
    recent_cutoff_12mo = today_days - RECENCY_WINDOW_DAYS_12MO
    recent_cutoff_36mo = today_days - RECENCY_WINDOW_DAYS_36MO

    log.info("Painting sparse z=%d (sigma=%d px, margin=%d px)…", z_max, sigma, margin)
    current_tiles = paint_tracks(
        tracks,
        z_max,
        recent_cutoff_3mo,
        recent_cutoff_12mo,
        recent_cutoff_36mo,
    )
    log.info("z=%d painted: %d occupied tiles", z_max, len(current_tiles))

    if force_min_zoom is not None:
        z_min = min(force_min_zoom, z_max)
        log.info("Forced min_zoom: %d", z_min)
    elif config.min_zoom is None:
        z_min = _auto_min_zoom(current_tiles, z_max, config.min_zoom_target_px)
        log.info("Auto min_zoom: %d (data fills ≥ %d px of viewport)", z_min, config.min_zoom_target_px)
    else:
        z_min = config.min_zoom

    bounds, centre = _occupied_bbox_latlon(current_tiles, z_max)

    base_stats: ZoomStats | None = None
    for z in tqdm(range(z_max, z_min - 1, -1), desc="Zoom levels", unit="zoom"):
        if not current_tiles:
            log.warning("z=%d: no occupied tiles, stopping pyramid build", z)
            break
        stats = _compute_zoom_stats(
            current_tiles,
            sigma,
            margin,
        )

        if z == z_max:
            base_stats = stats

        saved = _save_tile_pngs(
            current_tiles,
            z,
            sigma,
            margin,
            stats,
            tiles_dir,
            recency_gamma=config.recency_gamma,
        )
        log.info("z=%2d → %d PNGs written across %d tiles", z, saved, len(current_tiles))

        if z > z_min:
            current_tiles = downsample_tiles(current_tiles)

    if base_stats is None:
        msg = "No tiles produced — check input tracks."
        raise ValueError(msg)

    result = PyramidResult(
        tiles_dir=tiles_dir,
        min_zoom=z_min,
        max_zoom=z_max,
        bounds_latlon=bounds,
        centre_latlon=centre,
        count_max=base_stats.count_max,
        date_range_days=base_stats.date_range,
        recent_count_3mo_max=base_stats.recent_count_3mo_max,
        recent_count_max=base_stats.recent_count_max,
        recent_count_36mo_max=base_stats.recent_count_36mo_max,
        input_fingerprint=input_fingerprint,
    )
    _save_pyramid_metadata(result)
    if final_dir.exists():
        shutil.rmtree(final_dir)
    tiles_dir.rename(final_dir)
    return replace(result, tiles_dir=final_dir)


_METADATA_FILENAME = "_pyramid.json"


def _save_pyramid_metadata(result: PyramidResult) -> None:
    """Persist the legend ranges + zoom limits next to the tiles.

    Lets the HTML be regenerated without re-painting (see load_pyramid_metadata).
    """
    payload = {k: v for k, v in asdict(result).items() if k != "tiles_dir"}
    (result.tiles_dir / _METADATA_FILENAME).write_text(json.dumps(payload))


def load_pyramid_metadata(tiles_dir: Path) -> PyramidResult:
    """Reconstruct a PyramidResult from the JSON sidecar saved by build_pyramid."""
    meta_path = tiles_dir / _METADATA_FILENAME
    if not meta_path.exists():
        msg = f"No pyramid metadata at {meta_path}. Run a full build first."
        raise FileNotFoundError(msg)
    payload = json.loads(meta_path.read_text())
    return PyramidResult(
        tiles_dir=tiles_dir,
        min_zoom=payload["min_zoom"],
        max_zoom=payload["max_zoom"],
        bounds_latlon=payload["bounds_latlon"],
        centre_latlon=payload["centre_latlon"],
        count_max=payload["count_max"],
        date_range_days=tuple(payload.get("date_range_days", (0, 1))),
        recent_count_3mo_max=payload.get("recent_count_3mo_max", 1.0),
        recent_count_max=payload.get("recent_count_max", 1.0),
        recent_count_36mo_max=payload.get("recent_count_36mo_max", 1.0),
        input_fingerprint=payload.get("input_fingerprint"),
    )


__all__ = [
    "PyramidResult",
    "build_pyramid",
    "global_px_to_lonlat",
    "load_pyramid_metadata",
    "lonlat_to_global_px",
]
