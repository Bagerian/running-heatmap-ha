from __future__ import annotations

import io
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
from heatmap.sources import garmin
from heatmap.sources.strava_csv import parse_date
from heatmap.sources.strava_csv import read_activities
from heatmap.tiles import build_pyramid
from heatmap.tiles import fit_zoom_to_memory
from heatmap.tracks import Track

FIT = b"\x0e\x10\x00\x00\x00\x00\x00\x00.FIT" + b"\x00" * 8


def _garmin_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("123_ACTIVITY.fit", FIT)
    return buf.getvalue()


class FakeGarmin:
    """Answers like Garmin's Personal API, including pages of 20."""

    def __init__(self, days_ago: list[int], no_file: set[int] = frozenset(), status: int = 200) -> None:
        self.days_ago, self.no_file, self.status = days_ago, no_file, status
        self.downloads: list[str] = []
        self.since: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == garmin.TOKEN_PATH:
            assert request.method == "POST"
            if request.headers["Authorization"] != "ApiKey key":
                return httpx.Response(401)
            return httpx.Response(200, text="token")
        assert request.headers["Authorization"] == "Bearer token"
        if self.status != 200:  # noqa: PLR2004
            return httpx.Response(self.status)
        if path == garmin.SEARCH_PATH:
            q = request.url.params
            self.since.append(q["startDate"])
            items = [self._item(d) for d in self.days_ago if self._day(d).isoformat() >= q["startDate"]]
            return httpx.Response(200, json=items[int(q["start"]) :][: int(q["limit"])])
        number = int(path.rsplit("/", 1)[1])
        self.downloads.append(str(number))
        return httpx.Response(404) if number in self.no_file else httpx.Response(200, content=_garmin_zip())

    @staticmethod
    def _day(ago: int) -> date:
        return date.today() - timedelta(days=ago)

    def _item(self, ago: int) -> dict:
        return {
            "activityId": 1000 + ago,
            "activityName": "Run",
            "activityType": {"typeKey": "trail_running" if ago == 1 else "running"},
            "startTimeLocal": f"{self._day(ago)} 08:00:00",
            "startTimeGMT": f"{self._day(ago)} 07:00:00",
            "distance": 5000.0,
            "duration": 1800.0,
        }


class GarminTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for name in ("REQUEST_PAUSE_S",):
            p = patch.object(garmin, name, 0)
            p.start()
            self.addCleanup(p.stop)

    def _sync(self, server: FakeGarmin, strava: pd.Series | None = None, key: str = "key") -> int:
        real = httpx.Client
        with (
            patch.object(garmin.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)),
            patch.object(garmin.time, "sleep"),
        ):
            return garmin.sync(self.dir, key, strava)

    def test_downloads_every_page_once(self) -> None:
        server = FakeGarmin(list(range(25)))
        self.assertEqual(self._sync(server), 25)
        self.assertEqual(self._sync(server), 0)
        self.assertEqual(len(server.downloads), 25)
        types = {e["id"]: e["type"] for e in garmin.read_index(self.dir)}
        self.assertEqual((types["1000"], types["1001"]), ("Run", "Trail Run"))

    def test_continues_after_strava_without_duplicates(self) -> None:
        strava = pd.Series([pd.Timestamp(date.today() - timedelta(days=d)) + pd.Timedelta(hours=7) for d in (100, 50)])
        server = FakeGarmin([100, 70, 50, 10, 2])
        self.assertEqual(self._sync(server, strava), 2)
        self.assertEqual(server.since[0], (date.today() - timedelta(days=57)).isoformat())
        self.assertEqual(sorted(server.downloads), ["1002", "1010"])

    def test_activity_without_file_is_skipped(self) -> None:
        server = FakeGarmin([1, 2, 3], no_file={1002})
        self.assertEqual(self._sync(server), 2)
        self.assertEqual(self._sync(server), 0)

    def test_clear_errors(self) -> None:
        with self.assertRaises(garmin.GarminAuthError):
            self._sync(FakeGarmin([1]), key="wrong")
        with self.assertRaises(garmin.GarminBusyError):
            self._sync(FakeGarmin([1], status=429))

    def test_activities_page_lists_shared_activity_once(self) -> None:
        self._sync(FakeGarmin([1, 2], no_file={1002}))
        (self.dir / "_gps_cache.json").write_text(json.dumps({"garmin-1001": [49.0, 8.0, 5000]}))
        config = Config(
            garmin_cache_dir=str(self.dir),
            activities_dir=str(self.dir / "none"),
            activity_type_profiles={"all": ["Run", "Trail Run"]},
        )
        self.assertEqual({r["id"]: r["reason"] for r in list_activities(config)}, {"1001": "", "1002": "No file"})
        both = pd.Series([pd.Timestamp(date.today() - timedelta(days=1)) + pd.Timedelta(hours=7)])
        with patch("heatmap.admin.strava_export.start_times", return_value=both):
            self.assertEqual([r["id"] for r in list_activities(config)], ["1002"])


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
                patch.object(ha_options, "SHARE_DIR_ALT", root),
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
