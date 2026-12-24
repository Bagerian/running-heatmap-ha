from __future__ import annotations

import gzip
import io
import json
import tempfile
import unittest
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pandas as pd

import ha_options
import ha_settings
import strava_upload
from heatmap import activities
from heatmap import admin
from heatmap import effort_stats
from heatmap import import_check
from heatmap import layer_panel
from heatmap import records
from heatmap import year_review
from heatmap.admin import count_without_gps
from heatmap.admin import list_activities
from heatmap.config import Config
from heatmap.config import LOCAL_ZONE
from heatmap.route_store import DELETED
from heatmap.route_store import NO_GPS
from heatmap.route_store import OK
from heatmap.route_store import read_route
from heatmap.route_store import RouteStore
from heatmap.route_store import SHORT
from heatmap.route_store import UNREADABLE
from heatmap.sources import garmin
from heatmap.sources.strava_csv import parse_date
from heatmap.sources.strava_csv import read_activities
from heatmap.tiles import build_pyramid
from heatmap.tiles import fit_zoom_to_memory
from heatmap.tracks import Track


def _gpx(extent: float = 0.01) -> bytes:
    """A straight route, `extent` degrees long. 0 means no GPS at all."""
    points = "".join(f'<trkpt lat="{50 + extent * i / 50}" lon="18.1"/>' for i in range(51)) if extent else ""
    return f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>{points}</trkseg></trk></gpx>'.encode()


def _garmin_zip(extent: float = 0.01) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("123_ACTIVITY.gpx", _gpx(extent))
    return buf.getvalue()


class FakeGarmin:
    """Answers like Garmin's Personal API, including pages of 20."""

    def __init__(
        self,
        days_ago: list[int],
        no_file: set[int] = frozenset(),
        status: int = 200,
        indoor: set[int] = frozenset(),
        page: int = 20,
        refused: set[int] = frozenset(),
        short: set[int] = frozenset(),
    ) -> None:
        self.refused, self.short = refused, short
        self.days_ago, self.no_file, self.status, self.indoor, self.page = days_ago, no_file, status, indoor, page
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
            since = q.get("startDate", "2000-01-01")
            self.since.append(since)
            items = [self._item(d) for d in self.days_ago if self._day(d).isoformat() >= since]
            return httpx.Response(200, json=items[int(q["start"]) :][: min(int(q["limit"]), self.page)])
        number = int(path.rsplit("/", 1)[1])
        # Garmin sends this type and refuses requests that do not list it.
        if "application/x-zip-compressed" not in request.headers["Accept"]:
            return httpx.Response(406)
        self.downloads.append(str(number))
        if number in self.refused:
            return httpx.Response(406)
        return httpx.Response(404) if number in self.no_file else httpx.Response(
            200, content=_garmin_zip(0 if number in self.indoor else 0.0015 if number in self.short else 0.01)
        )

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


class ShortRouteTests(unittest.TestCase):
    """Small routes are left out, but a real walk there and back is not."""

    @staticmethod
    def _walk(*legs: tuple[float, float], step: float = 0.00005) -> list[list[float]]:
        # Points every ~5 m along straight legs, starting near Grabów.
        points, lat, lon = [[51.5, 18.1]], 51.5, 18.1
        for dlat, dlon in legs:
            n = max(1, round(max(abs(dlat), abs(dlon)) / step))
            for _ in range(n):
                lat, lon = lat + dlat / n, lon + dlon / n
                points.append([lat, lon])
        return points

    def _state(self, points: list[list[float]]) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            store = RouteStore(Path(tmp) / "routes")
            with patch("heatmap.route_store.read_track", return_value=points):
                return store.add("g-1", Path(tmp) / "x.fit")

    def test_rule(self) -> None:
        # 180 m straight: small and short.
        self.assertEqual(self._state(self._walk((0.00162, 0))), SHORT)
        # 240 m up the road and back (485 m) inside a 190 m box: a real walk.
        self.assertEqual(self._state(self._walk((0.0017, 0.0022), (-0.0017, -0.0022))), OK)
        # Wandering 2 km inside 60 m: GPS jitter indoors, however long.
        self.assertEqual(self._state(self._walk(*[(0.0005, 0), (-0.0005, 0)] * 18)), SHORT)

    def test_stored_short_routes_are_checked_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RouteStore(Path(tmp) / "routes")
            there_and_back = self._walk((0.0017, 0.0022), (-0.0017, -0.0022))
            with patch("heatmap.route_store.read_track", return_value=there_and_back):
                store.add("g-1", Path(tmp) / "x.fit")
            store._index["g-1"] = {"short": store._index["g-1"]}  # as the old rule left it
            self.assertEqual(store.state("g-1"), SHORT)
            self.assertEqual(store.recheck_short(), 1)
            self.assertEqual(store.state("g-1"), OK)


class GarminTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = RouteStore(self.dir / "routes")

    @staticmethod
    @contextmanager
    def _online(server: FakeGarmin) -> Iterator[None]:
        real = httpx.Client
        with (
            patch.object(garmin.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(server), **kw)),
            patch.object(garmin.time, "sleep"),
        ):
            yield

    def _sync(self, server: FakeGarmin, strava: pd.Series | None = None, key: str = "key") -> int:
        with self._online(server):
            return garmin.sync(self.dir, self.store, key, strava)

    def _config(self) -> Config:
        config = Config(
            garmin_cache_dir=str(self.dir),
            activities_dir=str(self.dir / "none"),
            activity_type_profiles={"all": ["Run", "Trail Run"]},
        )
        config.route_dir = lambda: self.dir / "routes"
        return config

    def test_small_pages_lose_nothing(self) -> None:
        self.assertEqual(self._sync(FakeGarmin(list(range(25)), page=7)), 25)

    def test_short_route_is_kept_off_the_map_until_included(self) -> None:
        server = FakeGarmin([1, 2], short={1002})
        self.assertEqual(self._sync(server), 1)
        self.assertEqual(self.store.state("g-1002"), SHORT)
        self.assertEqual(self._sync(server), 0)
        self.assertEqual(server.downloads.count("1002"), 1)
        rows = import_check.left_out(self._config())
        self.assertEqual([(r["reason"], r["include"]) for r in rows], [("Too short (under 200 m)", "g-1002")])
        self.assertEqual(admin.include_short(self._config(), ["g-1002"]), {"ok": True, "included": 1})
        self.assertEqual(RouteStore(self.dir / "routes").state("g-1002"), OK)
        # And it reaches the map: nothing further down drops small routes.
        df = activities.load_all(self._config())
        self.assertIn("garmin-1002", set(df["activity_id"]))

    def test_old_no_gps_decisions_are_checked_once_more(self) -> None:
        # As left by 2.10: a short walk stored as "no GPS" and skipped.
        garmin._write_json(self.dir / "index.json", [{"id": "1002", "start_local": "2026-12-21 12:27:00", "name": "Walk", "type": "Run", "skip": True}])
        garmin._write_json(self.dir / "state.json", {"since": "2000-01-01"})
        self.store._index["g-1002"] = []
        server = FakeGarmin([2], short={1002})
        self._sync(server)
        self.assertEqual(self.store.state("g-1002"), SHORT)
        self._sync(server)
        self.assertEqual(server.downloads.count("1002"), 1)

    def test_indoor_activity_is_remembered_but_not_stored(self) -> None:
        server = FakeGarmin([1, 2, 3], indoor={1002})
        self.assertEqual(self._sync(server), 2)
        self.assertEqual(self._sync(server), 0)
        self.assertEqual(server.downloads.count("1002"), 1)
        self.assertEqual(list((self.dir / "activities").iterdir()), [])
        self.assertEqual(len(list((self.dir / "routes").glob("*.route"))), 2)
        self.assertEqual({r["id"] for r in list_activities(self._config())}, {"1001", "1003"})
        self.assertEqual(count_without_gps(self._config()), 1)

    def test_connection_check_explains_everything(self) -> None:
        server = FakeGarmin([1, 2, 60], indoor={1002})
        self._sync(server)
        lines: list[str] = []
        with self._online(server), patch.dict("os.environ", {"GARMIN_API_KEY": "key"}):
            rows = import_check.garmin(self._config(), lines.append)
        results = {r["id"]: r["result"] for r in rows}
        self.assertEqual((results["1001"], results["1002"]), ("On the map", "No GPS, left out"))
        self.assertIn("Before the start date", results["1060"])
        self.assertIn("51 GPS points", "\n".join(lines))
        lines.clear()
        with self._online(server), patch.dict("os.environ", {"GARMIN_API_KEY": "secret-key"}):
            import_check.garmin(self._config(), lines.append)
        self.assertIn("refused the API key", "\n".join(lines))
        self.assertNotIn("secret-key", "\n".join(lines))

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

    def test_one_refused_download_does_not_stop_the_rest(self) -> None:
        self.assertEqual(self._sync(FakeGarmin([1, 2, 3], refused={1001})), 2)
        self.assertEqual(self._sync(FakeGarmin([1, 2, 3])), 1)  # tried again later

    def test_clear_errors(self) -> None:
        with self.assertRaises(garmin.GarminAuthError):
            self._sync(FakeGarmin([1]), key="wrong")
        with self.assertRaises(garmin.GarminBusyError):
            self._sync(FakeGarmin([1], status=429))

    def test_indoor_is_skipped_without_download(self) -> None:
        server = FakeGarmin([1, 2])
        original = server._item

        def item(ago: int) -> dict:
            a = original(ago)
            if ago == 2:  # noqa: PLR2004
                a.update(distance=0.0, activityType={"typeKey": "strength_training"})
            return a

        server._item = item
        self.assertEqual(self._sync(server), 1)
        self.assertEqual(server.downloads, ["1001"])
        rows = import_check.left_out(self._config())
        self.assertEqual([(r["source"], r["reason"], r["name"]) for r in rows], [("Garmin", "No GPS", "Run")])

    def test_activities_page_lists_shared_activity_once(self) -> None:
        self._sync(FakeGarmin([1, 2]))
        self.assertEqual({r["id"]: r["reason"] for r in list_activities(self._config())}, {"1001": "", "1002": ""})
        both = pd.Series([pd.Timestamp(date.today() - timedelta(days=1)) + pd.Timedelta(hours=7)])
        with patch("heatmap.admin.strava_export.start_times", return_value=both):
            self.assertEqual([r["id"] for r in list_activities(self._config())], ["1002"])


