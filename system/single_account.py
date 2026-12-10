"""
system/single_account.py

Single-account mode (owner, 2026-12-05: "make it available that other people installing this on their own pc can use their own chaster
account and don't have to have a second one"; he chose "Own account + permissions"). `CHASTER_SINGLE_ACCOUNT=true`.

How it differs from the usual two accounts (his own, wearing; the coach's, holding the keys):

- One Chaster account, his own, connected with `chaster connect`. The bot acts through it. CHASTER_EXECUTION_KEYHOLDER_USER_ID defaults to
  OWNER_USER_ID and OWNER_CHASTER_ACCOUNT_ID to the connected account.
- His lock is a SELF-lock whose permissions let the wearer freeze, unfreeze and edit extensions (chaster/self_lock.py). The bot freezes it, keeps it frozen
  and unfreezes it for a release, exactly as it does with a keyholder lock; the timer to 0 stays keyholder-only (he sets a short timer).
- He can unfreeze himself and edit the extensions in the Chaster app, so an unfreeze or an extension change the bot did not make is a
  detector finding (infractions/self_unfreeze.py, infractions/self_extension_edit.py); the extension guard puts its settings back.
- No Chaster chat, keyholder inbox, keyholder activity watch or other wearers: each needs the coach's own account. Discord only.
- Fail closed: lock actions (the barrier, the penalty barrier, the extension guard, exemption openings) stay OFF until
  `python -m cli single-account-check <test lock id>` has passed for the connected account (chaster_execution/single_account_check.py),
  and the runtime halt still applies on top.

`apply(config, core, connections)` runs once at startup, before anything is built; it adjusts the composition root's own config object and
returns the lines to log.
"""

from __future__ import annotations
import logging
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.system.single_account")

__all__ = ["apply", "bot_lock_actions", "bot_extension_writes", "CHECK_COMMAND"]

CHECK_COMMAND = "python -m cli single-account-check <test lock id> --owner-id <OWNER_USER_ID> --yes"


def _connected_account(connections, user_id: str | None) -> str | None:
    if connections is None or not user_id:
        return None
    try:
        conn = connections.get(user_id)
    except Exception:
        log_fallback(logger, "The connected Chaster account could not be read; it counts as not connected.")
        return None
    return getattr(conn, "chaster_account_id", None) if conn is not None else None


def apply(config, core, connections) -> list[str]:
    notes: list[str] = []
    if not getattr(config, "chaster_single_account", False):
        own = getattr(config, "owner_chaster_account_id", None)
        if own and _connected_account(connections, getattr(config, "chaster_execution_keyholder_user_id", None)) == own:
            notes.append("Setup problem: the connected Chaster account is your own (OWNER_CHASTER_ACCOUNT_ID), not a separate keyholder account. "
                         "With one account, set CHASTER_SINGLE_ACCOUNT=true (see SETUP.md).")
        return notes
    from chaster_execution.single_account_check import get_single_account_check

    config.chaster_execution_keyholder_user_id = config.chaster_execution_keyholder_user_id or config.owner_user_id
    account = _connected_account(connections, config.chaster_execution_keyholder_user_id)
    mismatch = bool(account and config.owner_chaster_account_id and config.owner_chaster_account_id != account)
    if account and not config.owner_chaster_account_id:
        config.owner_chaster_account_id = account
    if getattr(config, "enable_multi_wearer", False):
        config.enable_multi_wearer = False
        notes.append("Single-account mode: other wearers are NOT active (they need the coach's own keyholder account).")
    if getattr(config, "enable_chaster_messaging", False):
        config.enable_chaster_messaging = False
        notes.append("Single-account mode: Chaster chat is off (it needs a second account to write from); the coach talks on Discord.")
    passed = get_single_account_check(core, config.chaster_execution_keyholder_user_id, account) if account and not mismatch else None
    config.single_account_verified = passed is not None
    if passed is None:
        config.enable_chaster_execution = False
        config.enable_penalty_barrier = False
        config.enable_extension_guard = False
        why = ("OWNER_CHASTER_ACCOUNT_ID is not the connected account" if mismatch else
               "no Chaster account is connected (DM the bot `chaster connect` with your own account)" if not account else
               f"the test-lock check has not passed yet: run `{CHECK_COMMAND}`, then restart")
        notes.append(f"Single-account mode: lock actions are NOT active: {why}.")
    else:
        notes.append(f"Single-account mode: the coach acts on your self-lock through your own account (test-lock check passed "
                     f"{passed:%Y-%m-%d}; the runtime halt still applies).")
    return notes


def bot_lock_actions(core):
    """`since -> [(time, "freeze" | "unfreeze")]`: the bot's own lock actions, for the self-unfreeze watch (the execution plane's read API,
    reached through this wiring layer)."""
    from chaster_execution.single_account_check import get_bot_lock_actions
    return lambda since: get_bot_lock_actions(core, since)


def bot_extension_writes(core):
    """D123: `since -> [time]`: when the bot itself sent an extension edit (chaster_execution/extension_journal.py), for the self-edit watch."""
    from chaster_execution.extension_journal import get_bot_extension_writes
    return lambda since: get_bot_extension_writes(core, since)


def bot_keyholder_work(core):
    """D139: `since -> BotWork`: everything the bot itself sent as the keyholder that loosens or changes his lock (freezes and unfreezes, the
    timer to 0, exemption openings, extension edits), for the keyholder-action watch (infractions/keyholder_action.py)."""
    from chaster_execution.extension_journal import get_bot_extension_writes
    from chaster_execution.single_account_check import get_bot_lock_actions, get_bot_time_removals
    from exemptions.service import get_exemption_openings
    from infrastructure.time_format import iso, parse_iso
    from infractions.keyholder_action import BotWork

    def work(since):
        return BotWork(freezes=[t for t, _ in get_bot_lock_actions(core, since)], time_removals=get_bot_time_removals(core, since),
                       openings=[parse_iso(t) for t in get_exemption_openings(core, iso(since))],
                       extension_edits=list(get_bot_extension_writes(core, since)))
    return work
