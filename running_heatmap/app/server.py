"""Web server for the Home Assistant app.

Serves the map, the activity list and a small status API on one port, and
runs updates on a schedule in a separate low-priority process. The page works
from the first second, and an update that runs out of memory can't stop it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs
from urllib.parse import urlsplit

import ha_options
import ha_settings
import strava_upload
from heatmap import activity_detail
from heatmap import configure_logging
from heatmap import import_check
from heatmap import records
from heatmap import timelapse
from heatmap import year_review
from heatmap.admin import count_without_gps
from heatmap.admin import delete_activity
from heatmap.admin import include_short
from heatmap.admin import list_activities
from heatmap.admin import reimport_garmin
from heatmap.admin import restore_activity
from heatmap.admin import set_excluded
from heatmap.serve import HeatmapHandler
from main import config
from main import options
from main import RETRY_SOON

log = logging.getLogger("server")

APP_DIR = Path(__file__).resolve().parent
PORT = int(os.environ.get("HEATMAP_PORT") or 8099)
# Home Assistant checks the login, then forwards requests from this address.
# Nothing else may connect, because the app has no login of its own.
ALLOWED_CLIENTS = {"172.30.32.2", "127.0.0.1"}
MAX_BODY = 1_000_000
STARTED = time.time()

PAGES = {
    "/": APP_DIR / "shell.html",
    "/activities.html": APP_DIR / "heatmap" / "admin.html",
    "/import-test.html": APP_DIR / "import_test.html",
    "/records.html": APP_DIR / "records.html",
    "/activity.html": APP_DIR / "activity.html",
    "/year.html": APP_DIR / "year.html",
    "/timelapse.html": APP_DIR / "timelapse.html",
    "/settings.html": APP_DIR / "settings.html",
}


class Updater:
    """Runs main.py, one at a time, on a schedule or on request."""

    def __init__(self, interval_hours: int) -> None:
        self.interval_s = interval_hours * 3600
        self.lock = threading.Lock()  # held while anything changes the activity cache
        self.wake = threading.Event()
        self.state_lock = threading.Lock()
        self.running = False
        self.step = ""
        self.error: str | None = None
        self.retry_soon = False
        self.finished_at: float | None = None

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def request(self) -> bool:
        if self.running:
            return False
        self.wake.set()
        return True

    def request_after_this(self) -> None:
        """Update now, or straight after the update that is running."""
        self.wake.set()

    def _loop(self) -> None:
        full = True  # at start and on "Update now", check every period again
        while True:
            self.wake.clear()
            with self.lock:
                try:
                    self._run_once(full)
                except Exception:
                    log.exception("Could not run the update")
                    self.error = "The update could not be started. See the Log tab."
                finally:
                    self.running = False
            full = self.wake.wait(3600 if self.retry_soon else self.interval_s or None) or self.retry_soon

    def _run_once(self, full: bool) -> None:
        self.running, self.step = True, "Starting"
        tail: deque[str] = deque(maxlen=20)
        proc = subprocess.Popen(
            [sys.executable, "-u", str(APP_DIR / "main.py")],
            cwd=APP_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,  # universal newlines: progress bars split into lines too
            errors="replace",
            env={**os.environ, **({"HEATMAP_FULL_SYNC": "1"} if full else {})},
        )
        _be_gentle(proc.pid)
        last_logged = 0.0
        for raw in proc.stdout:
            line = raw.strip()
            if not line:
                continue
            progress = re.match(r"(.+?):\s+(\d+)%\|", line)
            if progress:
                self.step = f"{progress[1]} ({progress[2]}%)"
                # One progress line every 15 s is plenty in the Log tab.
                if time.monotonic() - last_logged < 15:  # noqa: PLR2004
                    continue
                last_logged = time.monotonic()
                line = self.step
            tail.append(line)
            print(line, flush=True)
        code = proc.wait()

        self.finished_at = time.time()
        self.retry_soon = code == RETRY_SOON
        if code == 0:
            self.error = None
        elif code == -9:  # noqa: PLR2004
            self.error = "The device ran out of memory. Lower “Map detail” in Settings."
        else:
            errors = [line for line in tail if line.startswith("ERROR: ")]
            self.error = _friendly(errors[-1][7:] if errors else f"The update stopped (code {code}). See the Log tab.")
        log.info("Update finished: %s", self.error or "OK")

    def status(self) -> dict:
        html = config.output_html_path()
        return {
            "started": STARTED,
            "running": self.running,
            "step": self.step if self.running else "",
            "error": self.error,
            "has_map": html.exists(),
            "map_version": int(html.stat().st_mtime) if html.exists() else 0,
            "finished_at": self.finished_at,
            "configured": bool(os.environ.get("GARMIN_API_KEY")) or _has_strava(),
            "strava_note": ha_options.strava_note(),
            "garmin_key": ha_options.garmin_key_expiry(options),
            "without_gps": count_without_gps(config),
        }


def _be_gentle(pid: int) -> None:
    """Lowest CPU priority, and first to be stopped if memory runs out, so an
    update never takes Home Assistant itself down."""
    for action in (
        lambda: os.setpriority(os.PRIO_PROCESS, pid, 19),
        lambda: Path(f"/proc/{pid}/oom_score_adj").write_text("1000"),
    ):
        try:
            action()
        except OSError as err:
            log.debug("Could not lower update priority: %s", err)


def _has_strava() -> bool:
    return (ha_options.STRAVA_DIR / "activities.csv").exists() or ha_options._newest_export() is not None


def _friendly(message: str) -> str:
    if message.startswith(("No activities loaded", "No profile produced")):
        return "No GPS activities were found yet. Upload your Strava export under Import test, or add a Garmin API key under Settings."
    return message


updater = Updater(int(options.get("update_every_hours", 24)))


class GarminCheck:
    """Runs the Garmin check in the background."""

    def __init__(self) -> None:
        self.running = False
        self.lines: list[str] = []
        self.rows: list[dict] = []

    def start(self) -> None:
        if not self.running:
            self.running, self.lines, self.rows = True, [], []
            threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            self.rows = import_check.garmin(config, self.lines.append)
        except Exception as err:
            log.exception("Garmin test failed")
            self.lines.append(f"✗ {type(err).__name__}: {err}")
        finally:
            self.running = False

    def state(self) -> dict:
        return {"running": self.running, "lines": list(self.lines), "rows": self.rows}


garmin_check = GarminCheck()


class Handler(HeatmapHandler):
    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, directory=str(config.output_dir()), **kwargs)

    def _allowed(self) -> bool:
        if self.client_address[0] in ALLOWED_CLIENTS:
            return True
        self.send_error(403)
        return False

    def end_headers(self) -> None:
        # Always revalidate, otherwise browsers show old tiles after an update.
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def list_directory(self, path: str) -> None:  # noqa: ARG002
        self.send_error(404)

    def do_HEAD(self) -> None:  # noqa: N802
        self.send_error(405)

    def do_GET(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        url = urlsplit(self.path)
        path, query = url.path, parse_qs(url.query)
        if path in PAGES:
            self._send(200, "text/html; charset=utf-8", PAGES[path].read_bytes())
        elif path == "/api/status":
            self._send_json(updater.status())
        elif path == "/api/settings":
            try:
                self._send_json({"settings": ha_settings.read()})
            except ha_settings.SettingsError as err:
                self._send_json({"error": str(err)})
        elif path == "/api/garmin-test":
            self._send_json(garmin_check.state())
        elif path == "/api/strava-test":
            self._send_json({
                "strava": import_check.strava_summary(config),
                "garmin": import_check.garmin_summary(config) | {"key_expiry": ha_options.garmin_key_expiry(options)},
                "left_out": import_check.left_out(config),
            })
        elif path in ("/api/activity", "/api/year", "/api/timelapse"):
            self._detail(path, query)
        elif path == "/api/records":
            try:
                self._send_json(records.build(config))
            except Exception as err:
                log.exception("Could not work out the records")
                self._send_json({"error": str(err)}, 500)
        elif path == "/api/activities":
            try:
                self._send_json(list_activities(config))
            except Exception as err:
                log.exception("Could not list activities")
                self._send_json({"error": str(err)}, 500)
        elif path.startswith("/map/"):
            self.path = path[len("/map") :]
            super().do_GET()
        else:
            self.send_error(404)

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if path == "/api/upload":
            self._upload(parse_qs(urlsplit(self.path).query))
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise TypeError
        except (ValueError, TypeError):
            self._send_json({"ok": False, "error": "bad request"}, 400)
            return

        if path == "/api/update":
            self._send_json({"ok": updater.request()})
        elif path == "/api/settings":
            try:
                ha_settings.save(body)
            except ha_settings.SettingsError as err:
                self._send_json({"ok": False, "error": str(err)})
                return
            self._send_json({"ok": True, "started": STARTED})
            log.info("Settings changed (%s), restarting", ", ".join(sorted(body)))
            # A moment later, so the answer reaches the browser first.
            threading.Timer(1, ha_settings.restart).start()
        elif path == "/api/settings-key":
            try:
                self._send_json({"ok": True, "key": ha_settings.key(str(body.get("name") or ""))})
            except ha_settings.SettingsError as err:
                self._send_json({"ok": False, "error": str(err)})
        elif path == "/api/upload-cancel":
            strava_upload.cancel(str(body.get("id") or ""))
            self._send_json({"ok": True})
        elif path == "/api/garmin-test":
            garmin_check.start()
            self._send_json({"ok": True})
        elif path == "/api/exclude":
            source, ids = body.get("source"), body.get("ids")
            if source not in ("strava", "garmin") or not isinstance(ids, list):
                self._send_json({"ok": False, "error": "bad request"}, 400)
                return
            with updater.state_lock:
                set_excluded(config, source, [str(i) for i in ids], bool(body.get("excluded")))
            self._send_json({"ok": True})
        elif path == "/api/reimport":
            self._reimport(str(body.get("id") or ""))
        elif path == "/api/include":
            self._include(body.get("routes"))
        elif path in ("/api/delete", "/api/restore"):
            self._delete_or_restore(path == "/api/delete", str(body.get("source") or ""), str(body.get("id") or ""))
        else:
            self.send_error(404)

    def _upload(self, query: dict) -> None:
        """One piece of a Strava export ZIP."""

        def value(name: str) -> str:
            return (query.get(name) or [""])[0]

        try:
            length, offset, total = int(self.headers.get("Content-Length") or 0), int(value("offset")), int(value("total"))
        except ValueError:
            self._send_json({"ok": False, "error": "bad request"}, 400)
            return
        if not 0 < length <= strava_upload.MAX_PIECE:
            self._send_json({"ok": False, "error": "bad request"}, 400)
            return
        piece = self.rfile.read(length)
        if len(piece) != length:
            return  # the connection broke; the browser sends this piece again
        try:
            result = strava_upload.add_piece(value("id"), offset, total, piece)
        except strava_upload.UploadError as err:
            self._send_json({"ok": False, "error": str(err)})
            return
        except OSError as err:
            log.exception("Upload failed")
            self._send_json({"ok": False, "error": f"The file could not be saved: {err.strerror or err}"})
            return
        if result["done"]:
            log.info("Strava export uploaded (%d MB)", total // 2**20)
            updater.request_after_this()
        self._send_json(result)

    def _reimport(self, activity_id: str) -> None:
        if not re.fullmatch(r"\w+", activity_id):
            self._send_json({"ok": False, "error": "bad request"}, 400)
            return
        if not updater.lock.acquire(blocking=False):
            self._send_json({"ok": False, "error": "An update is running. Try again when it has finished."})
            return
        try:
            self._send_json(reimport_garmin(config, activity_id))
        except Exception as err:
            log.exception("Re-import failed")
            self._send_json({"ok": False, "error": str(err)})
        finally:
            updater.lock.release()

    def _detail(self, path: str, query: dict) -> None:
        try:
            if path == "/api/activity":
                data = activity_detail.build(config, (query.get("id") or [""])[0])
                if data is None:
                    self._send_json({"error": "That activity wasn't found."}, 404)
                    return
            elif path == "/api/year":
                year = (query.get("y") or [""])[0]
                data = year_review.build(config, int(year) if year.isdigit() else None)
            else:
                data = timelapse.build(config)
            self._send_json(data)
        except Exception as err:
            log.exception("%s failed", path)
            self._send_json({"error": str(err)}, 500)

    def _include(self, routes: object) -> None:
        if not isinstance(routes, list) or not routes or not all(
            isinstance(r, str) and re.fullmatch(r"[sg]-[\w.\-]+", r) for r in routes
        ):
            self._send_json({"ok": False, "error": "bad request"}, 400)
            return
        if not updater.lock.acquire(blocking=False):
            self._send_json({"ok": False, "error": "An update is running. Try again when it has finished."})
            return
        try:
            self._send_json(include_short(config, routes))
        except Exception as err:
            log.exception("Include failed")
            self._send_json({"ok": False, "error": str(err)})
        finally:
            updater.lock.release()

    def _delete_or_restore(self, delete: bool, source: str, activity_id: str) -> None:  # noqa: FBT001
        if source not in ("strava", "garmin") or not re.fullmatch(r"\w+", activity_id):
            self._send_json({"ok": False, "error": "bad request"}, 400)
            return
        # The update writes the same files, so wait for it rather than lose a change.
        if not updater.lock.acquire(blocking=False):
            self._send_json({"ok": False, "error": "An update is running. Try again when it has finished."})
            return
        if not delete and source == "strava" and ha_options._newest_export() is None:
            updater.lock.release()
            self._send_json({"ok": False, "error": "Restoring needs your Strava export ZIP in the share folder, "
                             "because the activity is read from it again. Upload it on this page and try again."})
            return
        try:
            action = delete_activity if delete else restore_activity
            self._send_json(action(config, source, activity_id))
        except Exception as err:
            log.exception("Delete or restore failed")
            self._send_json({"ok": False, "error": str(err)})
        finally:
            updater.lock.release()

    def _send_json(self, payload: object, status: int = 200) -> None:
        self._send(status, "application/json", json.dumps(payload).encode())

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: object) -> None:
        pass  # a map view is hundreds of requests; keep the Log tab readable


def main() -> None:
    configure_logging()
    logging.getLogger("httpx").setLevel(logging.WARNING)
    config.output_dir().mkdir(parents=True, exist_ok=True)
    try:
        ha_options.SHARE_DIR.mkdir(parents=True, exist_ok=True)
        strava_upload.clean_up()
    except OSError as err:
        log.warning("Could not create %s: %s", ha_options.SHARE_DIR, err)
    updater.start()
    log.info("Running Heatmap is ready. Open it from the Home Assistant sidebar.")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
