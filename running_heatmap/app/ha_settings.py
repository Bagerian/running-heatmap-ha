"""Reads and changes this app's own settings, for the Settings page.

They stay in Home Assistant, which also shows them on the Configuration tab.
An app may do this for itself through the Supervisor without extra rights.
The page only learns whether a key is set. The key itself is sent when the user
presses Show.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from hashlib import sha256

import httpx

import ha_options
from heatmap.config import DATA_ROOT
from heatmap.config import LOCAL_ZONE

log = logging.getLogger(__name__)

URL = os.environ.get("HEATMAP_SUPERVISOR_URL") or "http://supervisor"
SECRET = {"garmin_api_key", "stadia_api_key"}
NAMES = SECRET | {
    "garmin_key_created", "garmin_key_valid", "records_from", "new_record_days", "goal_year_km", "goal_month_km",
    "goal_week_km", "goal_week_runs", "update_every_hours", "max_detail", "include_walks", "include_rides",
}  # fmt: skip
# Only version 2.20.0 stored the settings in groups: (group, name in it) -> name.
GROUPED = {
    ("garmin", "api_key"): "garmin_api_key", ("garmin", "key_created"): "garmin_key_created",
    ("garmin", "key_valid"): "garmin_key_valid", ("garmin", "update_every_hours"): "update_every_hours",
    ("goals", "year_km"): "goal_year_km", ("goals", "month_km"): "goal_month_km",
    ("goals", "week_km"): "goal_week_km", ("goals", "week_runs"): "goal_week_runs",
    ("records", "count_from"): "records_from", ("records", "new_days"): "new_record_days",
    ("map", "include_walks"): "include_walks", ("map", "include_rides"): "include_rides",
    ("map", "detail"): "max_detail", ("map", "stadia_api_key"): "stadia_api_key",
}  # fmt: skip


class SettingsError(Exception):
    """A problem to show to the user."""


def _call(method: str, path: str, body: dict | None = None, timeout: float = 20) -> dict:
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise SettingsError("Home Assistant can't be reached from here. Use the app's Configuration tab instead.")
    try:
        r = httpx.request(method, f"{URL}{path}", json=body, headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
        answer = r.json()
    except (httpx.HTTPError, ValueError) as err:
        log.warning("Settings: %s %s: %s", method, path, type(err).__name__)
        raise SettingsError("Home Assistant didn't answer. Try again, or use the app's Configuration tab.") from None
    if answer.get("result") != "ok":
        raise SettingsError(str(answer.get("message") or "Home Assistant refused the change."))
    return answer.get("data") or {}


def _raw() -> dict:
    return _call("GET", "/addons/self/info").get("options") or {}


def _from_groups(raw: dict) -> dict:
    """The values 2.20.0 stored in groups, under their own names."""
    return {
        name: raw[group][key]
        for (group, key), name in GROUPED.items()
        if isinstance(raw.get(group), dict) and raw[group].get(key) is not None
    }


def _stored() -> dict:
    raw = _raw()
    return {k: v for k, v in raw.items() if k in NAMES and v is not None} | _from_groups(raw)


def _store(options: dict) -> None:
    _call("POST", "/addons/self/options", {"options": options})


def _write_file(options: dict) -> None:
    """Home Assistant writes options.json only when the app starts."""
    tmp = ha_options.OPTIONS_PATH.with_name("options.json.tmp")
    tmp.write_text(json.dumps(options))
    tmp.replace(ha_options.OPTIONS_PATH)


def prepare() -> None:
    """Bring the settings in order when the app starts."""
    if os.environ.get("SUPERVISOR_TOKEN"):
        _ungroup()
        try:
            _date_new_key()
        except (SettingsError, OSError) as err:
            log.warning("Could not fill in the date of the Garmin key: %s", err)


def _ungroup() -> None:
    """Take the settings out of the groups 2.20.0 put them in.

    Home Assistant still has them after the update, but leaves them out of
    options.json, as the groups are no longer in config.yaml.
    """
    for attempt in range(1, 7):
        try:
            if not _from_groups(_raw()):
                return
            options = _stored()
            _store(options)
            break
        except SettingsError as err:
            log.warning("Could not restore the settings (try %d): %s", attempt, err)
            time.sleep(5)
    else:
        return  # the next start or update tries again
    _write_file(options)
    if any(str(value).startswith("!secret ") for value in options.values()):
        threading.Timer(15, restart).start()  # only Home Assistant can look those up


def _date_new_key() -> None:
    """Fill in today as the day a new Garmin key was created.

    The Settings page does this while you type; Home Assistant's own page
    can't, so it happens when the app starts with a key it hasn't seen.
    """
    path = DATA_ROOT / "garmin_key.json"
    options = ha_options.load_options()
    key = (options.get("garmin_api_key") or "").strip()
    now = {"key": sha256(key.encode()).hexdigest() if key else "", "created": options.get("garmin_key_created") or ""}
    try:
        before = json.loads(path.read_text())
    except (OSError, ValueError):
        # A key from before this version could be any age, unless the app is new.
        before = now if (DATA_ROOT / "outputs").exists() else {"key": "", "created": ""}
    is_new = key and now["key"] != before.get("key") and now["created"] == before.get("created")
    if is_new and options.get("garmin_key_valid") != ha_options.NO_REMINDER:
        now["created"] = datetime.now(LOCAL_ZONE).date().isoformat()
        _store(_stored() | {"garmin_key_created": now["created"]})
        _write_file(options | {"garmin_key_created": now["created"]})
    if now != before or not path.exists():
        path.write_text(json.dumps(now))


def read() -> dict:
    """Current settings. A key is only True (set) or False."""
    options = _stored()
    return {k: bool(v) if k in SECRET else v for k, v in options.items()}


def key(name: str) -> str:
    """One saved key, to show it."""
    if name not in SECRET:
        raise SettingsError("That isn't a key.")
    return str(_stored().get(name) or "")


def save(changes: dict) -> None:
    """Change some settings and keep the rest. Home Assistant checks the values."""
    if not changes or not set(changes) <= NAMES:
        raise SettingsError("Those settings can't be changed.")
    changes = {k: v.strip() if isinstance(v, str) else v for k, v in changes.items()}
    _store(_stored() | changes)


def restart() -> None:
    """Restart this app, which applies the settings. Normally never returns."""
    try:
        _call("POST", "/addons/self/restart", timeout=120)
    except SettingsError as err:
        log.warning("Could not restart: %s", err)
