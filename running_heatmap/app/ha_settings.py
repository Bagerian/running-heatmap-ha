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

import httpx

import ha_options

log = logging.getLogger(__name__)

URL = os.environ.get("HEATMAP_SUPERVISOR_URL") or "http://supervisor"
SECRET = {"garmin_api_key", "stadia_api_key"}
NAMES = set(ha_options.FIELDS)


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


def _stored() -> dict:
    return ha_options.flatten(_raw())


def _store(flat: dict) -> None:
    _call("POST", "/addons/self/options", {"options": ha_options.grouped(flat)})


def migrate() -> None:
    """Move settings saved before 2.20.0 into their groups.

    Home Assistant still has them after the update, but leaves them out of
    options.json, as they are no longer in config.yaml.
    """
    if not os.environ.get("SUPERVISOR_TOKEN"):
        return
    for attempt in range(1, 7):
        try:
            raw = _raw()
            if not NAMES & set(raw):
                return
            flat = ha_options.flatten(raw)
            _store(flat)
            break
        except SettingsError as err:
            log.warning("Could not move the settings to their groups (try %d): %s", attempt, err)
            time.sleep(5)
    else:
        return  # the next start or update tries again
    # Home Assistant writes this file only when the app starts.
    tmp = ha_options.OPTIONS_PATH.with_name("options.json.tmp")
    tmp.write_text(json.dumps(ha_options.grouped(flat)))
    tmp.replace(ha_options.OPTIONS_PATH)
    if any(str(value).startswith("!secret ") for value in flat.values()):
        threading.Timer(15, restart).start()  # only Home Assistant can look those up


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
