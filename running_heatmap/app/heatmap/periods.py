"""Which periods of time to import, as whole months."""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from datetime import timedelta

Period = tuple[date, date]  # inclusive


def parse_periods(months: str, since: str, today: date | None = None) -> list[Period] | None:
    """Turn "2013-06..2013-08, 2014-01" plus an open-ended "2026-05" into date ranges.

    Touching periods are merged so each needs only one request. Returns None,
    meaning no limit, when both settings are empty.
    """
    today = today or date.today()
    spans: list[Period] = []
    for part in filter(None, (p.strip() for p in months.split(","))):
        first, _, last = part.partition("..")
        y, m = map(int, (last or first).split("-"))
        spans.append((date.fromisoformat(f"{first}-01"), date(y, m, monthrange(y, m)[1])))
    if since.strip():
        spans.append((date.fromisoformat(f"{since.strip()}-01"), date.max - timedelta(days=1)))
    if not spans:
        return None

    merged: list[Period] = []
    for lo, hi in sorted(spans):
        hi = min(hi, today)
        if hi < lo:
            continue
        if merged and lo <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def in_periods(day: date, periods: list[Period] | None) -> bool:
    return periods is None or any(lo <= day <= hi for lo, hi in periods)