class CleanupTests(unittest.TestCase):
    def test_images_of_types_without_activities_are_removed(self) -> None:
        from heatmap import _remove_unused_profiles  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            for name in ("all", "hikes"):
                (out / "tiles" / name).mkdir(parents=True)
                (out / f"_activities_{name}.json").write_text("{}")
            _remove_unused_profiles(out, {"all"})
            self.assertEqual(sorted(p.name for p in (out / "tiles").iterdir()), ["all"])
            self.assertEqual([p.name for p in out.glob("_activities_*")], ["_activities_all.json"])


class EffortTests(unittest.TestCase):
    @staticmethod
    def _run(speeds: list[float]) -> list[list]:
        """Points one second apart going north, at the given speeds in m/s."""
        points, lat = [], 50.0
        for t, v in enumerate(speeds):
            points.append([lat, 18.0, v, 150, 100.0, float(t), None, None, 12.0])
            lat += v / 111_195
        return points

    def test_best_efforts(self) -> None:
        # 2 km at 4 m/s, then 1 km at 5 m/s.
        stats = effort_stats.compute(self._run([4.0] * 500 + [5.0] * 200))
        self.assertAlmostEqual(stats["best"]["1 km"], 200, delta=2)
        self.assertAlmostEqual(stats["best"]["2 km"], 450, delta=3)
        self.assertNotIn("5 km", stats["best"])
        self.assertEqual(stats["hr"], [150, 150])
        self.assertEqual(stats["temp"], [12.0, 12.0, 12.0])

    def test_gps_jump_is_ignored(self) -> None:
        points = self._run([4.0] * 400)
        points[200][0] += 0.01  # one point 1 km off
        self.assertAlmostEqual(effort_stats.compute(points)["best"]["1 km"], 250, delta=3)

    def test_unbelievable_efforts_are_left_out(self) -> None:
        def act(best: dict, km: float = 10) -> dict:
            return {"stats": {"best": best}, "km": km}

        self.assertEqual(records._best(act({"1 km": 240}), "1 km"), 240)
        self.assertIsNone(records._best(act({"1 km": 100}), "1 km"))  # faster than the world record
        self.assertIsNone(records._best(act({"1 km": 1000}), "1 km"))  # walking pace
        self.assertIsNone(records._best(act({"Marathon": 12000}, km=8), "Marathon"))  # longer than the run
        self.assertEqual(records._best(act({"100 m": 20, "400 m": 90}), "100 m"), 20)
        self.assertIsNone(records._best(act({"100 m": 10, "400 m": 90}), "100 m"))  # doesn't fit its 400 m

    def test_detail_for_the_activity_panel(self) -> None:
        # 2 km at 4 m/s, then 1 km at 5 m/s, then 300 m at 3 m/s.
        stats = effort_stats.compute(self._run([4.0] * 500 + [5.0] * 200 + [3.0] * 100))
        self.assertEqual(stats["dv"], effort_stats.DETAIL_VERSION)
        self.assertEqual(len(stats["splits"]), 3)
        self.assertAlmostEqual(stats["splits"][0], 250, delta=2)
        self.assertAlmostEqual(stats["splits"][2], 200, delta=2)
        self.assertAlmostEqual(stats["rest"][0], 300, delta=5)
        self.assertLessEqual(len(stats["elev"]), effort_stats.PROFILE_POINTS)
        self.assertEqual(stats["hrp"][0][1], 150)
        self.assertAlmostEqual(stats["elev"][-1][0], 3.3, delta=0.05)  # km along the route

    def test_old_stats_are_filled_in_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = RouteStore(Path(tmp) / "routes")
            with patch("heatmap.route_store.read_track", return_value=self._run([4.0] * 400)):
                store.add("s-1.gpx", Path(tmp) / "x.gpx")
            self.assertEqual(store.needs_stats("s-"), 0)
            store._stats["s-1.gpx"].pop("dv")  # as stored before the detail panel
            self.assertEqual(store.needs_stats("s-"), 1)
            self.assertIsNotNone(store.stats("s-1.gpx"))  # records keep working meanwhile

    def test_no_times_no_efforts(self) -> None:
        points = [p[:5] + [None] + p[6:] for p in self._run([4.0] * 400)]
        self.assertEqual(effort_stats.compute(points)["best"], {})


