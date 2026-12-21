"""
system/gear_talk.py

D165 (owner, 2026-12-10: "I wanna say that I have a collar and the AI would pick it up on it's own and just be like: do you want me to add a collar to your toy
gear?"): gear that comes up in conversation, for the owner and for every other wearer.

A message that names a known piece is read for what it says about owning it: code finds the pieces, the local model says per piece whether the writer OWNS it or it is
GONE, and the wearer is asked below the ordinary reply. Only a yes changes the list, over the same `gear add` / `gear remove` they could type. Without a model only
plain wordings ("I bought a blindfold") count. A piece is asked about once a day at most.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage
from infrastructure.decision_log import decision
from infrastructure.pass_errors import log_fallback
from infrastructure.text import plain_text
from obedience.service import GEAR, GYM, ROLE

__all__ = ["GearTalk", "mentioned", "owns_in_plain_words", "PROMPT", "read_answer", "gear_meaning", "says_yes", "says_no"]

logger = logging.getLogger("ai_coach_keyholder.system.gear_talk")

ASK_AGAIN = timedelta(hours=24)
OPEN_FOR = timedelta(hours=6)
MOST = 6                                             # pieces read per message, one short model call each
PLUGS = frozenset({"deep_diver", "bijou_small", "bijou_large", "gildo_27", "plug_joy_medium", "rimfire_s", "butt_plug"})
DILDOS = frozenset({"dildo_purple", "dildo_big", "dildo"})
CUFFS = frozenset({"toy_cuffs", "leather_cuffs", "handcuffs"})

# Words that name a piece. Words with an everyday meaning of their own in this chat ("lock", "band", "mask", "harness" alone) are left out.
_WORDS: dict[str, str] = {
    "collar": "collar", "day collar": "collar", "blindfold": "blindfold", "sleep mask": "blindfold", "leash": "leash", "nipple clamps": "clamps", "clamps": "clamps",
    "clothespins": "clothespins", "clothes pins": "clothespins", "clothespegs": "clothespins", "clothes pegs": "clothespins", "ball gag": "gag", "gag": "gag",
    "pup hood": "pup_hood", "puppy hood": "pup_hood", "dog hood": "pup_hood", "handcuffs": "handcuffs", "leather cuffs": "leather_cuffs", "fluffy cuffs": "toy_cuffs",
    "furry cuffs": "toy_cuffs", "bondage cuffs": "leather_cuffs", "bondage straps": "straps", "straps": "straps", "bondage harness": "bondage_harness",
    "bondage rope": "rope_cotton", "cotton rope": "rope_cotton", "soft rope": "rope_cotton", "hemp rope": "rope_hemp", "jute rope": "rope_hemp", "padlocks": "padlocks",
    "ropes": "rope_cotton", "rope": "rope_cotton", "cuffs": "leather_cuffs", "ring gag": "gag", "ring gags": "gag",
    "vibrating butt plug": "deep_diver", "vibrating plug": "deep_diver", "anal vibrator": "deep_diver", "glass plug": "gildo_27", "butt plug": "butt_plug", "buttplug": "butt_plug",
    "anal plug": "butt_plug", "plug": "butt_plug", "dildo": "dildo", "magic wand": "wand", "wand vibrator": "wand", "wand": "wand", "vibrating sleeve": "sleeve",
    "treadmill": "treadmill", "rowing machine": "rower", "rower": "rower", "dumbbells": "weights", "dumbbell": "weights", "kettlebell": "weights", "free weights": "weights",
    "weights": "weights", "resistance bands": "bands", "exercise bands": "bands", "exercise bike": "exercise_bike", "stationary bike": "exercise_bike", "spin bike": "exercise_bike",
}
_PLURAL_ONLY = frozenset(w for w in _WORDS if w.endswith("s"))
_WORD = re.compile(r"\b(" + "|".join(sorted((re.escape(w) + ("" if w in _PLURAL_ONLY else "s?") for w in _WORDS), key=len, reverse=True)) + r")\b")
_ANOTHER = re.compile(r"\b(new|another|second|also|bought|got|ordered|received|arrived|just)\b")
_MAYBE_GONE = re.compile(r"\b(broke\w*|torn|tore|ripped|snapped|lost|lose|threw|thrown|sold|gave|stolen|gone|without|anymore|any more|no longer|doesn't work|stopped working|don't have|do not have|"
                         r"can't find|cannot find|got rid|returned)\b")
_OWNS = re.compile(r"\bi(?:'ve| have)?(?: just| now| also| recently| finally)* (?:bought|got|own|received|picked up|have)(?: (?:myself|me|some|a|an|one|two|few|new|my|own|pair of|set of|couple of|"
                   r"first|pretty|cheap|nice|black|leather|metal|small|big))* $")

PROMPT = """You read ONE chat message by somebody who plays with bondage gear, toys and home gym equipment. You are asked about ONE piece. Answer with exactly one word:

OWNS - the writer says or clearly shows that this piece is theirs and they have it now (they have it, bought it, it arrived, they wear or use their own)
GONE - the writer says that their piece is broken, lost, sold, given away or no longer theirs
NONE - anything else: they want it, may buy it, ordered it and wait for it, ask about it, dream of it, talk about somebody else's, an animal's or a shop's piece, or \
about something that only shares the name

If you are not sure, answer NONE."""

_YES = re.compile(r"(?:(?:yes|yeah|yep|yup|sure|ok|okay|of course|absolutely|definitely|please|do (?:it|that|so)|go ahead|add (?:it|them|that|those)|remove (?:it|them)|take (?:it|them) off|correct|right|"
                  r"to (?:my|the) gear|sir|mistress|miss|coach|thank you|thanks|you can|you may|alright|all right|fine)\b[\s,.!]*)+")
_NO = re.compile(r"(?:no|nope|nah|not now|don't|do not|please don't|not yet|rather not|i'd rather not|no need)(?:[\s,.!]*(?:add (?:it|them)|do (?:it|that)|sir|mistress|miss|coach|thank you|thanks|please|need))*[\s,.!]*")


def _folded(text: str) -> str:
    return " ".join(plain_text(text).split())


def says_yes(text: str) -> bool:
    return isinstance(text, str) and len(text) <= 80 and _YES.fullmatch(_folded(text)) is not None


def says_no(text: str) -> bool:
    return isinstance(text, str) and len(text) <= 80 and _NO.fullmatch(_folded(text)) is not None


def mentioned(text: str) -> list[tuple[str, str]]:
    """[(piece, the word they used)] in the order they stand in the message, every piece once."""
    out: dict[str, str] = {}
    for m in _WORD.finditer(_folded(text)):
        word = m.group(1)
        out.setdefault(_WORDS.get(word) or _WORDS[word.removesuffix("s")], word)
    return list(out.items())


def _a_list(text: str, pieces: list[tuple[str, str]]) -> bool:
    """Three or more distinct pieces in a comma list, with no word about wanting, losing or asking."""
    folded = _folded(text)
    return (len({p for p, _w in pieces}) >= 3 and folded.count(",") >= 2 and "?" not in text and _MAYBE_GONE.search(folded) is None
            and re.search(r"\b(want|wish|would like|buy|buying|order|ordering|need)\b", folded) is None)


def owns_in_plain_words(text: str, word: str) -> bool:
    """Without a model: "I (just) bought / have / own a <word>"."""
    folded = _folded(text)
    return any(_OWNS.search(folded[:m.start()]) is not None for m in re.finditer(rf"\b{re.escape(word)}\b", folded))


def read_answer(answer: str | None) -> str | None:
    found = {w for w in ("OWNS", "GONE", "NONE") if re.search(rf"\b{w}\b", (answer or "").upper())}
    return found.pop() if len(found) == 1 and found != {"NONE"} else None


def gear_meaning(model) -> Callable[[str, str], str | None] | None:
    """(piece word, text) -> the model's one word; None without a model."""
    if model is None:
        return None
    from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole

    def meaning(word: str, text: str) -> str | None:
        return model.generate(request=ModelGenerationRequest(
            messages=(ModelMessage(role=ModelMessageRole.SYSTEM, content=PROMPT), ModelMessage(role=ModelMessageRole.USER, content=f"Piece: {word}\nMessage: {text}")),
            max_output_characters=20, deterministic=True))

    return meaning


