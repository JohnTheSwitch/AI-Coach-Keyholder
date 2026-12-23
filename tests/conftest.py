"""
`Database.migrate()` on a fresh, empty database copies the template from
`tests/migrated.py` instead of running every migration again (about
0.3 s each, most of the suite's run time). Anything else, such as a
partly migrated database or a test that points `MIGRATIONS_DIR`
somewhere else, runs the real `migrate()`. Production code is untouched.
"""

from __future__ import annotations

from database import database as _db
from tests import migrated

# D284 (live, 2026-12-23): sixteen test processes at normal priority starved the running bot for 48 seconds ("database is locked", Discord
# heartbeat blocked). The tests give way to everything else on the PC.
import os

if os.name == "nt":
    import ctypes

    ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), 0x00000040)      # IDLE_PRIORITY_CLASS, this process and what it starts


_REAL_MIGRATE = _db.Database.migrate


def _migrate(self, now):
    if _db.MIGRATIONS_DIR.resolve() != migrated.MIGRATIONS_DIR:
        return _REAL_MIGRATE(self, now)
    with self._core.raw_connection() as conn:
        versions = migrated.copy_into(conn)
    return _REAL_MIGRATE(self, now) if versions is None else versions


_db.Database.migrate = _migrate


# D189: the bot waits 5 s of quiet before answering, so that a wearer's
# messages are answered together. Real time passes in those waits, which
# made every test that sends a DM through the bot take 5 s per message.
# Tests use a 50 ms quiet; tests about the gathering itself set their own.
import sys

import pytest


@pytest.fixture(autouse=True)
def _short_gathering(monkeypatch):
    bot = sys.modules.get("bot.discord_bot")
    if bot is not None:
        monkeypatch.setattr(bot, "GATHER_STEP", 0.01)
        monkeypatch.setattr(bot, "GATHER_QUIET", 0.05)


# Test databases are thrown away, so they need not survive a power cut: the journal stays in memory and no commit waits for the disk, which
# is a few times faster than the write-ahead log the bot uses. Transactions and rollbacks are the same. Readers and writers at the same time
# are not, so the tests of the database layer itself and every test file that starts threads use the bot's real settings.
import sqlite3
from functools import lru_cache
from pathlib import Path

from infrastructure import database as _infra

_REAL_CONNECT = _infra.Database._connect
_REAL_DATABASE = {"infrastructure", "database", "tenancy"}


@lru_cache(maxsize=None)
def _needs_real_database(path: Path) -> bool:
    return path.parent.name in _REAL_DATABASE or "threading.Thread(" in path.read_text(encoding="utf-8")


def _fast_connect(self):
    conn = sqlite3.connect(self.db_path, timeout=self._busy_timeout_ms / 1000)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = MEMORY")
    conn.execute("PRAGMA synchronous = OFF")
    conn.execute(f"PRAGMA busy_timeout = {self._busy_timeout_ms}")
    return conn


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    _infra.Database._connect = _REAL_CONNECT if _needs_real_database(item.path) else _fast_connect