class RouteStoreTests(unittest.TestCase):
    def test_route_is_small_and_exact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "1.gpx"
            raw.write_bytes(_gpx())
            store = RouteStore(Path(tmp) / "routes")
            self.assertEqual(store.add("a", raw), OK)
            self.assertFalse(raw.exists())
            points = read_route(store.path("a"))
            self.assertEqual(len(points), 51)
            self.assertEqual(points[0], [50.0, 18.1])
            self.assertAlmostEqual(points[-1][0], 50.01)

    def test_unreadable_file_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "1.fit"
            raw.write_bytes(b"nonsense")
            store = RouteStore(Path(tmp) / "routes")
            self.assertEqual(store.add("a", raw), UNREADABLE)
            self.assertTrue(raw.exists())
            self.assertIsNone(store.state("a"))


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

    def test_temperatures_by_column_name(self) -> None:
        row = _row(1, "8 gru 2025, 15:45:52", "Bieg", "10", "10000")
        pl = self._read(PL + ",Maks. temperatura,Średnia temperatura,Temperatura pogody", row + ',,,"-3,5"')
        self.assertTrue(pd.isna(pl["Watch Temperature"].iloc[0]))
        self.assertEqual(pl["Weather Temperature"].iloc[0], -3.5)
        en = self._read(PL + ",Max Temperature,Average Temperature,Weather Temperature", row + ",,21,")
        self.assertEqual(en["Watch Temperature"].iloc[0], 21)
        self.assertTrue(pd.isna(en["Weather Temperature"].iloc[0]))
        # No temperature columns at all: empty, not an error.
        self.assertTrue(self._read(PL, row)["Weather Temperature"].isna().all())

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

    def test_deleted_activity_is_not_read_again_until_restored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            row = _row(1, "8 gru 2025, 15:45:52", "Bieg", "1", "10520.3").replace("fit.gz", "gpx.gz")
            with zipfile.ZipFile(root / "export_1.zip", "w") as zf:
                zf.writestr("export/activities.csv", "\n".join([PL, row]))
                zf.writestr("export/activities/1.gpx.gz", gzip.compress(_gpx()))
            data = root / "data"
            data.mkdir()
            config = Config()
            config.route_dir = lambda: data / "routes"
            with (
                patch.object(ha_options, "SHARE_DIR", root),
                patch.object(ha_options, "SHARE_DIR_ALT", root),
                patch.object(ha_options, "DATA_ROOT", data),
                patch.object(ha_options, "STRAVA_DIR", data / "strava_export"),
            ):
                ha_options.import_strava_export(config)
                store = RouteStore(data / "routes")
                store.delete("s-1.gpx.gz", {"source": "strava", "id": "1", "date": "2025-12-08", "name": "", "type": "Run"})
                store.save()
                # Reading the whole export again leaves it deleted.
                (data / "strava_import.txt").unlink()
                ha_options.import_strava_export(config)
                store = RouteStore(data / "routes")
                self.assertEqual(store.state("s-1.gpx.gz"), DELETED)
                self.assertFalse(store.path("s-1.gpx.gz").exists())
                self.assertEqual(list(store.deleted().values())[0]["id"], "1")
                # Restored: read again at the next update.
                store.forget("s-1.gpx.gz")
                store.save()
                (data / "strava_import.txt").unlink()
                ha_options.import_strava_export(config)
                self.assertEqual(RouteStore(data / "routes").state("s-1.gpx.gz"), OK)

    def test_strava_zip_keeps_only_routes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [_row(i, "8 gru 2025, 15:45:52", "Bieg", "1", "10520.3").replace("fit.gz", "gpx.gz") for i in (1, 2)]

            def export(path: Path, rows: list[str]) -> None:
                with zipfile.ZipFile(path, "w") as zf:
                    zf.writestr("export/activities.csv", "\n".join([PL, *rows]))
                    zf.writestr("export/activities/1.gpx.gz", gzip.compress(_gpx()))
                    zf.writestr("export/activities/2.gpx.gz", gzip.compress(_gpx(0)))
                    zf.writestr("export/activities/../../evil.gpx", _gpx())

            export(root / "export_1.zip", rows)
            data = root / "data"
            data.mkdir()
            config = Config()
            config.route_dir = lambda: data / "routes"
            with (
                patch.object(ha_options, "SHARE_DIR", root),
                patch.object(ha_options, "SHARE_DIR_ALT", root),
                patch.object(ha_options, "DATA_ROOT", data),
                patch.object(ha_options, "STRAVA_DIR", data / "strava_export"),
            ):
                ha_options.import_strava_export(config)
                self.assertIn("1 activities with GPS", ha_options.strava_note())
                store = RouteStore(data / "routes")
                self.assertEqual((store.state("s-1.gpx.gz"), store.state("s-2.gpx.gz")), (OK, NO_GPS))
                self.assertEqual(store.names(), ["s-1.gpx.gz", "s-2.gpx.gz"])
                self.assertEqual(list((data / "strava_export" / "activities").iterdir()), [])
                self.assertFalse((root.parent / "evil.gpx").exists())
                # The ZIP can be deleted afterwards.
                (root / "export_1.zip").unlink()
                ha_options.import_strava_export(config)
                self.assertEqual(RouteStore(data / "routes").state("s-1.gpx.gz"), OK)


