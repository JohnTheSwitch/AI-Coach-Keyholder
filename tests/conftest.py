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
