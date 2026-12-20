"""Reads activities.csv from a Strava export in any account language.

Strava translates the column names, the dates and the activity types, but not
the column order. So columns are found by position, counted from the one that
holds the track file names, and only known small files fall back to names.
"""

from __future__ import annotations

import gzip
import logging
import re
from typing import TYPE_CHECKING

import fitparse
import pandas as pd

from heatmap.config import ActivityType
from heatmap.localization import ACTIVITY_TYPE_ALIASES
from heatmap.localization import normalize

if TYPE_CHECKING:
    from pathlib import Path

log = logging.getLogger(__name__)

_TRACK_NAME = r"^activities/.+\.(?:fit|gpx|tcx)(?:\.gz)?$"
_FILENAME_POSITION = 12
# Positions relative to the file name column. Strava lists distance twice; this
# is the second one, in metres.
_OFFSETS = {"Moving Time": 4, "Distance": 5, "Elevation Gain": 8}

# First three letters of month names: English, Polish, German.
_MONTHS = {
    name: number
    for names in (
        "jan feb mar apr may jun jul aug sep oct nov dec",
        "sty lut mar kwi maj cze lip sie wrz paź lis gru",
        "jan feb mär apr mai jun jul aug sep okt nov dez",
    )
    for number, name in enumerate(names.split(), 1)
}
# Temperature columns, found by name in English, Polish and German. The first is
# what the watch measured, the second the weather Strava looked up for the start.
_TEMP_COLUMNS = {
    "Watch Temperature": re.compile(r"(average|avg|średn|sredn|durchschn).*temp|temp.*(średn|sredn)", re.I),
    "Weather Temperature": re.compile(r"(weather|wetter|pogod).*temp|temp.*(pogod|wetter)", re.I),
}
_TIME = r"(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([ap]\.?m)?"
_DAY_FIRST = re.compile(rf"(\d{{1,2}})\.?\s+([^\W\d]{{3}})[^\W\d]*\.?\s+(\d{{4}}),?\s+{_TIME}", re.I)
_MONTH_FIRST = re.compile(rf"([^\W\d]{{3}})[^\W\d]*\.?\s+(\d{{1,2}}),?\s+(\d{{4}}),?\s+{_TIME}", re.I)

_KNOWN_TYPES = {t.value for t in ActivityType} | {"E-Bike Ride", "Inline Skate", "Elliptical", "Rock Climb"}
# Polish type names, matched on word stems. First hit wins, so the order matters.
_TYPE_STEMS: list[tuple[str, str]] = [
    (r"narc.*(bieg|klasycz)", ActivityType.SKI_NORDIC),
    (r"narc", ActivityType.SKI_ALPINE),
    (r"snowboard", ActivityType.SNOWBOARD),
    (r"bieg.*(przeł|teren|trail|górs|szlak)|(przeł|teren|trail|górs).*bieg", ActivityType.TRAIL_RUN),
    (r"bieg", ActivityType.RUN),
    (r"(elektr|e-).*(rower|jazd)|rower.*elektr", "E-Bike Ride"),
    (r"wirtual.*(rower|jazd|przeja)|(rower|jazd|przeja).*wirtual", ActivityType.VIRTUAL_RIDE),
    (r"(rower|jazd|kolar|przeja).*(górs|mtb)|(górs|mtb).*(rower|jazd|kolar)", ActivityType.MOUNTAIN_BIKE_RIDE),
    (r"gravel|szutr", ActivityType.GRAVEL_RIDE),
    (r"rower|kolar|przejażdż", ActivityType.RIDE),
    (r"wędr|wedr|pies[zk]|turyst", ActivityType.HIKE),
    (r"spacer|chód|marsz", ActivityType.WALK),
    (r"pływ", ActivityType.SWIM),
]


def parse_date(text: object) -> pd.Timestamp:
    """Parse a Strava date in any supported language. NaT when unreadable."""
    s = re.sub(r"\s+", " ", str(text)).strip()
    if m := _DAY_FIRST.search(s):
        day, month, *rest = m.groups()
    elif m := _MONTH_FIRST.search(s):
        month, day, *rest = m.groups()
    else:
        return pd.to_datetime(s, dayfirst=not re.match(r"\d{4}-", s), errors="coerce")
    year, hour, minute, second, half = rest
    number = _MONTHS.get(month.lower())
    if number is None:
        return pd.NaT
    h = int(hour)
    if half:
        h = h % 12 + (12 if half.lower().startswith("p") else 0)
    try:
        return pd.Timestamp(int(year), number, int(day), h, int(minute), int(second or 0))
    except ValueError:
        return pd.NaT


def _numbers(col: pd.Series) -> pd.Series:
    """Numbers, also when written with a decimal comma."""
    return pd.to_numeric(col.str.replace(r"[\s\u00a0\u202f]", "", regex=True).str.replace(",", "."), errors="coerce")


