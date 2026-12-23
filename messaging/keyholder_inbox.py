"""
messaging/keyholder_inbox.py

KeyholderInboxWatch (owner, 2026-11-13: "I won't be online on this account"): the keyholder account (AI_Coach_Keyholder) is not read by a
person, but strangers may message it, for example someone who joined its premade lock by mistake and needs releasing. This watch lists the
account's Chaster conversations (`GET /conversations`, statuses `pending` (message requests) and `approved`; scope `messaging`; read-only)
and FORWARDS each new message from anyone but the owner and the account itself to the owner's Discord DM, once. Owner's choice: forward
only; since D287 somebody new who fits his limits gets his own saved message (messaging/applicants.py), nothing else is sent, nothing touches a lock.

Only each conversation's `lastMessage` is read: several messages between two passes arrive as the newest one, with a note to open the
conversation. The first pass ever is the baseline: what is already there is recorded and not forwarded. State lives in `keyholder_inbox_seen`
(migration 059): one row per conversation with the last message id handled. Message text is not stored there; the forwarded excerpt goes
through the notification queue like every other notice.

An INVITED person (D156, 2026-12-10): their conversation's messages are read too, because `accept` followed by a second message within the same
minute, or by one written from the keyholder account, was never the last message and was lost without a trace. Their newest `accept` or `decline`
since the invitation counts (it ends the "invited" state, so it is taken once); checked when the conversation changed and once after every start.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import iso as _iso, parse_iso as _parse_iso

logger = logging.getLogger("ai_coach_keyholder.messaging.keyholder_inbox")

__all__ = ["KeyholderInboxWatch", "keyholder_inbox_loop", "INBOX_POLL_SECONDS", "EXCERPT", "invitation_answer"]

INBOX_POLL_SECONDS = 300          # every five minutes
EXCERPT = 300                     # characters of a message in the notice
_STATUSES = ("pending", "approved")
_BASELINE = "__baseline__"


def invitation_answer(text: str) -> str | None:
    """'accept' or 'decline' when the message is exactly that (any case, quotes or a full stop around it), else None."""
    command = (text or "").strip().lower().strip("`'\"\u201c\u201d\u2018\u2019.! \n")
    return command if command in ("accept", "decline") else None


def _username(users: object, user_id: str | None) -> str:
    if isinstance(users, list):
        for user in users:
            if isinstance(user, dict) and user.get("_id") == user_id and isinstance(user.get("username"), str):
                return user["username"]
    return "someone"


class KeyholderInboxWatch:
    # Multi-wearer over Chaster (owner, 2026-11-28), set in the wiring when multi-wearer is on: `tenant_status(account)` -> 'invited' |
    # 'active' | 'suspended' | None; `on_invited(account, conversation_id, text)` answers an invited wearer (accept / decline / the invitation);
    # `join` (messaging.join_requests.JoinRequests) turns a stranger's message into a request with Approve / Ignore.
    tenant_status: Callable[[str], str | None] | None = None
    on_invited: Callable[[str, str, str], None] | None = None
    invited_since: Callable[[str], datetime | None] | None = None
    join = None
    applicants = None                 # D287: messaging.applicants.Applicants: their public statistics, and the owner's saved message to a good fit

    def __init__(self, core: CoreDatabase, *, tokens, client, keyholder_user_id: str, own_account_id: Callable[[], str | None],
                 owner_account_id: str | None, notify: Callable[..., None]) -> None:
        """`own_account_id()` is the keyholder account's own Chaster id (read when needed: it changes when the account is re-linked);
        `notify(key, text)` queues a notice for the owner."""
        self._core = core
        self._tokens = tokens
        self._client = client
        self._kh_user = keyholder_user_id
        self._own = own_account_id
        self._owner = owner_account_id
        self._notify = notify
        self._looked_back: set[str] = set()       # invited people's conversations read once since this start

    def run(self, now: datetime) -> int:
        """One pass; returns how many messages were forwarded. Raises on a failed read (the loop logs it and tries again later)."""
        own = self._own()
        conversations: list[dict] = []
        failed: list[tuple[str, Exception]] = []
        for status in _STATUSES:
            try:
                body = self._tokens.call_with_token(self._kh_user, now=now, operation=lambda token, s=status: self._client.list_conversations(
                    access_token=token, status=s))
            except Exception as exc:
                # Live, 2026-12-06: Chaster answered 403 from 10:49 and the whole pass stopped. One list failing no longer hides the
                # other, and the log says which one.
                failed.append((status, exc))
                continue
            conversations.extend(c for c in body if isinstance(c, dict))
        with self._core.transaction() as tx:      # the first pass that succeeds is the baseline, even with no conversation at all
            baseline = tx.fetch_one("SELECT 1 FROM keyholder_inbox_seen WHERE conversation_id = ?", (_BASELINE,)) is None
        if failed and (baseline or len(failed) == len(_STATUSES)):
            raise failed[-1][1]                   # nothing read, or a baseline that would miss a list: try again next interval
        if failed:
            logger.warning("The keyholder inbox read only part of the conversations; failed: %s.", "; ".join(
                f"{status} ({type(exc).__name__}, status {getattr(exc, 'status_code', None)})" for status, exc in failed))
        forwarded = 0
        for conversation in conversations:
            conversation_id, last = conversation.get("_id"), conversation.get("lastMessage")
            if not isinstance(conversation_id, str) or not isinstance(last, dict) or not isinstance(last.get("_id"), str):
                continue
            with self._core.transaction() as tx:
                row = tx.fetch_one("SELECT last_message_id FROM keyholder_inbox_seen WHERE conversation_id = ?", (conversation_id,))
            unchanged = row is not None and row["last_message_id"] == last["_id"]
            invited = None if baseline else self._invited_in(conversation, own)
            if invited is not None and (not unchanged or conversation_id not in self._looked_back):
                if not self._answer_invited(invited, conversation_id, None if unchanged else last, now):
                    continue                      # not read or not answered: the same message is tried again on the next pass
                self._looked_back.add(conversation_id)
            if unchanged:
                continue
            sender = last.get("user")
            worth = not baseline and sender not in (own, self._owner) and sender is not None
            status = None
            if worth and self.tenant_status is not None:
                try:
                    status = self.tenant_status(sender)
                except Exception:
                    logger.exception("The tenant lookup failed; the message is forwarded as a stranger's.")
            if worth and status in ("active", "suspended"):
                worth = False                     # a wearer's own chat: their runtime answers it, never forwarded to the owner
            elif worth and (status == "invited" or sender == invited):
                worth = False                     # answered above (`accept` may have made them a wearer by now)
            if worth and self.join is not None:
                text = last.get("message") if isinstance(last.get("message"), str) else ""
                excerpt = text[:EXCERPT] + ("..." if len(text) > EXCERPT else "")
                name = _username(conversation.get("users"), sender)
                fit = self.applicants.look(name, text, now) if self.applicants is not None else None
                before, still_open = self.join.heard_before(sender)
                if fit is not None and fit.kind == "no":              # D287: nothing to approve, nothing sent
                    self._notify(f"keyholder_inbox:{last['_id']}", f"New Chaster message to your keyholder account from {name}: \"{excerpt}\" {fit.words} "
                                                                   "I sent nothing, and there is nothing to approve.")
                    self._handled(conversation_id, last["_id"], now)
                    forwarded += 1
                    continue
                made = self.join.record(account=sender, username=name, conversation_id=conversation_id, now=now)
                self._notify(f"keyholder_inbox:{last['_id']}",
                             f"New Chaster message to your keyholder account from {name}: \"{excerpt}\" "
                             + (f"{fit.words} " if fit is not None else "")
                             + ("Should they join as a wearer? " + ("They are invited only if you approve." if self.applicants is not None else
                                                                    "Nothing is sent to them unless you approve.") if made else
                                "Their join request is already waiting for you."),
                             *((made[1],) if made else (still_open,) if still_open else ()))
                if made and fit is not None:
                    self._handled(conversation_id, last["_id"], now)      # first: a failure below never sends the message twice
                    done = ("You decided about them before, so I sent nothing." if before else
                            self.applicants.answer(fit, account=sender, conversation_id=conversation_id, text=text, now=now))
                    self._notify(f"keyholder_inbox:answered:{last['_id']}", f"{name}: {done}")
                forwarded += 1
                worth = False
            if worth:
                text = last.get("message") if isinstance(last.get("message"), str) else ""
                excerpt = text[:EXCERPT] + ("..." if len(text) > EXCERPT else "")
                request = " (a message request)" if conversation.get("status") == "pending" else ""
                self._notify(f"keyholder_inbox:{last['_id']}",
                             f"New Chaster message to your keyholder account{request} from {_username(conversation.get('users'), sender)}: "
                             f"\"{excerpt}\" Open the conversation on Chaster for the rest; nothing was answered.")
                forwarded += 1
            self._handled(conversation_id, last["_id"], now)
        if baseline:
            with self._core.transaction() as tx:
                tx.execute("INSERT OR IGNORE INTO keyholder_inbox_seen (conversation_id, last_message_id, seen_at) VALUES (?, '-', ?)", (_BASELINE, _iso(now)))
        return forwarded


    def _handled(self, conversation_id: str, message_id: str, now: datetime) -> None:
        with self._core.transaction() as tx:
            tx.execute("INSERT INTO keyholder_inbox_seen (conversation_id, last_message_id, seen_at) VALUES (?, ?, ?) "
                       "ON CONFLICT(conversation_id) DO UPDATE SET last_message_id = excluded.last_message_id, seen_at = excluded.seen_at",
                       (conversation_id, message_id, _iso(now)))

    # ------------------------------------------------------------------ an invited person (D156)

    def _invited_in(self, conversation: dict, own: str | None) -> str | None:
        """The invited person this conversation is with, whoever wrote last; None when there is none."""
        if self.tenant_status is None or self.on_invited is None:
            return None
        users = conversation.get("users") if isinstance(conversation.get("users"), list) else []
        ids = [u.get("_id") for u in users if isinstance(u, dict)] + [conversation["lastMessage"].get("user")]
        for account in dict.fromkeys(i for i in ids if isinstance(i, str) and i not in (own, self._owner)):
            try:
                if self.tenant_status(account) == "invited":
                    return account
            except Exception:
                logger.exception("The tenant lookup failed; the message is forwarded as a stranger's.")
        return None

    def _answer_invited(self, account: str, conversation_id: str, last: dict | None, now: datetime) -> bool:
        """Hands on their newest `accept` or `decline` since the invitation, else their new message (`last`). False: try again next pass."""
        try:
            since = self.invited_since(account) if self.invited_since is not None else None
            messages = self._tokens.call_with_token(self._kh_user, now=now, operation=lambda token: self._client.list_messages(
                access_token=token, conversation_id=conversation_id))
        except Exception as exc:
            logger.warning("An invited person's messages could not be read (%s, status %s); will retry next interval.", type(exc).__name__,
                           getattr(exc, "status_code", None))
            return False
        answers = []
        for message in messages if since is not None else ():
            text = message.get("message")
            if message.get("user") != account or not isinstance(text, str) or invitation_answer(text) is None:
                continue
            try:
                written = _parse_iso(str(message["createdAt"]))
            except (KeyError, ValueError, TypeError):
                continue
            if written > since:
                answers.append((written, text))
        if answers:
            text = max(answers, key=lambda a: a[0])[1]
        elif last is not None and last.get("user") == account:
            text = last.get("message") if isinstance(last.get("message"), str) else ""
        else:
            return True                           # nothing of theirs to answer
        try:
            self.on_invited(account, conversation_id, text)
        except Exception:
            logger.exception("Answering an invited wearer over Chaster failed.")
            return not answers                    # an `accept` that failed is tried again; a repeated invitation is not
        return True


async def keyholder_inbox_loop(watch: KeyholderInboxWatch, clock, *, interval_seconds: float = INBOX_POLL_SECONDS,
                               initial_delay_seconds: float = 60.0) -> None:
    await asyncio.sleep(initial_delay_seconds)
    while True:
        try:
            forwarded = await asyncio.to_thread(watch.run, clock.now())
            if forwarded:
                logger.info("Keyholder inbox: %d new message(s) forwarded to the owner.", forwarded)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Live, 2026-12-06: it failed every 5 minutes from 10:49 with only the error type logged; the HTTP status and the client's
            # message (which never holds the token) say why.
            logger.warning("The keyholder inbox pass failed (%s, status %s: %s); will retry next interval.", type(exc).__name__,
                           getattr(exc, "status_code", None), str(exc)[:200])
        await asyncio.sleep(interval_seconds)
