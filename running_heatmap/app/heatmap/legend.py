"""HTML legend assembly for the heatmap output."""

from __future__ import annotations

from datetime import date
from datetime import timedelta
from typing import TYPE_CHECKING

from heatmap.colormaps import CMAP_COUNT
from heatmap.colormaps import CMAP_RECENCY

_EPOCH = date(1970, 1, 1)

if TYPE_CHECKING:
    import matplotlib.colors as mcolors


def _cmap_to_css(cmap: mcolors.LinearSegmentedColormap, n: int = 14) -> str:
    stops = []
    for i in range(n):
        t = i / (n - 1)
        r, g, b, a = cmap(t)
        stops.append(f"rgba({int(r * 255)},{int(g * 255)},{int(b * 255)},{a:.2f})")
    return f"linear-gradient(to right, {', '.join(stops)})"


def _row(row_id: str, title: str, grad_css: str, label_lo: str, label_hi: str, visible: bool = False) -> str:  # noqa: FBT001, FBT002, PLR0913
    display = "block" if visible else "none"
    return f"""
    <div id="{row_id}" style="display:{display}">
      <h2>{title}</h2>
      <div style="height:10px;border-radius:3px;background:{grad_css};
                  border:1px solid rgba(255,255,255,0.08)"></div>
      <div style="display:flex;justify-content:space-between;
                  margin-top:5px" class="help">
        <span>{label_lo}</span><span>{label_hi}</span>
      </div>
    </div>"""


def build_legend_html(  # noqa: PLR0913
    count_max: float,
    date_range_days: tuple[float, float],
    recent_count_3mo_max: float,
    recent_count_max: float,
    recent_count_36mo_max: float,
) -> str:
    d_lo, d_hi = date_range_days
    count_max_int = int(count_max)
    recent_count_3mo_max_int = max(1, int(recent_count_3mo_max))
    recent_count_max_int = max(1, int(recent_count_max))
    recent_count_36mo_max_int = max(1, int(recent_count_36mo_max))
    date_lo_str = (_EPOCH + timedelta(days=int(d_lo))).isoformat() if d_lo > 0 else "—"
    date_hi_str = (_EPOCH + timedelta(days=int(d_hi))).isoformat() if d_hi > 0 else "—"

    freq_css = _cmap_to_css(CMAP_COUNT)
    recency_css = _cmap_to_css(CMAP_RECENCY)

    return f"""
<div id="heatmap-legend" class="map-card" style="bottom:28px; right:10px">
  {_row("legend-frequency", "Top routes", freq_css, "1 visit", f"{count_max_int} visits")}
  {
        _row(
            "legend-frequency-log",
            "All routes",
            freq_css,
            "1 visit",
            f"{count_max_int}+ visits",
            visible=True,
        )
    }
  {_row("legend-recency", "Most recent visit", recency_css, date_lo_str, date_hi_str)}
  {_row("legend-freshness-3mo", "Visits, last 3 months", freq_css, "1 visit", f"{recent_count_3mo_max_int} visits")}
  {_row("legend-freshness", "Visits, last 12 months", freq_css, "1 visit", f"{recent_count_max_int} visits")}
  {_row("legend-freshness-36mo", "Visits, last 36 months", freq_css, "1 visit", f"{recent_count_36mo_max_int} visits")}
</div>
"""
