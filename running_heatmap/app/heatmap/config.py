from __future__ import annotations

import json
import os
from dataclasses import dataclass
from dataclasses import field
from datetime import date
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo
from zoneinfo import ZoneInfoNotFoundError

# Project root = parent of the `heatmap/` package directory.
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _local_zone() -> ZoneInfo:
    # Home Assistant passes its time zone to apps as TZ.
    try:
        return ZoneInfo(os.environ.get("TZ") or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


LOCAL_ZONE = _local_zone()
# The Home Assistant app sets HEATMAP_DATA_DIR=/data so everything it writes
# survives updates and restarts.
DATA_ROOT = Path(os.environ.get("HEATMAP_DATA_DIR") or PROJECT_ROOT)
DEFAULT_ACTIVITIES_DIR = DATA_ROOT / "strava_export"
DEFAULT_CACHE_DIR = DATA_ROOT / "cache"
DEFAULT_GARMIN_CACHE_DIR = DEFAULT_CACHE_DIR / "garmin"
DEFAULT_OUTPUT_DIR = DATA_ROOT / "outputs"


def _load_overrides(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


class ActivityType(StrEnum):
    """Canonical Strava activity types after localization → English.

    Add more here as Strava introduces them. Values must match what Strava
    writes to activities.csv (in English) or what `localization.py` translates to.
    """

    RUN = "Run"
    TRAIL_RUN = "Trail Run"
    RIDE = "Ride"
    VIRTUAL_RIDE = "Virtual Ride"
    MOUNTAIN_BIKE_RIDE = "Mountain Bike Ride"
    GRAVEL_RIDE = "Gravel Ride"
    HIKE = "Hike"
    WALK = "Walk"
    SWIM = "Swim"
    ROW = "Rowing"
    SKI_ALPINE = "Alpine Ski"
    SKI_NORDIC = "Nordic Ski"
    SNOWBOARD = "Snowboard"
    KAYAK = "Kayaking"
    WEIGHT_TRAINING = "Weight Training"
    YOGA = "Yoga"
    WORKOUT = "Workout"


@dataclass
class Config:
    # --- Activity selection -------------------------------------------------
    # Path to your unzipped Strava export. None = <project_root>/strava_export.
    activities_dir: str | None = None

    # Local cache for activities from Garmin Connect. None = <data>/cache/garmin.
    garmin_cache_dir: str | None = None

    # Activities to leave out. Normally managed on the Activities page, which
    # writes them to the overrides file.
    excluded_strava_ids: list[str] = field(default_factory=list)
    excluded_garmin_ids: list[str] = field(default_factory=list)

    # Which activity types to include. Use the ActivityType enum or raw strings.
    activity_types: list[str] = field(default_factory=lambda: [ActivityType.RUN])

    # Per-profile activity-type sets for the multi-type viewer. Each key
    # becomes a radio in the viewer's Activity section and gets its own tile
    # pyramid under outputs/tiles/<key>/. None = single profile "all" from
    # `activity_types` (back-compat). First key is the default visible one.
    # Example:
    #     activity_type_profiles={
    #         "runs":        [ActivityType.RUN],
    #         "trail_runs":  [ActivityType.TRAIL_RUN],
    #         "hikes":       [ActivityType.HIKE],
    #     }
    activity_type_profiles: dict[str, list[str]] | None = None

    # --- Records and goals --------------------------------------------------
    # Records and speed stats only use runs from this day ("2026-05-01") or month ("2026-05") on.
    # Older recordings may be too inaccurate. Empty = all.
    records_from: str = ""
    # Records set in the last this many days are marked as new. 0 = never.
    new_record_days: int = 14
    # Goals for runs, shown on the Records page. 0 = no goal.
    goal_year_km: float = 0
    goal_month_km: float = 0
    goal_week_km: float = 0
    goal_week_runs: int = 0

    # --- Tile pyramid -------------------------------------------------------
    # Zoom range to pre-render. Lower z = world view, higher z = street level.
    # z=5  ≈ 5 km/px   (sub-continent, multi-city)
    # z=17 ≈ 1.2 m/px  (sidewalk-width — good GPS can resolve this)
    # min_zoom=None → auto: pick the lowest zoom where the data fills at least
    # half a 1280 px viewport. Prevents zooming out to "data is a single dot".
    # Leaflet upscales tiles beyond max_zoom (slightly fuzzy when over-zoomed).
    # Note: each z step ≈ 4x tiles + 4x peak RAM. z=17 needs ~16 GB free.
    min_zoom: int | None = None
    max_zoom: int = 17

    # Auto-min-zoom: viewport width in px the data should fill at min_zoom.
    # 640 = half of a 1280 px screen. Tweak if you want more/less zoom-out.
    min_zoom_target_px: int = 640

    # Gaussian blur sigma in pixels, applied at every zoom level. Constant
    # sigma in pixel space → visually similar track thickness across zooms.
    # At z=16 (~2.4 m/px), sigma=2 ≈ 5 m blur radius, tracks ≈ 10 m wide
    # — at GPS noise floor, can't go meaningfully sharper. Bump higher for
    # a softer "glow" look at the cost of street-level detail.
    blur_sigma_px: int = 2

    # --- Rendering ----------------------------------------------------------
    map_opacity: float = 0.85

    # Recency layer skew. norm = ((date - lo) / (hi - lo)) ** recency_gamma.
    # gamma > 1 compresses older dates into the dark end and gives recent
    # dates more of the viridis range. Useful when the date range spans many
    # years but most activity is recent. 1.0 = linear.
    recency_gamma: float = 3.0

    def records_since(self) -> date:
        """First day whose runs count for records."""
        text = self.records_from
        try:
            return date.fromisoformat(text if len(text) > len("2026-05") else f"{text}-01")
        except ValueError:  # empty, or a day that doesn't exist
            return date.min

    # --- Path helpers -------------------------------------------------------

    def resolved_activities_dir(self) -> Path:
        """Return the export folder. Missing dir / activities.csv is allowed —
        a Garmin-only setup is valid; the Strava loader returns an
        empty frame in that case.
        """
        return Path(self.activities_dir) if self.activities_dir else DEFAULT_ACTIVITIES_DIR

    def resolved_garmin_cache_dir(self) -> Path:
        return Path(self.garmin_cache_dir) if self.garmin_cache_dir else DEFAULT_GARMIN_CACHE_DIR

    def route_dir(self) -> Path:
        """One small route file per activity."""
        return DEFAULT_CACHE_DIR / "routes"

    def overrides_path(self) -> Path:
        return DEFAULT_CACHE_DIR / "heatmap_overrides.json"

    def all_excluded_strava_ids(self) -> list[str]:
        return sorted(
            {*self.excluded_strava_ids, *_load_overrides(self.overrides_path()).get("excluded_strava_ids", [])}
        )

    def all_excluded_garmin_ids(self) -> list[str]:
        return sorted(
            {*self.excluded_garmin_ids, *_load_overrides(self.overrides_path()).get("excluded_garmin_ids", [])}
        )

    def resolved_profiles(self) -> dict[str, list[str]]:
        """Normalised activity-type profiles. Always returns ≥1 entry."""
        if self.activity_type_profiles:
            return self.activity_type_profiles
        return {"all": list(self.activity_types)}

    def output_dir(self) -> Path:
        return DEFAULT_OUTPUT_DIR

    def output_html_path(self) -> Path:
        return DEFAULT_OUTPUT_DIR / "heatmap.html"
