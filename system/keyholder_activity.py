"""
system/keyholder_activity.py

D120 (owner, 2026-12-05): Chaster showed him "Your keyholder is inactive" with "Convert to self-lock" and "Unlock now". Chaster offers that to
every wearer once the keyholder account "has been inactive for more than 7 days"; the bot's API calls don't count as activity there, only the
account being online (signed in to chaster.app or the app). This watch reads the keyholder account's own presence through the documented
public profile (chaster/profile_client.py) every few hours and tells the owner, once a day from WARN_DAYS on, to sign in as that account. It
never tries to look online by itself (an undocumented route was considered and not used). Nothing is written but the owner's notice.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from infrastructure.decision_log import decision
from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.system.keyholder_activity")

__all__ = ["KeyholderActivityWatch", "WARN_DAYS", "INACTIVE_DAYS", "CHECK_EVERY"]

# BOOTSTRAP_DEFAULT(owner=undecided, mechanism=code): two days' notice before Chaster's 7.
WARN_DAYS = 5
INACTIVE_DAYS = 7
CHECK_EVERY = timedelta(hours=3)

WARNING = ("The keyholder account{name} was last online in Chaster {days} days ago. At 7 days Chaster tells every wearer \"Your keyholder "
           "is inactive\" and offers Unlock now. Sign in to chaster.app as that account once (a minute is enough) to reset it.")
INACTIVE = ("Chaster now shows every wearer \"Your keyholder is inactive\" with Unlock now: the keyholder account{name} was last online "
            "{days} days ago. Sign in to chaster.app as that account (a minute is enough) and the warning goes away.")


class KeyholderActivityWatch:
    def __init__(self, *, owner_user_id: str, keyholder_user_id: str, connections, tokens, client, queue) -> None:
        self._owner, self._kh = owner_user_id, keyholder_user_id
        self._connections, self._tokens, self._client, self._queue = connections, tokens, client, queue
        self._unknown_logged = False
        self.last_days: float | None = None

    def tick(self, now: datetime) -> float | None:
        """Days since the keyholder account was online (None when unknown); queues the owner's notice when due."""
        from chaster.profile_client import days_since_seen
        connection = self._connections.get(self._kh)
        account = getattr(connection, "chaster_account_id", None)
        if not account:
            return None
        online, seen = self._tokens.call_with_token(self._kh, now=now, operation=lambda token: self._client.get_presence(
            access_token=token, user_id=account))
        days = days_since_seen(online, seen, now)
        self.last_days = days
        if days is None:
            if not self._unknown_logged:
                logger.info("The keyholder account's last online time can't be read (hidden online status?); no inactivity warning.")
                self._unknown_logged = True
            return None
        self._unknown_logged = False
        if days < WARN_DAYS:
            return days
        username = getattr(connection, "chaster_username", None)
        name = f" ({username})" if username else ""
        text = (INACTIVE if days >= INACTIVE_DAYS else WARNING).format(name=name, days=int(days))
        if self._queue.enqueue(user_id=self._owner, kind="keyholder_activity", dedupe_key=f"keyholder_activity:{now.date().isoformat()}",
                               text=text, now=now, immediate=days >= INACTIVE_DAYS):
            decision("keyholder_activity", "Told the owner the keyholder account needs a sign-in.", days=round(days, 1))
        return days

    async def loop(self, clock, *, interval_seconds: float = CHECK_EVERY.total_seconds()) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The keyholder activity check failed; it continues.")
            await asyncio.sleep(interval_seconds)
