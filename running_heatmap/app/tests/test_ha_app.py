from __future__ import annotations

import gzip
import json
import tempfile
import unittest
import zipfile
from datetime import date
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pandas as pd

import ha_options
from heatmap import layer_panel
from heatmap.admin import list_activities
from heatmap.config import Config
from heatmap.periods import parse_periods
from heatmap.sources import intervals_icu
from heatmap.sources.strava_csv import parse_date
from heatmap.sources.strava_csv import read_activities
from heatmap.tiles import build_pyramid
from heatmap.tiles import fit_zoom_to_memory
from heatmap.tracks import Track

API_LIMIT = 40
FIT = b"\x0e\x10\x00\x00\x00\x00\x00\x00.FIT" + b"\x00" * 8


def _fake_client(activities: list[dict], no_file: set[str] = frozenset(), crash_on: str | None = None, gpx: set[str] = frozenset()) -> type:
    class FakeClient:
        def __init__(self, athlete_id: str, api_key: str) -> None:
            pass

        def __enter__(self) -> FakeClient:
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def list_activities(self, oldest: str, newest: str) -> list[dict]:
            hits = [a for a in activities if oldest <= a["start_date_local"][:10] <= newest]
            return sorted(hits, key=lambda a: a["start_date_local"], reverse=True)[:API_LIMIT]

        def download_fit(self, activity_id: str) -> bytes:
            if activity_id == crash_on:
                raise httpx.ConnectError("network down")
            if activity_id in no_file:
                req = httpx.Request("GET", "https://intervals.icu")
                raise httpx.HTTPStatusError("404", request=req, response=httpx.Response(404, request=req))
            return FIT

        def download_original(self, activity_id: str) -> bytes:
            if activity_id in gpx:
                return gzip.compress(b"<?xml version='1.0'?><gpx></gpx>")
            return self.download_fit(activity_id)

    return FakeClient


def _activities(n: int) -> list[dict]:
    today = date.today()
    return [
        {"id": f"i{i}", "type": "Run", "source": "GARMIN", "start_date_local": f"{today - timedelta(days=i)}T07:00:00"}
        for i in range(n)
    ]


class SyncTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _sync(self, client: type, periods: list | None = None) -> intervals_icu.SyncResult:
        with patch.object(intervals_icu, "IntervalsIcuClient", client):
            return intervals_icu.sync(self.dir, athlete_id="0", api_key="k", periods=periods)

    def test_truncated_listings_lose_nothing(self) -> None:
        self.assertEqual(self._sync(_fake_client(_activities(1500))).downloaded, 1500)

    def test_activity_without_file_does_not_stop_sync(self) -> None:
        acts = _activities(5)
        self.assertEqual(self._sync(_fake_client(acts, no_file={"i2"})).downloaded, 4)
        self.assertEqual(self._sync(_fake_client(acts, no_file={"i2"})).downloaded, 0)

    def test_interrupted_first_sync_resumes_with_full_history(self) -> None:
        acts = _activities(800)
        with self.assertRaises(httpx.ConnectError):
            self._sync(_fake_client(acts, crash_on="i400"))
        self._sync(_fake_client(acts))
        self.assertEqual(len(json.loads((self.dir / "index.json").read_text())), 800)


    def test_only_chosen_periods_are_requested(self) -> None:
        asked: list[tuple[str, str]] = []
        client = _fake_client(_activities(400))
        listing = client.list_activities
        client.list_activities = lambda s, lo, hi: asked.append((lo, hi)) or listing(s, lo, hi)
        today = date.today()
        periods = [(today - timedelta(days=300), today - timedelta(days=280)), (today - timedelta(days=10), today)]

        self.assertEqual(self._sync(client, periods).downloaded, 21 + 11)
        days = {lo + timedelta(days=i) for lo, hi in periods for i in range((hi - lo).days + 1)}
        for lo, hi in asked:
            self.assertTrue({date.fromisoformat(lo), date.fromisoformat(hi)} <= days)

        asked.clear()
        self.assertEqual(self._sync(client, periods).downloaded, 0)
        self.assertLessEqual(len(asked), 2)  # daily check: recent days only
        self.assertGreaterEqual(min(asked)[0], (today - timedelta(days=10)).isoformat())

        wider = [(today - timedelta(days=200), today - timedelta(days=190)), *periods]
        self.assertEqual(self._sync(client, sorted(wider)).downloaded, 11)

    def test_original_file_is_used_when_there_is_no_fit(self) -> None:
        client = _fake_client(_activities(3), no_file={"i1"}, gpx={"i1"})
        self.assertEqual(self._sync(client).downloaded, 3)
        self.assertTrue((self.dir / "activities" / "i1.gpx").exists())

    def test_update_now_finds_activities_added_later(self) -> None:
        acts = _activities(60)
        self._sync(_fake_client([a for a in acts if a["id"] != "i50"]))
        self.assertEqual(self._sync(_fake_client(acts)).downloaded, 0)
        with patch.dict("os.environ", {"HEATMAP_FULL_SYNC": "1"}):
            self.assertEqual(self._sync(_fake_client(acts)).downloaded, 1)

    def test_every_missing_activity_gets_a_reason(self) -> None:
        acts = _activities(5)
        acts[1]["source"] = "STRAVA"
        acts[3]["type"] = "Ride"
        self._sync(_fake_client(acts, no_file={"i2"}))
        (self.dir / "_gps_cache.json").write_text(
            json.dumps({"icu-i0": [49.0, 8.0, 5000], "icu-i3": [49.0, 8.0, 5000], "icu-i4": [None, None, None]})
        )
        config = Config(intervals_icu_cache_dir=str(self.dir), activities_dir=str(self.dir / "none"))
        reasons = {r["id"]: r["reason"] for r in list_activities(config)}
        self.assertEqual(reasons["i0"], "")
        self.assertEqual(reasons["i1"], "Blocked by Strava")
        self.assertEqual(reasons["i2"], "No file")
        self.assertIn("Ride", reasons["i3"])
        self.assertEqual(reasons["i4"], "No GPS (indoor)")

    def test_month_settings(self) -> None:
        periods = parse_periods("2013-06..2013-08, 2013-09, 2016-02", "2026-05", today=date(2026, 12, 20))
        self.assertEqual(
            periods,
            [
                (date(2013, 6, 1), date(2013, 9, 30)),
                (date(2016, 2, 1), date(2016, 2, 29)),
                (date(2026, 5, 1), date(2026, 12, 20)),
            ],
        )
        self.assertIsNone(parse_periods("", ""))


class MemoryTests(unittest.TestCase):
    tracks = [Track("a", "Run", "r", 20000, 1.0, 1.0, 1.0, [[49.0, 8.0 + i / 1000, 3.0, 140, 100.0] for i in range(200)])]

    def test_detail_drops_when_memory_is_short(self) -> None:
        self.assertEqual(fit_zoom_to_memory(self.tracks, 17, 64 * 2**30), 17)
        self.assertLess(fit_zoom_to_memory(self.tracks, 17, 200 * 2**20), 17)

    def test_failed_build_keeps_old_tiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            config = Config(max_zoom=12, min_zoom=12)
            first = build_pyramid(self.tracks, out, config)
            with patch("heatmap.tiles._save_tile_pngs", side_effect=MemoryError), self.assertRaises(MemoryError):
                build_pyramid(self.tracks, out, config)
            self.assertTrue((first.tiles_dir / "_pyramid.json").exists())


