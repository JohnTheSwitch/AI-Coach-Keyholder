"""
chaster_execution/single_account_check.py

Single-account mode (owner, 2026-12-05, "Own account + permissions"). Whether Chaster lets a WEARER's own token freeze, unfreeze and edit the extensions of his
self-lock when the lock's permission contract allows it has not been tried on the real API (only keyholder freezes were, 2026-11-04). So
before the bot acts on a lock through the wearer's own account, this check must pass once on a TEST lock (operator-only:
`python -m cli single-account-check <test lock id> --owner-id <id> --yes`). Until a check has passed for the connected Chaster account, the
bot's lock actions stay off in single-account mode (system/single_account.py): the gate fails closed.

The check, in order (the first failure ends it; every run writes one `single_account_checks` row, migration 113, and one event):
  1. owner and --yes, like `freeze-lock`; 2. the runtime halt is clear (an unreadable control counts as halted);
  3. the connected account is known (its Chaster account id);
  4. a fresh read shows a TEST lock (`isTestLock` true), worn by this account with no keyholder, whose contract lets the wearer freeze,
     unfreeze AND edit extensions (D123), locked, with a known frozen state and the hygiene opening extension;
  5. it flips the frozen state and reads it back, then flips it back and reads it back. Each call must answer OK and each read must show
     the new state. The lock ends as it started; an ambiguous answer stops the check and says to look at the test lock in Chaster.
  6. D123 (owner, 2026-12-05: "When it is a self lock, the system has to be able to change the extensions how it needs"): the same for the
     extensions: the hygiene opening's length one minute longer, read back, then back to what it was, read back (the late-relock penalty
     becomes 0, as the coach always keeps it).
It only ever freezes, unfreezes or edits the hygiene opening's length, and only on that one test lock. Real locks are never touched here.

Read APIs (other modules use these only through the composition layer):
  `get_single_account_check(core, account_user_id, chaster_account_id)`: the newest passed check for that pair, or None.
  `get_bot_lock_actions(core, since)`: when the bot itself froze or unfroze a lock (executor, penalty barrier, manual freeze), for the
  self-unfreeze watch (infractions/self_unfreeze.py).
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from chaster_execution.models import LockActionTransport, TransportOutcome
from infrastructure.clock import Clock
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.chaster_execution.single_account_check")

__all__ = ["SingleAccountCheck", "CheckResult", "get_single_account_check", "get_bot_lock_actions", "get_bot_time_removals"]

_LOCK_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class CheckResult:
    outcome: str                       # passed | failed | refused
    detail: str
    steps: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.outcome == "passed"


class SingleAccountCheck:
    def __init__(self, core: CoreDatabase, *, control, transport: LockActionTransport, read_lock: Callable[[str], dict], account_of: Callable[[], str | None],
                 owner_user_id: str | None, account_user_id: str, clock: Clock) -> None:
        """`read_lock(lock_id)`: GET /locks/{id} through the connected account. `account_of()`: that account's Chaster id (None: not connected)."""
        self._core, self._control, self._transport, self._read = core, control, transport, read_lock
        self._account_of, self._clock = account_of, clock
        self._owner = owner_user_id.strip() if owner_user_id and owner_user_id.strip() else None
        self._account = account_user_id

    def run(self, *, actor: str, lock_id: str, confirmed: bool) -> CheckResult:
        steps: list[str] = []
        chaster_account = None

        def end(outcome: str, detail: str) -> CheckResult:
            result = CheckResult(outcome=outcome, detail=detail, steps=tuple(steps))
            self._record(result, lock_id if isinstance(lock_id, str) else "", chaster_account)
            return result

        if self._owner is None or not isinstance(actor, str) or not hmac.compare_digest(actor.encode("utf-8"), self._owner.encode("utf-8")):
            return end("refused", "only OWNER_USER_ID may run this check")
        if confirmed is not True:
            return end("refused", "this freezes and unfreezes a real (test) lock: add --yes")
        if not isinstance(lock_id, str) or not _LOCK_ID.match(lock_id):
            return end("refused", "not a Chaster lock id")
        if self._halted():
            return end("refused", "the runtime halt is on: clear it first (`python -m scripts.execution_control clear \"why\"`)")
        chaster_account = self._account_of()
        if not chaster_account:
            return end("refused", "no connected Chaster account: DM the bot `chaster connect` and log in with your own account")
        raw, why = self._lock(lock_id)
        if raw is None:
            return end("refused", why)
        from chaster.self_lock import SelfLockCheck, check_self_lock
        if raw.get("isTestLock") is not True:
            return end("refused", "this is not a test lock: create one in Chaster (a test lock) for the check")
        shape = check_self_lock(raw, lock_id=lock_id)
        if shape == SelfLockCheck.NOT_SELF_LOCK:
            return end("refused", "this lock is not your own self-lock (it must be worn by the connected account, with no keyholder)")
        if shape == SelfLockCheck.NO_PERMISSION:
            return end("refused", "the lock's permissions do not let the wearer freeze, unfreeze AND edit extensions: set them in the lock's "
                                  "permissions")
        if shape == SelfLockCheck.NOT_LOCKED:
            return end("refused", "the lock is not locked")
        start = raw.get("isFrozen")
        if not isinstance(start, bool):
            return end("refused", "the lock's frozen state is unknown")
        opening, why = _opening_time(raw)
        if opening is None:
            return end("refused", why)
        steps.append(f"read: test self-lock, permissions ok, {'frozen' if start else 'not frozen'}, hygiene opening {opening} s")
        for target in (not start, start):
            word = "freeze" if target else "unfreeze"
            if self._halted():
                return end("failed", f"the runtime halt came on before the {word}; check the test lock in Chaster")
            try:
                sent = self._transport.set_frozen(lock_id=lock_id, frozen=target)
                outcome = sent.outcome
            except Exception:
                logger.exception("The single-account check's %s raised.", word)
                outcome = TransportOutcome.UNKNOWN
            steps.append(f"{word}: {outcome.value}")
            if outcome is not TransportOutcome.OK:
                hint = (" Chaster did not allow it for the wearer's own account: single-account mode cannot work with this lock." if outcome in
                        (TransportOutcome.FORBIDDEN, TransportOutcome.NOT_ELIGIBLE) else " Check the test lock in Chaster.")
                return end("failed", f"the {word} answered {outcome.value}.{hint}")
            after, why = self._lock(lock_id)
            seen = after.get("isFrozen") if after is not None else None
            steps.append(f"read: {'frozen' if seen is True else 'not frozen' if seen is False else 'unknown'}")
            if seen is not target:
                return end("failed", f"after the {word} the lock did not read as {'frozen' if target else 'not frozen'}; check the test lock in Chaster")
        for target in (opening + 60, opening):
            if self._halted():
                return end("failed", "the runtime halt came on before the extension edit; check the test lock in Chaster")
            current, why = self._lock(lock_id)
            plan = _opening_plan(current, target)
            if isinstance(plan, str):
                return end("failed", f"the extension edit could not be prepared ({plan}); check the test lock in Chaster")
            try:
                outcome = self._transport.set_extensions(lock_id=lock_id, body=plan.body).outcome
            except Exception:
                logger.exception("The single-account check's extension edit raised.")
                outcome = TransportOutcome.UNKNOWN
            steps.append(f"extensions (opening {target} s): {outcome.value}")
            if outcome is not TransportOutcome.OK:
                hint = (" Chaster did not allow it for the wearer's own account: single-account mode cannot work with this lock." if outcome in
                        (TransportOutcome.FORBIDDEN, TransportOutcome.NOT_ELIGIBLE) else " Check the test lock in Chaster.")
                return end("failed", f"the extension edit answered {outcome.value}.{hint}")
            after, _why = self._lock(lock_id)
            seen = _opening_time(after)[0] if after is not None else None
            steps.append(f"read: opening {seen if seen is not None else 'unknown'} s")
            if seen != target:
                return end("failed", "after the extension edit the hygiene opening did not read as changed; check the test lock in Chaster")
        return end("passed", "Chaster lets your own account freeze, unfreeze and edit the extensions of your self-lock. Restart the bot: lock "
                             "actions are now on in single-account mode (still under the runtime halt).")

    def _halted(self) -> bool:
        try:
            return bool(self._control.is_halted())
        except Exception:
            log_fallback(logger, "The runtime halt could not be read; it counts as halted.")
            return True

    def _lock(self, lock_id: str) -> tuple[dict | None, str]:
        try:
            raw = self._read(lock_id)
        except Exception as exc:
            logger.warning("The single-account check could not read the lock (%s).", type(exc).__name__)
            return None, "the lock could not be read through your connected account"
        return (raw, "") if isinstance(raw, dict) else (None, "the lock could not be read through your connected account")

    def _record(self, result: CheckResult, lock_id: str, chaster_account: str | None) -> None:
        now = self._clock.now()
        row_id = str(uuid.uuid4())

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT INTO single_account_checks (id, account_user_id, chaster_account_id, lock_id, outcome, detail, steps_json, created_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (row_id, self._account, chaster_account, lock_id[:64], result.outcome, result.detail[:500], json.dumps(list(result.steps)), _iso(now)))

        def events(tx: Transaction, _s: object, _r: object) -> None:
            write_event(tx, DomainEvent(event_type="chaster_execution.single_account_checked", source_module="chaster_execution",
                                        payload={"check_id": row_id, "outcome": result.outcome, "lock_id": lock_id[:64]}, occurred_at=now))

        apply_transition(self._core, write=write, events=events)


