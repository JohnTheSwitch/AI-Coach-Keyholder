"""
custom_tasks/training_interview.py

D170 (owner, 2026-12-10: "Yes, ask him for his equipment and then do a training plan from it"): before a training plan is written for another wearer, the bot asks them
what it needs: their equipment, their days, what they do now, what they want, and anything that hurts. They answer in ordinary words, at once or bit by bit; the
answers are kept as they wrote them, for who writes the plan (`tenants limits` shows them), and the keyholder is told that they came.

Asked once by itself to a wearer who loves or likes exercise and owns gym equipment, and to anyone who asks for workouts while they have no plan. Nothing is ever missed
here: no answer and a "no" cost nothing. Health first: a message that is only about something that hurts is never taken as an answer.

Only writer of `training_interviews` (migration 124).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import datetime, timedelta

from application.models import ActionSpec, OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.pass_errors import log_fallback
from infrastructure.text import plain_text
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso
from notifications.queue import enqueue_in_transaction

__all__ = ["TrainingInterview", "PROMPT", "topics_in", "get_training_answers", "OPEN_FOR"]

logger = logging.getLogger("ai_coach_keyholder.custom_tasks.training_interview")

OPEN_FOR = timedelta(days=14)
MAX_ANSWERS = 6000
CHANGE_WITHIN = timedelta(hours=3)

_TOPICS: dict[str, tuple[str, re.Pattern]] = {
    "equipment": ("what equipment you have, and how heavy your weights are", re.compile(
        r"\b(?:treadmill|rower|rowing machine|dumbbells?|barbells?|kettlebells?|weights?|bands?|bench|rack|pull ?-?up bar|chin ?-?up bar|cables?|machines?|bike|elliptical|mat|rings|"
        r"med(?:icine)? ball|equipment|gym|\d+ ?(?:lbs?|pounds?|kg|kilos?))\b")),
    "time": ("which days suit you, and how long a session may be", re.compile(
        r"\b(?:mon|tues?|wed(?:nes)?|thurs?|fri|sat(?:ur)?|sun)(?:day)?s?\b|\b(?:week(?:day|end)s?|(?:times|days|x) (?:a|per) week|every (?:other )?day|daily|minutes?|mins?|half an hour|an hour|hours?|"
        r"(?<!good )mornings?|(?<!good )evenings?|lunch)\b")),
    "now": ("what exercise you do now, and how often", re.compile(
        r"\b(?:currently|right now|at the moment|usually|normally|used to|these days|beginner|new to|never (?:really )?(?:trained|lifted|worked)|experienced?|for years|years ago|not much|nothing|"
        r"i (?:run|walk|row|lift|train|exercise|work out|jog|swim|cycle|do)\b)")),
    "goal": ("what you want from it: strength, muscle, stamina, weight, or simply feeling good", re.compile(
        r"\b(?:strong(?:er)?|strength|muscles?|tone[d]?|stamina|endurance|cardio|lose|losing|weight loss|fit(?:ter|ness)?|shape|lean(?:er)?|health(?:y|ier)?|feel(?:ing)? (?:good|better)|goals?|energy|"
        r"flexib\w+|look(?:ing)? (?:good|better))\b")),
    "body": ("anything that hurts, an old injury, or something your doctor told you to avoid", re.compile(
        r"\b(?:knees?|back|shoulders?|elbows?|wrists?|hips?|ankles?|neck|injur\w+|hurts?|pain\w*|aches?|sore|doctor|surgery|blood pressure|asthma|heart|arthritis|healthy|no (?:issues|problems|limitations))\b")),
}

PROMPT = """An app asked somebody these questions, to write a training plan for them: which exercise equipment do you have; which days and how long can you train; what \
exercise do you do now; what do you want from it; does anything hurt or did a doctor tell you to avoid something?
You read ONE later message by that person. Answer with exactly one word:

ANSWER - the message, or a part of it, answers one or more of these questions
OTHER - it is about something else: small talk, a report about their day, a question, a request, a complaint about pain right now"""

_NO_PLAN = re.compile(r"(?:no|i don't want|i do not want|i'd rather not have|please don't write)(?: me)? (?:a |any |the )?(?:training plan|workouts?|training)(?:[\s,.!]*(?:please|sir|miss|mistress|coach|thanks|thank you))*[\s.!]*")
DECLINED = "Then there's no training plan, and that never counts against you. If you change your mind, say \"I want workouts\"."


def _folded(text: str) -> str:
    return " ".join(plain_text(text).split())


def topics_in(text: str) -> list[str]:
    folded = _folded(text)
    return [t for t, (_label, pattern) in _TOPICS.items() if pattern.search(folded) is not None]


def get_training_answers(core: CoreDatabase, user_id: str) -> dict | None:
    """Read-only: {"asked_at", "answers", "answered_at", "declined_at", "change_asked_at"}, or None when they were never asked."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT asked_at, answers, answered_at, declined_at, change_asked_at FROM training_interviews WHERE user_id = ?", (user_id,))
    return dict(row) if row is not None else None


