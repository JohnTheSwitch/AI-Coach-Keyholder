"""
system/wearer_settings.py

D157 (2026-12-10): saves the settings a wearer wrote in plain words (system/wearer_settings_text.py finds them) through the modules that own
them, and recovers the ones an older version dropped.

`recover_dropped` runs when a wearer's runtime is built, and only while nothing of theirs is set yet (no time zone, no holidays, no kinks, no
hard limits): what they wrote themselves in their stored messages is then saved, once, and they are told exactly what was saved. The first
wearer's time zone, holidays, kinks and limits were taken for an onboarding answer; a limit someone believes is known must be known.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from infrastructure.database import Database as CoreDatabase
from infrastructure.decision_log import decision
from system.wearer_locale import WearerLocale, WearerLocaleStore
from system.wearer_settings_text import Setting, split_settings

logger = logging.getLogger("ai_coach_keyholder.system.wearer_settings")

__all__ = ["apply_settings", "recover_dropped"]

LOOK_BACK = timedelta(days=7)


def apply_settings(core: CoreDatabase, user_id: str, found: list[Setting], now: datetime, *, custom, kinks) -> tuple[list[str], list[str]]:
    """(what was saved, in words; the commands nobody took). Writes only through WearerLocaleStore, CustomTasks and KinkProfile."""
    from system.tenant_gateway import TEXTS              # lazy: the gateway imports this module
    replies, left = [], []
    locale = {s.kind: s.value for s in found if s.kind in ("timezone", "holidays")}
    store = WearerLocaleStore(core)
    if "timezone" in locale:
        store.set_timezone(locale["timezone"], now=now)
        replies.append(TEXTS["timezone_set"].format(locale["timezone"]))
    if "holidays" in locale:
        store.set_holiday_country(locale["holidays"], now=now)
        replies.append(TEXTS["holidays_set"].format(locale["holidays"] or "none"))
    rated = "\n".join(s.value for s in found if s.kind == "kinks")
    for owner, commands in ((custom, [s.value for s in found if s.kind == "limits"]), (kinks, [rated] if rated else [])):
        for command in commands:
            said = owner.command(user_id, command, now) if owner is not None else None
            (replies if said else left).append(said or command)
    if replies:
        decision("settings", "The wearer's own settings were saved.", timezone=locale.get("timezone"), holidays=locale.get("holidays"),
                 kinks=bool(rated), limits=any(s.kind == "limits" for s in found))
    return replies, left


def recover_dropped(core: CoreDatabase, user_id: str, now: datetime) -> str | None:
    """Saves what they wrote before and nobody took; the text that tells them, or None when there was nothing. Never raises."""
    try:
        from custom_tasks.service import CustomTasks
        from database.database import Database
        from kinks.service import KinkProfile
        custom, kinks = CustomTasks(core, user_id=user_id), KinkProfile(core, user_id=user_id)
        kinks.keep_limit = custom.add_hard_limit
        locale = WearerLocaleStore(core).get()
        if locale != WearerLocale() or kinks.levels() or any(custom.limits().values()):
            said = [t for t in (_recover_hard_limits(core, user_id, custom, now), _recover_bare_timezone(core, user_id, locale, now)) if t]
            return "\n\n".join(said) or None
        found = [s for _at, text in Database(core.db_path, core=core).get_user_messages_between(now - LOOK_BACK, now) for s in split_settings(text)[0]]
        if not found:
            return None
        replies, _left = apply_settings(core, user_id, found, now, custom=custom, kinks=kinks)
        if not replies:
            return None
        decision("settings", "Settings the wearer had sent before were recovered from their own messages.", settings=len(found))
        return "Your settings are saved, you don't have to send them again:\n\n" + "\n\n".join(replies)
    except Exception:
        logger.exception("The wearer's earlier settings could not be recovered; they can send them again.")
        return None


def _recover_hard_limits(core: CoreDatabase, user_id: str, custom, now: datetime) -> str | None:
    """Live, 2026-12-20: a new wearer's hard limits (a typo'd `limits hard` line, then a numbered "1. Limits hard ...") were dropped, and their kinks were
    saved, so the recovery above didn't run. With no hard limit saved yet, every hard limit they wrote in LOOK_BACK is added, none replacing
    another. A limit someone believes is known must be known."""
    if custom.limits().get("hard"):
        return None
    from database.database import Database
    found = [s.value.split(" ", 2)[2] for _at, text in Database(core.db_path, core=core).get_user_messages_between(now - LOOK_BACK, now)
             for s in split_settings(text)[0] if s.kind == "limits" and s.value.lower().startswith("limits hard ") and len(s.value.split(" ", 2)) == 3]
    saved = [words for words in found if custom.add_hard_limit(words, now)]
    if not saved:
        return None
    decision("settings", "Hard limits the wearer had sent before were recovered from their own messages.", limits=len(saved))
    return "Your hard limits are saved now, you don't have to send them again: " + "; ".join(" ".join(w.split()) for w in saved) + ". `limits` shows them."


def _recover_bare_timezone(core: CoreDatabase, user_id: str, locale: WearerLocale, now: datetime) -> str | None:
    """Live, 2026-12-20: asked for their time zone, a new wearer answered only "europe" (other settings were saved, so the recovery above
    didn't run). With no time zone yet, the newest short message of theirs from LOOK_BACK that is nothing but a place sets it."""
    if locale.timezone is not None:
        return None
    from database.database import Database
    from system.tenant_gateway import TEXTS
    from system.wearer_settings_text import bare_timezone
    messages = Database(core.db_path, core=core).get_user_messages_between(now - LOOK_BACK, now)
    for _at, text in reversed(list(messages)):
        zone = bare_timezone(text, locale.holiday_country)
        if zone is not None:
            WearerLocaleStore(core).set_timezone(zone, now=now)
            decision("settings", "A time zone the wearer had answered in a word was recovered.", timezone=zone)
            return TEXTS["timezone_set"].format(zone) + " " + TEXTS["timezone_guessed"]
    return None
