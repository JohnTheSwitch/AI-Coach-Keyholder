"""
system/seal_check.py

D168 (owner, 2026-12-10, "Yes" to the proposal): a wearer who keeps a backup key behind a numbered seal may have the seal checked, whenever they like. They ask, get
two words to write on paper, and send a photo with the paper and the seal. The local image model (`read(image) -> raw JSON`, wired in system/tenant_factory.py) only
reads what is in the picture; code decides:

- the two words must be on the paper, so an older photo does not count; a pair works once, for WORDS_LAST;
- the number is compared with the first one, digits only. A number one digit away from it is read again from a second photo before anything is said about it;
- another number, no seal, or a seal that looks open is NEVER an infraction: they are asked why, the keyholder is told, and that is all. The key is theirs to use
  for safety, and the new seal counts from then on.

The bot never asks for a photo by itself, and the picture is not stored. Only writer of `seal_checks` (migration 123): the number, never a picture.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.text import plain_text
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso

__all__ = ["SealCheck", "wants_seal_check", "READ_PROMPT", "READ_SCHEMA", "WORDS", "WORDS_LAST", "ABOUT_SEAL", "NOT_MINE", "UNREADABLE_FILE",
           "SEAL_CHECK_SINCE"]

logger = logging.getLogger("ai_coach_keyholder.system.seal_check")

WORDS_LAST = timedelta(hours=24)
SEAL_CHECK_SINCE = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
# Short, everyday, and none easily read as another one in handwriting.
WORDS = ("apple", "bridge", "candle", "desert", "eagle", "forest", "garden", "hammer", "island", "jacket", "kitchen", "lemon", "mirror", "number", "orange", "pencil",
         "queen", "rabbit", "silver", "tiger", "umbrella", "violin", "window", "yellow", "zebra", "butter", "circus", "dragon", "flower", "guitar")

READ_PROMPT = """The photo may show a numbered security seal (a plastic or wire tag with a printed number; its loop can only be opened by cutting it) and a piece of \
paper with handwritten words. Report only what you can see, never guess.
seal_visible: such a seal is in the photo.
number: every digit printed on the seal, in order; an empty string when you cannot read all of them.
loop: "open" only when you clearly see that the loop is cut, broken or pulled out of the tag; "closed" when it runs into the tag; otherwise "unclear".
paper_words: the words written by hand on the paper, exactly as written; an empty string when there is no paper."""
READ_SCHEMA = {"type": "object", "properties": {"seal_visible": {"type": "boolean"}, "number": {"type": "string"},
                                               "loop": {"type": "string", "enum": ["closed", "open", "unclear"]}, "paper_words": {"type": "string"}},
               "required": ["seal_visible", "number", "loop", "paper_words"]}

ABOUT_SEAL = ("If you keep a backup key behind a numbered seal, I can check the seal for you, whenever you like. Say \"check my seal\": I give you two words to write on paper, and you "
              "send me a photo of the paper next to the seal. I compare the number with the first one. I never ask for it myself, and a different number never costs you anything.")
NOT_MINE = "I can't tell what that picture is for. I only look at photos of the seal on your backup key: say \"check my seal\" and I tell you how. For anything else, tell me in words."
UNREADABLE_FILE = "I couldn't open that picture. That's on my side, and it doesn't count against you. Please try once more, as an ordinary photo."
LATER = "I can't read photos right now. Send it again in a few minutes; your two words stay the same."

_SEAL = re.compile(r"\bseal(?:s|ed)?\b")
_ABOUT_KEY = re.compile(r"\b(?:check|photo|photos|picture|pictures|pic|pics|image|verify|verification|number|numbered|prove|proof|key|keys|backup|spare|container|box|look|compare|intact|new)\b")
_OTHER_SEAL = re.compile(r"\bseal(?:ed)? (?:the deal|my lips|with a kiss|my fate)\b|\bwax seal\b")

_REASONS = {"seal_key": ("I needed the key", "needed the key"), "seal_broke": ("The seal broke", "says that the seal broke"), "seal_new": ("I put a new seal on", "put a new seal on")}


def wants_seal_check(text: str) -> bool:
    """"Check my seal", "can you see from a photo whether the key is still sealed?"."""
    if not isinstance(text, str) or len(text) > 600:
        return False
    folded = " ".join(plain_text(text).split())
    return _SEAL.search(folded) is not None and _ABOUT_KEY.search(folded) is not None and _OTHER_SEAL.search(folded) is None


def _digits(value: object) -> str:
    return "".join(c for c in str(value or "") if c.isdigit())


def _close(a: str, b: str) -> bool:
    """One digit read differently, missing or added: more likely the photo than another seal."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def words_on(paper: object, words: str) -> bool:
    """Both words are on the paper; one letter may be read differently."""
    seen = re.findall(r"[a-z]+", plain_text(str(paper or "")))
    seen += ["".join(seen)]
    return all(any(difflib.SequenceMatcher(None, w, s).ratio() >= 0.8 or w in s for s in seen) for w in words.split())