def _opening_time(raw) -> tuple[int | None, str]:
    """The hygiene opening's `openingTime` (seconds) on a lock body, or None and why."""
    from chaster.extension_config import parse_lock_configuration
    config = parse_lock_configuration(raw)
    extension = config.extension("temporary-opening") if config is not None else None
    if extension is None:
        return None, "the test lock needs the hygiene opening extension (the check edits its length): add it in Chaster"
    value = extension.config.get("openingTime")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None, "the hygiene opening's length could not be read"
    return value, ""


def _opening_plan(raw, seconds: int):
    """The complete extension list with only the hygiene opening's length changed (chaster/extension_plan.py), or why not."""
    from chaster.extension_config import parse_lock_configuration
    from chaster.extension_plan import plan_opening_settings
    config = parse_lock_configuration(raw)
    extension = config.extension("temporary-opening") if config is not None else None
    if extension is None:
        return "no hygiene opening"
    plan = plan_opening_settings(config, opening_seconds=seconds, regularity=extension.regularity)
    return plan.refusal or plan


def get_single_account_check(core: CoreDatabase, account_user_id: str | None, chaster_account_id: str | None) -> datetime | None:
    """When a check last passed for this internal user AND this Chaster account (another account connected later needs its own); None if never."""
    if not account_user_id or not chaster_account_id:
        return None
    with core.transaction() as tx:
        if tx.fetch_one("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'single_account_checks'") is None:
            return None
        row = tx.fetch_one("SELECT created_at FROM single_account_checks WHERE account_user_id = ? AND chaster_account_id = ? AND outcome = 'passed' "
                           "ORDER BY created_at DESC LIMIT 1", (account_user_id, chaster_account_id))
    return _parse_iso(row["created_at"]) if row is not None else None