class RecordsFromTests(unittest.TestCase):
    def test_day_month_or_nothing(self) -> None:
        for text, day in (
            ("2026-05", date(2026, 5, 1)), ("2026-05-14", date(2026, 5, 14)), ("", date.min), ("2026-02-31", date.min),
        ):  # fmt: skip
            self.assertEqual(Config(records_from=text).records_since(), day)


class GarminKeyTests(unittest.TestCase):
    def test_key_expiry(self) -> None:
        def key(created: str, valid: str, today: date, api_key: str = "k") -> dict | None:
            options = {"garmin_api_key": api_key, "garmin_key_created": created, "garmin_key_valid": valid}
            return ha_options.garmin_key_expiry(options, today)

        self.assertEqual(
            key("2026-01-01", "1 year", date(2026, 12, 11)), {"expires": "2027-01-01", "days_left": 21, "warn": True}
        )
        self.assertFalse(key("2026-01-01", "1 year", date(2026, 12, 10))["warn"])
        self.assertFalse(key("2026-01-01", "30 days", date(2026, 1, 23))["warn"])
        self.assertTrue(key("2026-01-01", "30 days", date(2026, 1, 24))["warn"])
        self.assertEqual(key("2026-01-01", "30 days", date(2026, 2, 2))["days_left"], -2)
        self.assertIsNone(key("", "1 year", date(2026, 1, 1)))
        self.assertIsNone(key("2026-01-01", "No reminder", date(2026, 12, 31)))
        self.assertEqual(key("2026-01-01", "Not sure", date(2026, 1, 1))["days_left"], 365)
        self.assertIsNone(key("2026-02-31", "1 year", date(2026, 3, 1)))
        self.assertIsNone(key("2026-01-01", "1 year", date(2026, 3, 1), api_key=""))


