"""
system/graphics_load.py

D280 (live, 2026-12-23): a 3D editor held 6 GB of the graphics card, so the main model no longer fitted, a reply timed out after a minute and came
three minutes late. Another program holding HEAVY_MB or more is now seen beforehand, and the smaller model answers while it runs
(conversation_engine.ollama_adapter). Read from Windows' own counters. Unknown = nothing changes.
D284 (live, 2026-12-23): the first message after a quiet hour got the hour-old reading and then waited two minutes for the main model, so an old
reading is renewed first (about 2 seconds, WAIT_SECONDS at most). And the main model needs 12.7 of the card's 16 GB while the desktop holds about
2, so a program with 2.5 GB is already too much.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time

logger = logging.getLogger("ai_coach_keyholder.graphics_load")

__all__ = ["GraphicsLoad", "HEAVY_MB", "read_heaviest"]

HEAVY_MB = 2560
WAIT_SECONDS = 6.0
FRESH_SECONDS = 120.0
_NOT_COUNTED = {"", "dwm", "llama-server", "ollama", "ollama_llama_server"}        # the desktop itself, and the model
_COMMAND = (r"(Get-Counter '\GPU Process Memory(*)\Dedicated Usage' -ErrorAction SilentlyContinue).CounterSamples | Where-Object CookedValue -gt 1GB | "
            r"ForEach-Object { $i=[int]($_.InstanceName -replace 'pid_(\d+)_.*','$1'); "
            r"'{0}|{1}' -f [int64]($_.CookedValue/1MB),(Get-Process -Id $i -ErrorAction SilentlyContinue).ProcessName }")


def heaviest_of(output: str) -> tuple[str, int] | None:
    found = []
    for line in output.splitlines():
        size, _, name = line.strip().partition("|")
        if size.isdigit() and name.lower() not in _NOT_COUNTED:
            found.append((name, int(size)))
    return max(found, key=lambda f: f[1], default=None)


def read_heaviest() -> tuple[str, int] | None:
    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _COMMAND], capture_output=True, text=True, timeout=30,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return heaviest_of(done.stdout or "")


class GraphicsLoad:
    def __init__(self, read=read_heaviest, *, clock=time.monotonic, background: bool = True) -> None:
        self._read, self._clock, self._background = read, clock, background
        self._lock = threading.Lock()
        self._read_at: float | None = None
        self._heavy: str | None = None

    def busy(self) -> bool:
        """True while another program is known to hold much of the card. An old reading is renewed first, for WAIT_SECONDS at most."""
        with self._lock:
            due = self._read_at is None or self._clock() - self._read_at >= FRESH_SECONDS
            if due:
                self._read_at = self._clock()
        if due:
            if self._background:
                reading = threading.Thread(target=self._refresh, name="graphics-load", daemon=True)
                reading.start()
                reading.join(WAIT_SECONDS)
            else:
                self._refresh()
        return self._heavy is not None

    def _refresh(self) -> None:
        try:
            found = self._read()
        except Exception as exc:
            logger.info("The graphics memory could not be read (%s); the main model is used as usual.", type(exc).__name__)
            found = None
        heavy = found[0] if found is not None and found[1] >= HEAVY_MB else None
        if heavy != self._heavy:
            if heavy is not None:
                logger.info("%s holds %d MB of the graphics card; the smaller model answers while it does.", heavy, found[1])
            else:
                logger.info("The graphics card is free again; the main model answers.")
        self._heavy = heavy