def get_bot_lock_actions(core: CoreDatabase, since: datetime) -> list[tuple[datetime, str]]:
    """(time, "freeze" | "unfreeze") of every freeze or unfreeze the bot sent (or may have sent) since `since`, oldest first: the executor's
    calls (the moment it claimed the call), the penalty barrier's and the operator's manual ones. Refusals that sent nothing are left out."""
    out: list[tuple[datetime, str]] = []
    with core.transaction() as tx:
        for r in tx.fetch_all("SELECT d.action_type AS action, e.created_at AS at FROM lock_decisions d JOIN lock_decision_executions e "
                              "ON e.decision_id = d.id AND e.to_status = 'executing' WHERE d.action_type IN ('freeze', 'unfreeze') AND e.created_at >= ?",
                              (_iso(since),)):
            out.append((_parse_iso(r["at"]), r["action"]))
        for r in tx.fetch_all("SELECT action, updated_at AS at FROM penalty_barrier_intents WHERE status IN ('executing', 'executed', 'needs_review') "
                              "AND updated_at >= ?", (_iso(since),)):
            out.append((_parse_iso(r["at"]), r["action"]))
        for r in tx.fetch_all("SELECT requested_frozen, created_at AS at FROM manual_lock_actions WHERE outcome IN ('attempting', 'applied', 'unknown') "
                              "AND created_at >= ?", (_iso(since),)):
            out.append((_parse_iso(r["at"]), "freeze" if r["requested_frozen"] else "unfreeze"))
    return sorted(out)


def get_bot_time_removals(core: CoreDatabase, since: datetime) -> list[datetime]:
    """D139: when the bot sent (or may have sent) its one timer-to-0 call since `since`, oldest first: the moment the executor claimed it.
    For the keyholder-action watch (infractions/keyholder_action.py); the bot never changes a lock's time any other way."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT e.created_at AS at FROM lock_decisions d JOIN lock_decision_executions e ON e.decision_id = d.id "
                            "AND e.to_status = 'executing' WHERE d.action_type = 'zero_time' AND e.created_at >= ?", (_iso(since),))
    return sorted(_parse_iso(r["at"]) for r in rows)