class SettingsTests(unittest.TestCase):
    def _supervisor(self, stored: dict) -> list:
        """Answers like Home Assistant and returns what the app saves."""
        sent: list = []

        def request(method: str, url: str, **kwargs: object) -> httpx.Response:
            if method == "POST":
                sent.append(kwargs["json"]["options"])
            return httpx.Response(200, json={"result": "ok", "data": {"options": stored}})

        for p in (patch.dict("os.environ", {"SUPERVISOR_TOKEN": "t"}), patch.object(httpx, "request", request)):
            p.start()
            self.addCleanup(p.stop)
        return sent

    def _data(self, options: dict) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "options.json").write_text(json.dumps(options))
        for p in (
            patch.object(ha_options, "OPTIONS_PATH", root / "options.json"),
            patch.object(ha_settings, "DATA_ROOT", root),
        ):
            p.start()
            self.addCleanup(p.stop)
        return root

    def test_keys_stay_hidden_and_other_settings_are_kept(self) -> None:
        stored = {"garmin_api_key": "secret-1", "stadia_api_key": "!secret stadia", "max_detail": 15}
        sent = self._supervisor(stored)
        self.assertEqual(ha_settings.read(), {"garmin_api_key": True, "stadia_api_key": True, "max_detail": 15})
        self.assertEqual(ha_settings.key("garmin_api_key"), "secret-1")
        with self.assertRaises(ha_settings.SettingsError):
            ha_settings.key("other")
        ha_settings.save({"max_detail": 14})
        self.assertEqual(sent, [stored | {"max_detail": 14}])
        for wrong in ({}, {"boot": "manual"}):
            with self.assertRaises(ha_settings.SettingsError):
                ha_settings.save(wrong)

    def test_settings_in_groups_are_moved_back(self) -> None:
        # Home Assistant adds the defaults to what 2.20.0 saved.
        sent = self._supervisor(
            {"garmin_api_key": "", "include_walks": False, "max_detail": 15, "garmin": {"api_key": "k"}}
            | {"map": {"include_walks": True, "detail": 13}}
        )
        self._data({"garmin_api_key": "", "include_walks": False, "max_detail": 15})
        ha_settings._ungroup()
        self.assertEqual(sent, [{"garmin_api_key": "k", "include_walks": True, "max_detail": 13}])
        self.assertEqual(ha_options.load_options(), sent[0])

    def test_nothing_to_move(self) -> None:
        sent = self._supervisor({"garmin_api_key": "k"})
        ha_settings._ungroup()
        self.assertEqual(sent, [])

    def test_new_key_gets_todays_date(self) -> None:
        today = datetime.now(LOCAL_ZONE).date().isoformat()

        def start(root: Path, options: dict) -> str:
            (root / "options.json").write_text(json.dumps(options))
            ha_settings._date_new_key()
            return ha_options.load_options().get("garmin_key_created", "")

        self._supervisor({})
        root = self._data({})
        (root / "outputs").mkdir()
        # A key from before this version: its age is unknown.
        self.assertEqual(start(root, {"garmin_api_key": "a"}), "")
        self.assertEqual(start(root, {"garmin_api_key": "b"}), today)
        self.assertEqual(start(root, {"garmin_api_key": "b", "garmin_key_created": "2026-01-02"}), "2026-01-02")
        # A new key with its own date, one without, and one without a reminder.
        self.assertEqual(start(root, {"garmin_api_key": "c", "garmin_key_created": "2026-03-04"}), "2026-03-04")
        self.assertEqual(start(root, {"garmin_api_key": "d", "garmin_key_created": "2026-03-04"}), today)
        self.assertEqual(
            start(root, {"garmin_api_key": "e", "garmin_key_created": today, "garmin_key_valid": "No reminder"}), today
        )
        self.assertNotIn('"e"', (root / "garmin_key.json").read_text())

    def test_settings_match_the_app_configuration(self) -> None:
        page = (Path(ha_settings.__file__).parent / "settings.html").read_text()
        for name in ha_settings.NAMES:
            self.assertIn(f'["{name}", ', page)
        self.assertEqual(set(ha_settings.GROUPED.values()), ha_settings.NAMES)
        path = Path(ha_settings.__file__).parent.parent / "config.yaml"
        if not path.exists():  # not part of the installed app
            self.skipTest("config.yaml not here")
        for block in path.read_text().split("\noptions:\n")[1].split("\nschema:\n"):
            names = {line.split(":")[0].strip() for line in block.splitlines() if not line.strip().startswith("#")}
            self.assertEqual(names, ha_settings.NAMES)