_SAYS_NOTHING = frozenset(("a an the this that it its i i'd i'm we you he my your our me is are be was looks look sounds seems good great fine ok okay nice perfect very really so but except however and or to in "
                           "of for with about on can could would should will do does don't not want like need have rather please sir miss maam ma'am thank thanks change changed changes changing "
                           "different something some things thing anything bit little few instead training plan workout workouts yes no maybe make see").split())


def says_what(text: str) -> bool:
    """D172: the message names what should be different in the plan, not only that something should."""
    return len([w for w in re.findall(r"[a-z0-9']+", text.lower().replace("’", "'")) if w not in _SAYS_NOTHING]) >= 2


class TrainingInterview:
    """`gym()`: the names of the gym equipment on their list. `wanted()`: they love or like exercise. `has_plan()`: a plan waits for their decision or is in force.
    `meaning(text)`: the local model's answer to PROMPT; None: no model. `tell_keyholder(key, text)`."""

    def __init__(self, core: CoreDatabase, *, user_id: str, gym: Callable[[], list[str]], wanted: Callable[[], bool], has_plan: Callable[[], bool],
                 meaning: Callable[[str], str | None] | None = None, tell_keyholder: Callable[[str, str], None] | None = None) -> None:
        self._core, self._user, self._gym, self._wanted, self._has_plan = core, user_id, gym, wanted, has_plan
        self._meaning, self._tell = meaning, tell_keyholder

    # ------------------------------------------------------------------ the questions

    def questions(self) -> str:
        known = self._gym()
        have = (f"So far I know: {', '.join(known)}. What else is there, for example a bench, a pull-up bar or a mat? And how heavy are your weights?" if known else
                "What do you have at home or in your gym? And if you have weights, how heavy are they?")
        return ("I want you on a training plan, one that fits you and nobody else. For that I need to know a few things. Answer in your own words, all at once or bit by bit:\n"
                f"- Your equipment. {have}\n"
                "- Which days suit you, and how long may a session be?\n"
                "- What exercise do you do now, and how often?\n"
                "- What do you want from it: strength, muscle, stamina, weight, or simply feeling good?\n"
                "- Does anything hurt, is there an old injury, or something your doctor told you to avoid?\n"
                "Nothing starts before you've read the plan and said yes to it.")

    def start(self, now: datetime) -> str | None:
        """They asked for workouts: the questions (again), or what they are waiting for. None when they have a plan."""
        if self._has_plan():
            return None
        row = get_training_answers(self._core, self._user)
        if row is not None and row["answers"] and row["declined_at"] is None:
            return "Your training plan is being written from what you told me. I send it to you as soon as it's ready, and nothing starts before you say yes."

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT INTO training_interviews (user_id, asked_at) VALUES (?, ?) ON CONFLICT (user_id) DO UPDATE SET asked_at = excluded.asked_at, declined_at = NULL",
                       (self._user, _iso(now)))
            self._event(tx, "training_asked", now)

        apply_transition(self._core, write=write)
        return self.questions()

    def ask_tick(self, now: datetime) -> bool:
        """Once, by itself."""
        if not self._gym() or not self._wanted() or self._has_plan() or get_training_answers(self._core, self._user) is not None:
            return False
        text = self.questions()

        def write(tx: Transaction, _s: object) -> bool:
            asked = tx.execute("INSERT OR IGNORE INTO training_interviews (user_id, asked_at) VALUES (?, ?)", (self._user, _iso(now))).rowcount == 1
            if asked:
                self._event(tx, "training_asked", now)
                enqueue_in_transaction(tx, user_id=self._user, kind="custom_tasks", dedupe_key="training:interview", text=text, now=now,
                                       actions=(ActionSpec(action_id="wearer:training_no:interview", label="I don't want a training plan"),))
            return asked

        asked = bool(apply_transition(self._core, write=write))
        if asked:
            decision("training", "The wearer is asked what their training plan needs to know.")
        return asked

    # ------------------------------------------------------------------ their answers

    def answer(self, user_id: str, text: str, now: datetime) -> str | None:
        """The reply to a message that answers the questions; None for any other message."""
        if user_id != self._user or not isinstance(text, str) or len(text) > 3000:
            return None
        row = get_training_answers(self._core, self._user)
        if row is None or row["declined_at"] is not None or self._has_plan():
            return None
        if row["change_asked_at"] is not None and now - parse_iso(row["change_asked_at"]) <= CHANGE_WITHIN and len(text.split()) >= 2:
            return self._change(row, text, now)
        if now - parse_iso(row["asked_at"]) > OPEN_FOR:
            return None
        if _NO_PLAN.fullmatch(_folded(text)) is not None:
            return self.decline(now)
        found = topics_in(text)
        if not found or found == ["body"] or not self._is_answer(text, found):
            return None
        first, kept = not row["answers"], f"{row['answers']}\n{text.strip()}".strip()[:MAX_ANSWERS]

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE training_interviews SET answers = ?, answered_at = ? WHERE user_id = ?", (kept, _iso(now), self._user))
            self._event(tx, "training_answered", now, topics=found)

        apply_transition(self._core, write=write)
        missing = [label for topic, (label, _p) in _TOPICS.items() if topic not in topics_in(kept)]
        decision("training", "The wearer answered questions for their training plan.", topics=found, missing=len(missing))
        if first or not missing:
            self._say(f"training:answers:{'all' if not missing else 'some'}",
                      "They answered the questions for their training plan" + ("" if not missing else ", but not all of them yet") + ". Claude can read the answers and write the plan.")
        if missing:
            return ("Noted, thank you. What I'd still like to know, if you haven't told me yet:\n" + "\n".join(f"- {m}" for m in missing)) if first or len(missing) <= 2 else "Noted, thank you."
        return ("That's everything I need. Your plan gets written from it, and I send it to you to read. Nothing starts before you say yes." if first or topics_in(row["answers"]) != list(_TOPICS) else
                "Noted, I've added it.")

    def want_change(self, now: datetime) -> str:
        """D172: they read the plan and want something different; their next words say what."""
        self._open_for_change(now)
        return "Tell me what should be different: other days, shorter or longer, easier or harder, an exercise you don't like. In your own words."

    def change_in_words(self, text: str, now: datetime) -> str:
        """D172: "The plan looks good but can we skip Saturdays?": they said what already, so nothing is asked again."""
        if not says_what(text):
            return self.want_change(now)
        self._open_for_change(now)
        return self._change(get_training_answers(self._core, self._user), text, now)

    def _open_for_change(self, now: datetime) -> None:
        def write(tx: Transaction, _s: object) -> None:
            tx.execute("INSERT INTO training_interviews (user_id, asked_at, change_asked_at) VALUES (?, ?, ?) ON CONFLICT (user_id) DO UPDATE SET asked_at = excluded.asked_at, "
                       "change_asked_at = excluded.change_asked_at, declined_at = NULL", (self._user, _iso(now), _iso(now)))
            self._event(tx, "training_change_wanted", now)

        apply_transition(self._core, write=write)

    def _change(self, row: dict, text: str, now: datetime) -> str:
        kept = f"{row['answers']}\nWants changed: {text.strip()}".strip()[-MAX_ANSWERS:]

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE training_interviews SET answers = ?, answered_at = ?, change_asked_at = NULL WHERE user_id = ?", (kept, _iso(now), self._user))
            self._event(tx, "training_answered", now, topics=["change"])

        apply_transition(self._core, write=write)
        decision("training", "The wearer said what should be different in their training plan.")
        self._say(f"training:change:{_iso(now)}", "They want something changed in their training plan. Claude can read what and write it again.")
        return "Noted. I have it changed and send you the new plan. Nothing starts before you say yes to it."

    def _is_answer(self, text: str, found: list[str]) -> bool:
        if self._meaning is not None:
            try:
                said = (self._meaning(text) or "").upper()
                return "ANSWER" in said and "OTHER" not in said
            except Exception:
                log_fallback(logger, "Whether a message answers the training questions could not be read; only a message with two topics counts.")
        return len(found) >= 2 and "?" not in text

    def decline(self, now: datetime) -> str:
        def write(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE training_interviews SET declined_at = ? WHERE user_id = ?", (_iso(now), self._user))
            self._event(tx, "training_declined", now)

        apply_transition(self._core, write=write)
        decision("training", "The wearer wants no training plan.")
        return DECLINED

    def _event(self, tx: Transaction, verb: str, now: datetime, **payload) -> None:
        write_event(tx, DomainEvent(event_type=f"custom_tasks.{verb}", source_module="custom_tasks", occurred_at=now, payload={"user_id": self._user, **payload}))

    def _say(self, key: str, text: str) -> None:
        if self._tell is None:
            return
        try:
            self._tell(key, text)
        except Exception:
            logger.exception("The keyholder could not be told about the answers for a training plan.")