class SealCheck:
    """One wearer's seal. `tell_keyholder(key, text)` reaches the person who holds the keyholder account."""

    def __init__(self, core: CoreDatabase, *, user_id: str, read: Callable[[bytes], str], tell_keyholder: Callable[[str, str], None] | None = None,
                 choose: Callable[[tuple[str, ...]], str] = secrets.choice) -> None:
        self._core, self._user, self._read, self._tell, self._choose = core, user_id, read, tell_keyholder, choose

    # ------------------------------------------------------------------ asking

    def start(self, now: datetime) -> str:
        """The two words for the next photo; asked again within WORDS_LAST they stay the same."""
        row = self._row()
        if not self._open(row, now):
            first = self._choose(WORDS)
            words = f"{first} {self._choose(tuple(w for w in WORDS if w != first))}"
            self._save(words=words, words_at=_iso(now))
        else:
            words = row["words"]
        known = row is not None and row["number"]
        return (f"Write these two words on paper: {words.upper()}. Put the paper next to the seal and send me one photo, here, with the number and both words easy to read. "
                f"The words work for 24 hours.\n{'I compare the number with the one I know.' if known else 'I remember the number and compare later photos with it.'} I don't keep the photo "
                "itself, only the number. Nothing about this can cost you anything.")

    def is_open(self, now: datetime) -> bool:
        return self._open(self._row(), now)

    # ------------------------------------------------------------------ the photo

    def handle(self, images: tuple[bytes, ...], now: datetime) -> OutgoingMessage | str | None:
        """The reply to a picture while a check is open; None when none is (then it is not read at all)."""
        row = self._row()
        if not images or not self._open(row, now):
            return None
        try:
            seen = json.loads(self._read(images[0]))
        except Exception:
            logger.exception("A photo of a seal could not be read.")
            return LATER
        if not isinstance(seen, dict):
            return LATER
        number, there, known = _digits(seen.get("number")), seen.get("seal_visible") is True, row["number"] or ""
        told = words_on(seen.get("paper_words"), row["words"])
        # The number itself and the words stay out of the log.
        decision("seal", "A photo of a seal was read.", seal=there, digits=len(number), same=bool(known) and number == known, words_match=told, loop=str(seen.get("loop")))
        if not told:
            return f"I can't read the two words on the paper in this photo. They are {row['words'].upper()}. Please write them large and send the photo again."
        if not there:
            if not known:
                return "I don't see a numbered seal in this photo. Please send one where the seal and its number are easy to see."
            return self._ask("missing", "", "I don't see the seal in this photo. If it's only out of the picture, send the photo again. If it's gone, that's all right: what happened?", now)
        if len(number) < 3:
            return "I can see the seal, but I can't read its whole number. Please send a sharper photo from closer up; the two words stay the same."
        if not known:
            card = str(uuid4())
            self._save(ask_id=card, ask_kind="first", ask_number=number)
            return OutgoingMessage(text=f"I read the number {number}. Is that right?", actions=(
                ActionSpec(action_id=f"wearer:seal_right:{card}", label="Yes", style="primary"), ActionSpec(action_id=f"wearer:seal_wrong:{card}", label="No")))
        if number != known:
            if _close(number, known) and row["reread"] != number:
                self._save(reread=number)
                return "I'm not sure about one digit of the number. Please send one more photo, sharper and from closer up; the two words stay the same."
            return self._ask("changed", number, f"This seal has the number {number}; the one I know is {known}. That's all right, I only want to know: what happened?", now)
        if seen.get("loop") == "open":
            return self._ask("open", number, f"The number is the same, {number}, but the seal looks open to me. What happened?", now,
                             more=(ActionSpec(action_id="wearer:seal_closed:{card}", label="It's closed"),))
        self._save(words=None, words_at=None, reread=None, checked_at=_iso(now))
        return f"It's the same seal: {number}, as before. Thank you for showing me."

    def _ask(self, kind: str, number: str, text: str, now: datetime, more: tuple[ActionSpec, ...] = ()) -> OutgoingMessage:
        card = str(uuid4())
        self._save(ask_id=card, ask_kind=kind, ask_number=number, checked_at=_iso(now), reread=None)
        what = {"missing": "shows no seal", "changed": "shows a seal with another number than before", "open": "shows a seal that looks open"}[kind]
        self._say(f"seal:{card}", f"The photo of the seal on their backup key {what}. I've asked why. Nothing happens because of it: they may need that key.")
        return OutgoingMessage(text=text, actions=(*(ActionSpec(action_id=f"wearer:{a}:{card}", label=label) for a, (label, _said) in _REASONS.items()),
                                                   *(ActionSpec(action_id=a.action_id.replace("{card}", card), label=a.label, style="primary") for a in more)))

    # ------------------------------------------------------------------ the answer

    def press(self, *, row_id: str, action: str, now: datetime) -> str:
        row = self._row()
        if row is None or row["ask_id"] is None or row["ask_id"] != row_id:
            return "That question is closed. Say \"check my seal\" to start again."
        kind, number, closed = row["ask_kind"], row["ask_number"], {"ask_id": None, "ask_kind": None, "ask_number": None}
        if kind == "first":
            if action == "seal_wrong":
                self._save(**closed)
                return "Then I misread it. Please send a sharper photo from closer up; the two words stay the same."
            if action != "seal_right":
                return "That isn't one of the options."
            self._save(**closed, number=number, first_at=_iso(now), checked_at=_iso(now), words=None, words_at=None)
            return f"Noted: {number}. Say \"check my seal\" whenever you want to show me that it's still the same one."
        if action == "seal_closed" and kind == "open":
            self._save(**closed, words=None, words_at=None)
            self._say(f"seal:{row_id}:why", "About the seal on their backup key: they say it's closed, and the number is the same as before.")
            return "Good, then I misjudged the photo. It's the same number as before."
        if action not in _REASONS:
            return "That isn't one of the options."
        # Another number is the seal they have now. A seal that is gone or open starts over with the next photo.
        self._save(**closed, number=number if kind == "changed" else None, words=None, words_at=None)
        decision("seal", "The wearer said why the seal is another one or gone.", kind=kind, reason=action.removeprefix("seal_"))
        self._say(f"seal:{row_id}:why", f"About the seal on their backup key: the wearer {_REASONS[action][1]}.")
        lead = "That's what the key is for, and nothing happens because of it." if action == "seal_key" else "Thank you for telling me. Nothing happens because of it."
        return f"{lead} " + (f"From now on I compare with {number}." if kind == "changed" else "When a new seal is on, say \"check my seal\" and I remember its number.")

    # ------------------------------------------------------------------ internals

    def _say(self, key: str, text: str) -> None:
        if self._tell is None:
            return
        try:
            self._tell(key, text)
        except Exception:
            logger.exception("The keyholder could not be told about a seal.")

    @staticmethod
    def _open(row, now: datetime) -> bool:
        return row is not None and row["words"] is not None and now - parse_iso(row["words_at"]) <= WORDS_LAST

    def _row(self):
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT * FROM seal_checks WHERE user_id = ?", (self._user,))

    def _save(self, **values) -> None:
        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT OR IGNORE INTO seal_checks (user_id) VALUES (?)", (self._user,))
            tx.execute(f"UPDATE seal_checks SET {', '.join(f'{k} = ?' for k in values)} WHERE user_id = ?", (*values.values(), self._user))

        apply_transition(self._core, write=write)