class UploadTests(unittest.TestCase):
    ID = "0123456789abcdef"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.share = Path(tmp.name)
        share = patch.object(ha_options, "SHARE_DIR", self.share)
        share.start()
        self.addCleanup(share.stop)

    def _zip(self, name: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(name, "x" * 500)
        return buf.getvalue()

    def test_pieces_become_the_export(self) -> None:
        data = self._zip("export_1/activities.csv")
        n = len(data)
        self.assertEqual(strava_upload.add_piece(self.ID, 0, n, data[:100])["received"], 100)
        # The answer got lost and the browser sends the same piece again.
        self.assertEqual(strava_upload.add_piece(self.ID, 0, n, data[:100])["received"], 100)
        self.assertTrue(strava_upload.add_piece(self.ID, 100, n, data[100:])["done"])
        self.assertEqual((self.share / strava_upload.NAME).read_bytes(), data)
        self.assertEqual(ha_options._newest_export()[0].name, strava_upload.NAME)
        self.assertEqual(len(list(self.share.iterdir())), 1)

    def test_wrong_files_are_refused(self) -> None:
        (self.share / strava_upload.NAME).write_bytes(b"previous")
        for data in (self._zip("photos/cat.jpg"), b"not a zip"):
            with self.assertRaises(strava_upload.UploadError):
                strava_upload.add_piece(self.ID, 0, len(data), data)
        with self.assertRaises(strava_upload.UploadError):
            strava_upload.add_piece("../../etc/x", 0, 3, b"abc")
        # The export that was there is untouched, and nothing is left behind.
        self.assertEqual([p.read_bytes() for p in self.share.iterdir()], [b"previous"])


class ExcludeListTests(unittest.TestCase):
    def test_damaged_exclude_list_can_be_used_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "overrides.json"
            path.write_text('{"excluded_strava_ids": ["1"')
            data = admin._load_overrides(path)
            self.assertEqual(data, {"excluded_strava_ids": [], "excluded_garmin_ids": []})
            data["excluded_garmin_ids"] = ["7"]
            admin._save_overrides(path, data)
            self.assertEqual(admin._load_overrides(path)["excluded_garmin_ids"], ["7"])
            self.assertEqual([p.name for p in Path(tmp).iterdir()], ["overrides.json"])


if __name__ == "__main__":
    unittest.main()


class GoalAndYearTests(unittest.TestCase):
    @staticmethod
    def _act(day: str, km: float, kind: str = "Run", best5: float | None = None) -> dict:
        d = datetime.fromisoformat(day)
        return {"day": d.date(), "start": d, "km": km, "secs": km * 360, "elev": 10, "type": kind, "run": kind == "Run",
                "stats": {"best": {"5 km": best5}} if best5 else {}, "route": "x", "id": day, "source": "strava", "name": ""}

    def test_goals(self) -> None:
        config = Config()
        self.assertIsNone(records._goals(config, []))
        config.goal_year_km, config.goal_week_km, config.goal_week_runs = 1200, 25, 3
        runs = [self._act("2026-12-21", 10), self._act("2026-12-22", 8), self._act("2026-12-01", 5), self._act("2025-12-30", 99)]
        g = records._goals(config, runs, today=date(2026, 12, 23))
        self.assertEqual(g["year_km"], 23)
        self.assertEqual(g["week_km"], 18)  # Monday 21 Dec onwards
        self.assertEqual(g["week_runs"], 2)
        self.assertEqual(g["month_km"], 23)
        self.assertEqual(len(g["cumulative"]), date(2026, 12, 23).timetuple().tm_yday)
        self.assertEqual(g["cumulative"][-1], 23)

    def test_year_review(self) -> None:
        acts = [self._act("2025-06-01", 5, best5=1500), self._act("2026-03-01", 6, best5=1600),
                self._act("2026-05-02", 7, best5=1450), self._act("2026-05-03", 3, "Walk")]
        with patch.object(records, "activities", return_value=acts), patch.object(year_review, "_routes", return_value=[]):
            y = year_review.build(Config())
        self.assertEqual(y["years"], [2026, 2025])
        self.assertEqual(y["year"], 2026)
        self.assertEqual(y["km"], 16)
        self.assertEqual(y["biggest_month"], {"month": 5, "km": 10})
        self.assertEqual(y["best_5k"], {"secs": 1450, "before": 1500})
        self.assertEqual(y["new_bests"], 1)  # only 2 May beat the best so far
        self.assertEqual(y["streak"]["count"], 2)
        self.assertEqual(dict(y["types"]), {"Run": 2, "Walk": 1})
        self.assertEqual(y["months_before"][5], 5)
        self.assertEqual(y["days"]["2026-05-02"], 7)
        self.assertEqual(sum(y["start_hours"]), 3)