def _article(name: str) -> str:
    return name if name.endswith("s") else f"{'an' if name[0].lower() in 'aeiou' else 'a'} {name}"


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


class GearTalk:
    """One wearer's gear in conversation. `obedience`: their ObedienceTasks (`owned_gear`, `gear_command`, `generic_names`). `meaning(piece word, text)` -> the model's
    answer for one piece; None: no model."""

    def __init__(self, *, user_id: str, obedience, meaning: Callable[[str, str], str | None] | None = None) -> None:
        self._user = user_id
        self._obedience = obedience
        self._meaning = meaning
        self._open: dict[str, tuple[str, tuple[str, ...], datetime]] = {}     # card -> (add | remove, pieces, when); only the last one answers a typed yes
        self._last: str | None = None
        self._asked: dict[tuple[str, str], datetime] = {}

    # ------------------------------------------------------------------ the question

    def notice(self, user_id: str, text: str, now: datetime, *, sure: tuple[str, ...] = ()) -> OutgoingMessage | None:
        """The question that goes below the reply; None when the message says nothing new about their gear. `sure`: pieces code has already read as theirs."""
        if user_id != self._user or not isinstance(text, str) or len(text) > 1500:
            return None
        self._last = None
        owned = self._obedience.owned_gear()
        add, gone = [], []
        pieces = mentioned(text)
        if not sure and _a_list(text, pieces):
            # Live, 2026-12-20: asked for "the gear you own", a new wearer sent a bare list ("Ropes, tape, cuffs, handcuffs, ball gags, ...");
            # with no verb the model read none of it as theirs. A list of several pieces is what they have; they still confirm with a yes.
            sure = tuple(dict.fromkeys(p for p, _w in pieces))
        pieces += [(p, ROLE[p]) for p in sure if p not in {q for q, _w in pieces}]
        for piece, word in (pieces if sure else pieces[:MOST]):          # pieces code is sure of need no model call
            if piece in GYM and not self._obedience.generic_names:
                continue                                                  # the owner's gym has its own plan
            if piece in owned or self._same_kind(piece, word, owned, text):
                if piece in owned and _MAYBE_GONE.search(_folded(text)) is not None and self._fresh("remove", piece, now) and self._read(word, text) == "GONE":
                    gone.append(piece)
            elif self._fresh("add", piece, now) and (piece in sure or self._read(word, text) == "OWNS"):
                add.append(piece)
        if add:
            names = [_article(self._name(p)) for p in add]
            return self._ask("add", add, f"Do you want me to add {_listed(names)} to your gear?", now)
        if gone:
            return self._ask("remove", gone, f"Do you want me to take {_listed([f'the {self._name(p)}' for p in gone])} off your gear?", now)
        return None

    def _same_kind(self, piece: str, word: str, owned: frozenset, text: str) -> bool:
        """"My plug" is the one they own already, unless they talk about another one."""
        for kind, bare in ((PLUGS, {"plug", "plugs", "butt plug", "butt plugs", "buttplug", "buttplugs", "anal plug", "anal plugs", "vibrating plug", "anal vibrator", "glass plug"}),
                           (DILDOS, {"dildo", "dildos"}), (CUFFS, {"handcuffs", "leather cuffs", "fluffy cuffs", "bondage cuffs"})):
            if piece in kind and word in bare and kind & owned:
                return _ANOTHER.search(_folded(text)) is None
        return piece == "collar" and "bondage_harness" in owned and _ANOTHER.search(_folded(text)) is None and re.search(r"\bharness\b", _folded(text)) is not None

    def _fresh(self, verb: str, piece: str, now: datetime) -> bool:
        last = self._asked.get((verb, piece))
        return last is None or now - last >= ASK_AGAIN

    def _read(self, word: str, text: str) -> str | None:
        if self._meaning is not None:
            try:
                return read_answer(self._meaning(word, text))
            except Exception:
                log_fallback(logger, "What a message says about a piece of gear could not be read by the model; only plain wordings count.")
        return "OWNS" if owns_in_plain_words(text, word) else None

    def _name(self, piece: str) -> str:
        return re.sub(r"\s*\(.*?\)", "", self._obedience.gear_name(piece) if piece in self._obedience.owned_gear() else (ROLE if self._obedience.generic_names else GEAR)[piece])

    def _ask(self, verb: str, pieces: list[str], question: str, now: datetime) -> OutgoingMessage:
        card = str(uuid4())
        self._open = {c: q for c, q in self._open.items() if now - q[2] < ASK_AGAIN}
        self._open[card], self._last = (verb, tuple(pieces), now), card
        for piece in pieces:
            self._asked[(verb, piece)] = now
        decision("obedience", "The wearer is asked whether gear they mentioned goes on or off their list.", verb=verb, gear=pieces)
        return OutgoingMessage(text=question, actions=(ActionSpec(action_id=f"wearer:gear_yes:{card}", label="Yes", style="primary"),
                                                       ActionSpec(action_id=f"wearer:gear_no:{card}", label="No")))

    # ------------------------------------------------------------------ their answer

    def answer(self, user_id: str, text: str, now: datetime) -> str | None:
        """A typed yes or no right after the question; None for any other message, which closes it (the buttons still work)."""
        if user_id != self._user:
            return None
        if self._last is None:
            # Live, 2026-12-21: "Good morning" came between the gear question and "yes add that to the gear"; the yes was lost. A yes or no
            # that names the gear still answers the newest open question.
            if "gear" not in _folded(text) or not self._open:
                return None
            self._last = max(self._open, key=lambda c: self._open[c][2])
        card, self._last = self._last, None
        question = self._open.get(card)
        if question is None or now - question[2] > OPEN_FOR:
            return None
        if says_no(text):
            return self.press(user_id=user_id, row_id=card, action="gear_no", now=now)
        return self.press(user_id=user_id, row_id=card, action="gear_yes", now=now) if says_yes(text) else None

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        if user_id != self._user or action not in ("gear_yes", "gear_no"):
            return "That isn't one of the options."
        question = self._open.pop(row_id, None)
        if self._last == row_id:
            self._last = None
        if question is None:
            return "That question is closed. Just tell me again."
        verb, pieces, _at = question
        if action == "gear_no":
            return "Then your gear stays as it is."
        if verb == "remove":                                             # the same rule as `gear remove <piece> broken`: what they don't have any more goes at once
            return "\n".join(self._obedience.gear_command(user_id, f"gear remove {p} dont_have", now) for p in pieces)
        for p in pieces:
            self._obedience.gear_command(user_id, f"gear add {p}", now)
        names = [self._name(p) for p in pieces]
        many = len(pieces) > 1 or names[0].endswith("s")
        if not self._obedience.generic_names and all(p in UNUSED_BY_THE_OWNER for p in pieces):
            return f"Added: {_listed(names)}. None of your tasks {'use them' if many else 'uses it'} yet."
        return f"Added: {_listed(names)}. Tasks can use {'them' if many else 'it'} from now on."


# D152: generic pieces of the catalogue for other wearers; the owner's own tasks never use them.
UNUSED_BY_THE_OWNER = frozenset({"wand", "clothespins", "straps", "handcuffs", "sleeve", "pup_hood", "butt_plug", "dildo"})
