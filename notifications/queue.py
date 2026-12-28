"""
notifications/queue.py

The durable outbound queue. Every proactive message (incident cards, alerts, consequences, exemption decisions) is a row first and a DM second, so a closed
DM, an offline bot or a crash delays a notice and never loses it. `enqueue_in_transaction` writes the row in the caller's own transaction, the same outbox
discipline `infrastructure/outbox.py` applies to events: the fact and the notice about it commit together or not at all.

`dedupe_key` makes every enqueue idempotent. Delivery is at least once: a crash between the send and the mark can repeat one message, which is harmless, and a
lost notice about a penalty is not. No channel type lives here (notifications/dispatcher.py delivers through an injected port).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from uuid import uuid4

from application.models import ActionSpec, EmbedField, EmbedSpec
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.time_format import iso as _iso

__all__ = ["LEFT_OUT_WHILE_UNLOCKED", "drop_lead_while_waiting", "Notification", "NotificationQueue", "DeliveryResult", "enqueue_in_transaction", "get_waiting_keys", "get_held_keys", "set_deferral", "take_folded_in_transaction", "RETRY_DELAYS", "MAX_ATTEMPTS", "STALE_CLAIM"]

# Rising delays, then once an hour: a long outage is ridden out, and a dead channel stops after about a day.
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=2), timedelta(minutes=5), timedelta(minutes=15), timedelta(minutes=30))
LATER_DELAY = timedelta(hours=1)
MAX_ATTEMPTS = 30
STALE_CLAIM = timedelta(minutes=5)              # a row left `sending` by a crash goes back in the queue
MAX_TEXT = 3900
# D310 (owner, 2026-12-27: "Let me be when I'm unlocked"): what the bot starts by itself. While a training-only period runs (no lock for 30
# minutes) none of it is queued, and it doesn't come later either. Answers to him, open questions with a deadline, the bot's own health and
# anything about another wearer still come.
LEFT_OUT_WHILE_UNLOCKED = frozenset({
    "claude_coach", "conversation", "daily_evaluation", "duolingo", "effects", "effects_small", "evening_summary", "health_pattern", "milestone",
    "obedience_task", "sleep_photo", "task_board", "temptation", "training", "weekly_review"})


class DeliveryResult(StrEnum):
    DELIVERED = "delivered"
    UNDELIVERABLE = "undeliverable"             # provably not sent: DMs closed, unknown user, no identity
    UNKNOWN = "unknown"                         # timeout or a server error: it may or may not have arrived


@dataclass(frozen=True, kw_only=True)
class Notification:
    id: str
    user_id: str
    kind: str
    text: str
    embed: EmbedSpec | None
    actions: tuple[ActionSpec, ...]
    immediate: bool
    attempts: int


def _encode_embed(embed: EmbedSpec | None) -> str | None:
    return None if embed is None else json.dumps(asdict(embed))


def _decode_embed(raw: str | None) -> EmbedSpec | None:
    if not raw:
        return None
    data = json.loads(raw)
    return EmbedSpec(title=data["title"], description=data.get("description"), color=data.get("color", "blue"),
                     fields=tuple(EmbedField(**f) for f in data.get("fields") or ()), card=data.get("card"))


def _decode_actions(raw: str | None) -> tuple[ActionSpec, ...]:
    return tuple(ActionSpec(**a) for a in json.loads(raw)) if raw else ()


def get_waiting_keys(tx: Transaction, keys) -> set[str]:
    """The given dedupe keys whose notice is queued but not delivered yet (owner-facing reads: "has he been told?")."""
    keys = [k for k in keys if k]
    if not keys:
        return set()
    marks = ",".join("?" * len(keys))
    return {r["dedupe_key"] for r in tx.fetch_all(
        f"SELECT dedupe_key FROM notifications WHERE status != 'delivered' AND dedupe_key IN ({marks})", tuple(keys))}


def get_held_keys(tx: Transaction, prefix: str) -> set[str]:
    """The dedupe keys starting with `prefix` whose notice was held for quiet hours and has not been delivered yet."""
    return {r["dedupe_key"] for r in tx.fetch_all("SELECT dedupe_key FROM notifications WHERE status IN ('pending', 'sending') "
                                                  "AND held_since IS NOT NULL AND dedupe_key LIKE ?", (prefix.replace("%", "") + "%",))}


# D250 (owner, 2026-12-20, idea 15: one evening summary instead of many DMs): `(user_id, kind, now) -> datetime | None`, when a routine notice
# (no buttons, not immediate) of a kind the evening summary gathers may go out; set once by the wiring. The summary takes it in first
# (`take_folded_in_transaction`); if the summary did not run, it simply goes out then.
_DEFERRAL: list = []


def set_deferral(defer) -> None:
    _DEFERRAL[:] = [defer] if defer is not None else []


def _deferred(user_id: str, kind: str, now: datetime) -> datetime | None:
    try:
        return _DEFERRAL[0](user_id, kind, now) if _DEFERRAL else None
    except Exception:
        return None                                   # a failing rule never holds a notice back


def take_folded_in_transaction(tx: Transaction, *, user_id: str, kinds: frozenset[str], now: datetime) -> list[str]:
    """D250: the texts of this user's routine notices of `kinds` still waiting (never tried), oldest first; they are taken off the queue
    because the evening summary carries them."""
    marks = ",".join("?" * len(kinds))
    rows = tx.fetch_all(f"SELECT id, text FROM notifications WHERE user_id = ? AND status = 'pending' AND attempts = 0 AND immediate = 0 "
                        f"AND actions_json IS NULL AND kind IN ({marks}) ORDER BY created_at, rowid", (user_id, *sorted(kinds)))
    for r in rows:
        tx.execute("DELETE FROM notifications WHERE id = ?", (r["id"],))
    return [r["text"] for r in rows]


def _left_alone(tx: Transaction, user_id: str, kind: str) -> bool:
    """D310: he is unlocked, or (D312) a wearer has gone silent, and this is something the bot would only say by itself. A failed read never
    holds a notice back."""
    if kind not in LEFT_OUT_WHILE_UNLOCKED:
        return False
    try:
        return (tx.fetch_one("SELECT 1 FROM training_only_periods WHERE user_id = ? AND ended_at IS NULL", (user_id,)) is not None
                or tx.fetch_one("SELECT 1 FROM silence_breaks WHERE user_id = ? AND ended_at IS NULL", (user_id,)) is not None)
    except Exception:
        return False


def enqueue_in_transaction(tx: Transaction, *, user_id: str, kind: str, dedupe_key: str, text: str, now: datetime, embed: EmbedSpec | None = None,
                           actions: tuple[ActionSpec, ...] = (), immediate: bool = False) -> bool:
    """True when a new row was written, False when `dedupe_key` was already queued or he is left alone while unlocked (D310). `immediate` skips
    quiet hours: only for what the user is waiting for."""
    if _left_alone(tx, user_id, kind):
        return False
    due = (_deferred(user_id, kind, now) if not immediate and not actions and embed is None else None) or now
    cursor = tx.execute(
        "INSERT OR IGNORE INTO notifications (id, user_id, kind, dedupe_key, text, embed_json, actions_json, immediate, status, next_attempt_at, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
        (str(uuid4()), user_id, kind, dedupe_key, text[:MAX_TEXT], _encode_embed(embed),
         json.dumps([asdict(a) for a in actions]) if actions else None, 1 if immediate else 0, _iso(max(due, now)), _iso(now)))
    return cursor.rowcount == 1


def withdraw_in_transaction(tx: Transaction, dedupe_key: str) -> bool:
    """Live, 2026-12-05: a question held for quiet hours went out after he had already answered it. A notice still waiting (never claimed or
    tried) whose point has passed is taken back; True when one was."""
    return tx.execute("DELETE FROM notifications WHERE dedupe_key = ? AND status = 'pending' AND attempts = 0", (dedupe_key,)).rowcount > 0


def drop_lead_while_waiting(core: CoreDatabase, lead: str) -> int:
    """D177: the same opening sentence taken off notices that have not gone out yet. Returns how many."""
    return apply_transition(core, write=lambda tx, _s: tx.execute(
        "UPDATE notifications SET text = substr(text, ?) WHERE status = 'pending' AND attempts = 0 AND substr(text, 1, ?) = ? AND length(text) > ?",
        (len(lead) + 1, len(lead), lead, len(lead))).rowcount)


class NotificationQueue:
    def __init__(self, db_path: str | Path | None = None, *, core: CoreDatabase | None = None) -> None:
        self._core = core if core is not None else CoreDatabase(Path(db_path))

    def enqueue(self, *, user_id: str, kind: str, dedupe_key: str, text: str, now: datetime, embed: EmbedSpec | None = None,
                actions: tuple[ActionSpec, ...] = (), immediate: bool = False) -> bool:
        def write(tx: Transaction, _s: object) -> bool:
            return enqueue_in_transaction(tx, user_id=user_id, kind=kind, dedupe_key=dedupe_key, text=text, now=now, embed=embed, actions=actions,
                                          immediate=immediate)

        return apply_transition(self._core, write=write)

    def release_stale(self, now: datetime) -> None:
        """Live, 2026-12-21: a row left `sending` by a locked database went back only inside `claim_due`, which a settling dispatcher calls
        only when something else is due for that person; it waited for hours. Every pass now releases it first."""
        apply_transition(self._core, write=lambda tx, _s: tx.execute(
            "UPDATE notifications SET status = 'pending', claimed_at = NULL WHERE status = 'sending' AND claimed_at <= ?", (_iso(now - STALE_CLAIM),)))

    def peek_due(self, now: datetime, *, quiet: bool) -> list[tuple[str, str, bool]]:
        """(id, user_id, immediate) of what `claim_due` would take now, without claiming it (owner, 2026-12-01: the dispatcher lets a burst settle)."""
        with self._core.transaction() as tx:
            gate = "AND immediate = 1" if quiet else ""
            return [(r["id"], r["user_id"], bool(r["immediate"])) for r in tx.fetch_all(
                f"SELECT id, user_id, immediate FROM notifications WHERE status = 'pending' AND next_attempt_at <= ? {gate}", (_iso(now),))]

    def mark_held(self, now: datetime) -> None:
        """Owner, 2026-11-30: a notice held for quiet hours says since when (`get_held_keys`), so the time to answer it starts on delivery."""
        apply_transition(self._core, write=lambda tx, _s: self._mark_held(tx, now))

    @staticmethod
    def _mark_held(tx: Transaction, now: datetime) -> None:
        tx.execute("UPDATE notifications SET held_since = ? WHERE status = 'pending' AND immediate = 0 AND next_attempt_at <= ? "
                   "AND held_since IS NULL", (_iso(now), _iso(now)))

    def claim_due(self, now: datetime, *, quiet: bool, limit: int = 20, user_ids: set[str] | None = None) -> list[Notification]:
        """Oldest first. During quiet hours only `immediate` rows leave the queue; the others simply wait, which costs them no attempt."""
        def write(tx: Transaction, _s: object) -> list:
            tx.execute("UPDATE notifications SET status = 'pending', claimed_at = NULL WHERE status = 'sending' AND claimed_at <= ?", (_iso(now - STALE_CLAIM),))
            gate = "AND immediate = 1" if quiet else ""
            if quiet:
                self._mark_held(tx, now)
            if user_ids is not None:
                if not user_ids:
                    return []
                gate += f" AND user_id IN ({','.join('?' * len(user_ids))})"
            rows = tx.fetch_all(f"SELECT * FROM notifications WHERE status = 'pending' AND next_attempt_at <= ? {gate} ORDER BY created_at, rowid LIMIT ?",
                                (_iso(now), *(sorted(user_ids) if user_ids else ()), limit))
            for row in rows:
                tx.execute("UPDATE notifications SET status = 'sending', claimed_at = ? WHERE id = ?", (_iso(now), row["id"]))
            return rows

        return [Notification(id=r["id"], user_id=r["user_id"], kind=r["kind"], text=r["text"], embed=_decode_embed(r["embed_json"]),
                             actions=_decode_actions(r["actions_json"]), immediate=bool(r["immediate"]), attempts=r["attempts"])
                for r in apply_transition(self._core, write=write)]

    def record(self, notification: Notification, result: DeliveryResult, now: datetime) -> None:
        """`DELIVERED` is final. Anything else is retried with a rising delay until MAX_ATTEMPTS, then kept as `failed`: never deleted, for the audit."""
        attempts = notification.attempts + 1

        def write(tx: Transaction, _s: object) -> None:
            if result is DeliveryResult.DELIVERED:
                tx.execute("UPDATE notifications SET status = 'delivered', attempts = ?, delivered_at = ?, last_outcome = ?, claimed_at = NULL WHERE id = ?",
                           (attempts, _iso(now), result.value, notification.id))
            elif attempts >= MAX_ATTEMPTS:
                tx.execute("UPDATE notifications SET status = 'failed', attempts = ?, last_outcome = ?, claimed_at = NULL WHERE id = ?",
                           (attempts, result.value, notification.id))
            else:
                delay = RETRY_DELAYS[attempts - 1] if attempts <= len(RETRY_DELAYS) else LATER_DELAY
                tx.execute("UPDATE notifications SET status = 'pending', attempts = ?, next_attempt_at = ?, last_outcome = ?, claimed_at = NULL WHERE id = ?",
                           (attempts, _iso(now + delay), result.value, notification.id))

        apply_transition(self._core, write=write)
        try:
            from infrastructure.decision_log import conversation_log
            what = ("Sent." if result is DeliveryResult.DELIVERED else
                    "Sending failed for good." if attempts >= MAX_ATTEMPTS else "Sending failed; retried later.")
            conversation_log(what, notification.text if result is DeliveryResult.DELIVERED or attempts == 1 else None,
                             kind=notification.kind, outcome=result.value, attempt=attempts,
                             buttons=[a.label for a in notification.actions] if notification.actions else None)
        except Exception:  # pragma: no cover - a log line never stops a delivery
            pass

    def counts(self) -> dict[str, int]:
        with self._core.transaction() as tx:
            return {r["status"]: r["n"] for r in tx.fetch_all("SELECT status, COUNT(*) AS n FROM notifications GROUP BY status")}
