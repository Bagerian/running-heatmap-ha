"""Receives a Strava export ZIP from the browser, in pieces.

Home Assistant limits the size of one request, and an export can be hundreds
of megabytes. The browser sends small pieces in order; when all are in, the ZIP
is checked and put in the share folder, where the next update finds it.
"""

from __future__ import annotations

import re
import shutil
import threading
import zipfile
from pathlib import Path

import ha_options

MAX_PIECE = 8 * 2**20
MAX_TOTAL = 20 * 2**30
SPARE = 300 * 2**20  # disk space left free for the update itself
# Each upload replaces the last one, so old exports don't pile up.
NAME = "strava-upload.zip"

_lock = threading.Lock()


class UploadError(Exception):
    """A problem to show to the user."""


def clean_up() -> None:
    """Remove what unfinished uploads left behind."""
    for path in ha_options.SHARE_DIR.glob(".upload-*.part"):
        path.unlink(missing_ok=True)


def add_piece(upload_id: str, offset: int, total: int, piece: bytes) -> dict:
    """Store one piece. Returns how much has arrived, and whether that is all.

    A piece that doesn't follow on from the last one is not written; the
    browser carries on from the size it gets back.
    """
    if not re.fullmatch(r"[0-9a-f]{8,40}", upload_id) or not 0 < total <= MAX_TOTAL or offset < 0:
        raise UploadError("That file can't be uploaded.")
    part = ha_options.SHARE_DIR / f".upload-{upload_id}.part"
    with _lock:
        if offset == 0 and not part.exists():
            clean_up()
            part.parent.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(part.parent).free < total + SPARE:
                raise UploadError("There isn't enough free disk space on your Home Assistant device for this file.")
            part.touch()
        if not part.exists():
            raise UploadError("The upload was interrupted. Please start again.")
        size = part.stat().st_size
        if offset == size and size + len(piece) <= total:
            with part.open("ab") as f:
                f.write(piece)
            size += len(piece)
        if size < total:
            return {"ok": True, "received": size, "done": False}
        try:
            _check(part)
        except UploadError:
            part.unlink(missing_ok=True)
            raise
        part.replace(ha_options.SHARE_DIR / NAME)
    return {"ok": True, "received": size, "done": True}


def cancel(upload_id: str) -> None:
    if re.fullmatch(r"[0-9a-f]{8,40}", upload_id):
        with _lock:
            (ha_options.SHARE_DIR / f".upload-{upload_id}.part").unlink(missing_ok=True)


def _check(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
    except (zipfile.BadZipFile, OSError):
        raise UploadError("That isn't a complete ZIP file. Download it from Strava again and retry.") from None
    if not any(n.split("/")[-1] == "activities.csv" for n in names):
        raise UploadError("There is no activities.csv in that ZIP, so it isn't a full Strava export.")