def _sport_in_file(path: Path) -> str | None:
    """Activity type according to the track file itself."""
    try:
        with gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb") as fh:
            if ".fit" in path.name.lower():
                words = " ".join(
                    str(f.value)
                    for msg in fitparse.FitFile(fh, check_crc=False).get_messages(["sport", "session"])
                    for f in msg
                    if f.name in ("sport", "sub_sport")
                )
            else:
                head = fh.read(20_000).decode("utf-8", "replace")
                words = " ".join(re.findall(r'<type>([^<]+)</type>|Sport="([^"]+)"', head)[0])
    except Exception as err:  # noqa: BLE001
        log.debug("No sport found in %s: %s", path.name, err)
        return None
    words = words.lower()
    for word, kind in (
        ("trail", ActivityType.TRAIL_RUN),
        ("running", ActivityType.RUN),
        ("hiking", ActivityType.HIKE),
        ("walking", ActivityType.WALK),
        ("mountain", ActivityType.MOUNTAIN_BIKE_RIDE),
        ("gravel", ActivityType.GRAVEL_RIDE),
        ("cycling", ActivityType.RIDE),
        ("biking", ActivityType.RIDE),
    ):
        if word in words:
            return kind
    return None


def _translate_type(name: str, files: list[Path]) -> str:
    name = ACTIVITY_TYPE_ALIASES.get(name, name)
    if name in _KNOWN_TYPES:
        return name
    for stem, kind in _TYPE_STEMS:
        if re.search(stem, name.lower()):
            return str(kind)
    for path in files[:3]:
        if kind := _sport_in_file(path):
            return str(kind)
    return name


def read_activities(strava_dir: Path) -> pd.DataFrame:
    """Activities that have a track file, with English column names.

    Columns: Activity ID, Activity Date (timestamp), Activity Name, Activity
    Type, Filename, Moving Time (s), Distance (m), Elevation Gain (m), Watch
    Temperature and Weather Temperature (°C, empty when Strava has none).
    """
    raw = pd.read_csv(strava_dir / "activities.csv", dtype=str, encoding="utf-8-sig")

    def is_file_column(i: int) -> bool:
        values = raw.iloc[:, i].dropna()
        return len(values) > 0 and values.str.contains(_TRACK_NAME, case=False).mean() > 0.5  # noqa: PLR2004

    file_col = next((i for i in range(raw.shape[1]) if is_file_column(i)), None)
    if file_col is None:
        raise ValueError("The Strava export has no activity files in it. Request a full archive from Strava.")

    if file_col >= _FILENAME_POSITION:
        out = raw.iloc[:, [0, 1, 2, 3, file_col]].copy()
        out.columns = ["Activity ID", "Activity Date", "Activity Name", "Activity Type", "Filename"]
        for name, offset in _OFFSETS.items():
            i = file_col + offset
            out[name] = raw.iloc[:, i] if i < raw.shape[1] else pd.Series(index=raw.index, dtype=str)
    else:
        named = normalize(raw)
        names = ["Activity ID", "Activity Date", "Activity Name", "Activity Type", "Filename", *_OFFSETS]
        out = pd.DataFrame({n: named.get(n, pd.Series(index=raw.index, dtype=str)) for n in names})

    for name, pattern in _TEMP_COLUMNS.items():
        i = next((i for i, c in enumerate(raw.columns) if pattern.search(str(c))), None)
        temp = _numbers(raw.iloc[:, i].astype("string")) if i is not None else pd.Series(index=raw.index, dtype=float)
        out[name] = temp.where(temp.between(-50, 60))

    out = out[out["Filename"].notna()].copy()
    for name in _OFFSETS:
        out[name] = _numbers(out[name].astype("string"))
    # If Strava ever moves these columns, show no figures rather than wrong ones.
    speed = (out["Distance"] / out["Moving Time"]).median()
    if file_col >= _FILENAME_POSITION and not 0.2 < speed < 30:  # noqa: PLR2004
        log.warning("Strava export: distances and times could not be read")
        out[list(_OFFSETS)] = float("nan")

    out["Activity Date"] = out["Activity Date"].map(parse_date)
    unreadable = int(out["Activity Date"].isna().sum())
    if unreadable == len(out):
        raise ValueError("The dates in the Strava export could not be read.")
    if unreadable:
        log.warning("Strava export: skipped %d activities with an unreadable date", unreadable)
        out = out[out["Activity Date"].notna()].copy()

    out["Activity Type"] = out["Activity Type"].fillna("")
    types = {
        t: _translate_type(t, [strava_dir / f for f in out.loc[out["Activity Type"] == t, "Filename"]])
        for t in out["Activity Type"].unique()
    }
    out["Activity Type"] = out["Activity Type"].map(types)
    return out
