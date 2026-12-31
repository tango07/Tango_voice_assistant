"""Tiny status file the listener writes and the Tango window reads (mic level, what it last heard).

Lives in logs/listener_status.json. Writes are throttled and atomic; reads never raise.
"""
from __future__ import annotations

import json
import os
import time

from .runner import LOG_DIR

PATH = os.environ.get("TANGO_LIVE_STATUS", os.path.join(LOG_DIR, "listener_status.json"))
SILENT = 1e-5  # below this the mic is delivering digital silence (typical when macOS blocks it)


class LiveStatus:
    def __init__(self, path: str = PATH, min_interval: float = 0.25, clock=time.time):
        self.path, self.min_interval, self.clock = path, min_interval, clock
        self.data: dict = {"heard": "", "heard_at": 0.0, "level": 0.0, "silent_for": 0.0, "device": "", "state": "loading"}
        self._last_write = float("-inf")
        self._last_sound = clock()

    def level(self, value: float) -> None:
        now = self.clock()
        if value > SILENT:
            self._last_sound = now
        self.data.update(level=round(float(value), 5), silent_for=round(now - self._last_sound, 1))
        self._flush(now)

    def set(self, **fields) -> None:
        self.data.update(fields)
        self._flush(self.clock(), force=True)

    def heard(self, text: str) -> None:
        self.data.update(heard=text, heard_at=self.clock())
        self._flush(self.clock(), force=True)

    def _flush(self, now: float, force: bool = False) -> None:
        if not force and now - self._last_write < self.min_interval:
            return
        self._last_write = now
        self.data["updated"] = now
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f)
            os.replace(tmp, self.path)
        except OSError:
            pass


def read(path: str = PATH, max_age: float = 5.0, clock=time.time) -> dict:
    """The listener's latest status, or {} if there is none or it is stale (listener not running)."""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    return d if clock() - float(d.get("updated", 0)) <= max_age else {}


def loading_text(status: dict) -> tuple[str, str]:
    """(headline, detail) for the window while the speech model starts."""
    if status.get("model_cached") is False:
        return "Downloading the speech model…", "First time only (about 150 MB). It is saved on this Mac, so later starts skip it."
    if status.get("model_cached") is True:
        return "Loading the speech model…", "It is already on this Mac; this takes a few seconds."
    return "Starting up…", "One moment."