EN = (
    "Activity ID,Activity Date,Activity Name,Activity Type,Activity Description,Elapsed Time,Distance,"
    "Max Heart Rate,Relative Effort,Commute,Activity Private Note,Activity Gear,Filename,Athlete Weight,"
    "Bike Weight,Elapsed Time,Moving Time,Distance,Max Speed,Average Speed,Elevation Gain,Elevation Loss"
)
PL = (
    "Identyfikator,Data,Nazwa,Rodzaj,Opis,Czas,Dystans,T1,T2,T3,T4,T5,Plik,W1,W2,Czas,Czas ruchu,Dystans,P1,P2,Wznios,S"
)


def _row(number: int, when: str, kind: str, km: str, metres: str) -> str:
    return (
        f'{number},"{when}",Nazwa,{kind},,3600,{km},,,false,,,activities/{number}.fit.gz,70.0,,'
        f"3600.0,3500.0,{metres},5.0,3.0,80.5,79.0"
    )


class StravaLanguageTests(unittest.TestCase):
    def _read(self, header: str, *rows: str) -> pd.DataFrame:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "activities.csv").write_text("\n".join([header, *rows]), encoding="utf-8")
            return read_activities(Path(tmp))

    def test_polish_export(self) -> None:
        kinds = ["Bieg", "Bieg terenowy", "Wędrówka", "Spacer", "Jazda na rowerze"]
        df = self._read(PL, *[_row(i, "8 gru 2025, 15:45:52", k, '"10,52"', "10520.3") for i, k in enumerate(kinds)])
        self.assertEqual(list(df["Activity Type"]), ["Run", "Trail Run", "Hike", "Walk", "Ride"])
        self.assertEqual(df["Activity Date"].iloc[0], pd.Timestamp("2025-12-08 15:45:52"))
        self.assertAlmostEqual(df["Distance"].iloc[0], 10520.3)
        self.assertEqual(df["Moving Time"].iloc[0], 3500)
        self.assertEqual(df["Elevation Gain"].iloc[0], 80.5)

    def test_real_english_layout(self) -> None:
        df = self._read(EN, _row(1, "Dec 8, 2025, 3:45:52 PM", "Run", "10.52", "10520.3"))
        self.assertEqual(df["Activity Date"].iloc[0], pd.Timestamp("2025-12-08 15:45:52"))
        self.assertAlmostEqual(df["Distance"].iloc[0], 10520.3)

    def test_every_polish_month(self) -> None:
        months = "sty lut mar kwi maj cze lip sie wrz paź lis gru".split()
        self.assertEqual([parse_date(f"1 {m} 2020, 08:00:00").month for m in months], list(range(1, 13)))


class OptionsTests(unittest.TestCase):
    def test_optional_types_are_added(self) -> None:
        with patch.object(layer_panel, "ROUTE_TYPES", list(layer_panel.ROUTE_TYPES)):
            self.assertNotIn("rides", ha_options.build_config({}).resolved_profiles())
            profiles = ha_options.build_config({"include_rides": True}).resolved_profiles()
            self.assertIn("Ride", profiles["all"])
            self.assertIn("rides", profiles)

    def test_strava_zip_is_unpacked_once_and_stays_inside(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with zipfile.ZipFile(root / "export_1.zip", "w") as zf:
                zf.writestr("export/activities.csv", "x")
                zf.writestr("export/activities/1.gpx.gz", "x")
                zf.writestr("export/activities/../../evil.gpx", "x")
                zf.writestr("export/media/photo.jpg", "x")
            dest = root / "data" / "strava_export"
            dest.parent.mkdir()
            with (
                patch.object(ha_options, "SHARE_DIR", root),
                patch.object(ha_options, "DATA_ROOT", root / "data"),
                patch.object(ha_options, "STRAVA_DIR", dest),
            ):
                ha_options.import_strava_export()
                self.assertTrue((dest / "activities.csv").exists())
                self.assertEqual({p.name for p in (dest / "activities").iterdir()}, {"1.gpx.gz", "evil.gpx"})
                (dest / "marker").touch()
                ha_options.import_strava_export()
                self.assertTrue((dest / "marker").exists())


if __name__ == "__main__":
    unittest.main()
