"""
system/release_status.py

"What is holding my release?" answered from facts (owner, 2026-11-16, Proposal A). At 16:04 that day the model, asked "what is holding my
lock" and "am I under supervision?", invented reasons. A whole question of that kind is now answered here, before any model, from the
release engine's own hard vetoes, the token balance and the supervision state:

- each hold that is on, in plain words, with what ends it (supervision: about when, if every check-in is answered; a rough guide, never a
  promise and never a score);
- whether a token is ready, and on the owner's install the day the next one that pays for the release is expected (D181).

Read-only: it changes nothing and never acts on a lock. Composition layer only (no state of its own).
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta
from typing import Callable

from application.models import OutgoingMessage
from infrastructure.text import plain_text
from protocol.service import mentions_safety
from system.release_token_forecast import day_words
from trust_manager.checkin_scoring import SUPERVISION_PHOTO_WEIGHT
from infrastructure.pass_errors import log_fallback

logger = logging.getLogger("ai_coach_keyholder.release_status")

__all__ = ["ReleaseStatus", "is_release_question", "asks_what_a_miss_costs", "asks_to_open_it_himself", "NOT_YOURSELF", "ANSWER_HOURS"]

# Local hours at which the estimate assumes an answered check-in (three in Supervision Mode plus the morning report).
ANSWER_HOURS = (time(10, 0), time(13, 0), time(16, 0), time(19, 0))
_DAYS_AHEAD = 14
PHOTO_HOUR = time(16, 0)          # one supervision photo check-in a day (owner, 2026-12-06), at a typical time

# Live, 2026-11-16 19:32: "When will I get unlocked?" and "Ok, why am I still locked?" were missed (no "get unlocked", a leading "Ok,").
_FILLER = re.compile(r"^((ok|okay|so|and|but|hey|well|mistress|please|then|alright|um|hmm)\b[\s,.!?]*)+")
_QUESTION = re.compile(
    r"(what(s| is) (holding|keeping|blocking|stopping) (me|my|the) (release|lock|unlock|from being (released|unlocked))( back)?"
    r"|why (am i|i am|arent i|am i not) (not )?(unlocked|released|still locked|locked)( still)?( yet)?"
    r"|why (cant|can not|cannot|dont|do not) i (get|have|be) (a |my )?(release|released|unlocked)( yet)?"
    r"|when (will|can|do|am) (you|i) (unlock me|release me|let me out|be (unlocked|released)|get(ting)? (a |my )?(next |new )?(release|released|unlocked|out)|have (a |my )(next )?release)( again)?( please)?"
    # D316, live 2026-12-29: "When will I get my next release?" reached the model, which said only "You'll know when it's time."
    r"|when(s| is| will)( be)? (my|the) (next |new )?(release|unlock)( be| come| coming)?( please)?"
    # D179, live 2026-12-11: "When will I get to cum" reached the model, which answered "You'll know when the time is right."
    r"|when (will|can|do|am|may) i (finally |ever )?((get|going|allowed|be allowed) to )?(finally )?(cum|come|orgasm|have an orgasm|get an orgasm)( again)?( please)?"
    r"|(will|can) i (get|be) (unlocked|released)( soon| today| tomorrow)?"
    r"|am i (under|in) supervision( mode)?|is supervision (on|active)|when (does|will) (the )?supervision end"
    r"|co (mi )?(drzi|blokuje) (uvolneni|odemceni)|kdy (me )?(odemknes|pustis)|jsem pod dohledem)"
)
_HIMSELF = re.compile(r"(does (that|this|it) mean (that )?)?(i (can|may|could|am allowed to)|(can|may|could) i|am i allowed to) (just )?(unlock|release|free|let) (myself|me)( out)?"
                      r"( (myself|on my own))?( (whenever|any ?time|when|if) (i (want|like|feel like it)( to)?)?)?( then| now)?")
NOT_LOCKED = ("You aren't locked, so there's no release to wait for, and nothing counts toward a token right now. What you've earned so far stays yours.")
NOT_YOURSELF = ("No. I decide that, not you. Your lock opens with a release you've earned, or when you ask me for a hygiene opening or an exemption. "
                "A health need or an emergency always comes first, and Chaster's own emergency unlock always works.")
_EDGES = re.compile(r"^[\s,.!?]+|[\s,.!?]+$")
# Live, 2026-12-21: "How does the release date move if I skop today's workout?" reached the model: "You don't get to decide that." He may know
# everything about his tokens (owner, 2026-12-13), so the cost of a missed task is said from the forecast.
_SKIP = re.compile(r"\b(skip|skop|miss|dont do|do not do|not do|dont finish|blow off|bail on)\b")
_WHAT = re.compile(r"\b(workout|training|session|leg day|upper|lower|exercise|task|lines|check[ -]?ins?)\b")
_EFFECT = re.compile(r"\b(release|token|date|day|move|moves|cost|costs|happen|happens|consequence|consequences|penalty|punish\w*)\b")


def is_release_question(message: str) -> bool:
    return isinstance(message, str) and len(message) <= 120 and _QUESTION.fullmatch(_bare(message)) is not None


def _bare(message: str) -> str:
    text = re.sub(r"\s+", " ", _EDGES.sub("", plain_text(message).replace("'", "").replace("’", "")))
    return _EDGES.sub("", _FILLER.sub("", text))


def asks_what_a_miss_costs(message: str) -> str | None:
    """"training", "task" or "check-in" when the message asks what skipping one does to the release; None otherwise."""
    if not isinstance(message, str) or len(message) > 200:
        return None
    text = _bare(message).lower()
    what = _WHAT.search(text)
    if _SKIP.search(text) is None or what is None or _EFFECT.search(text) is None:
        return None
    word = what.group(1)
    return "check-in" if word.startswith("check") else "task" if word in ("task", "lines") else "training"


def asks_to_open_it_himself(message: str) -> bool:
    """D179: "Does that mean I can unlock myself whenever I want to?", the whole message or its last sentence."""
    if not isinstance(message, str) or len(message) > 200 or mentions_safety(message):
        return False
    return any(_HIMSELF.fullmatch(_bare(part)) is not None for part in (message, re.split(r"(?<=[.!?])\s+", message.strip())[-1]))


class ReleaseStatus:
    def __init__(self, *, user_id: str, holds: Callable[[], tuple[list[str], int]], supervision_domains: Callable[[], list[str]],
                 supervision_end: Callable[[str, datetime, list[datetime]], datetime | None], window_config,
                 photo_mode: Callable[[], bool] = lambda: False, opens_weekend: Callable[[], bool] = lambda: False,
                 token_day: Callable[[], date | None] = lambda: None,
                 token_day_if_missed: Callable[[bool], tuple[date | None, date | None]] | None = None,
                 token_waits_for: Callable[[], str | None] = lambda: None,
                 resting: Callable[[datetime], bool] = lambda now: False,
                 unlocked: Callable[[datetime], bool] = lambda now: False) -> None:
        self._unlocked = unlocked                                            # D316: no lock runs, so no day builds a token and no day can be named
        self._resting = resting                                              # D292: on a health break lines hold nothing and nothing is earned first
        self._waits_for = token_waits_for                                    # D273: the workouts the next token still needs
        self._if_missed = token_day_if_missed
        self._user = user_id
        self._token_day = token_day                                          # D181: DailyEvaluationTask.get_expected_release_token_day, the owner's own install
        self._opens_weekend = opens_weekend                                  # D169: their free weekend release, which they may open themselves
        # Owner, 2026-12-06: with photo check-ins on, supervision asks one photo a day (+0.04) instead of text check-ins.
        self._photo_mode = photo_mode
        self._holds = holds
        self._domains = supervision_domains
        self._end = supervision_end
        self._cfg = window_config

    def answer(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        if user_id == self._user and asks_to_open_it_himself(text):
            return OutgoingMessage(text=NOT_YOURSELF + (" The one you may open yourself is your free weekend release." if self._opens_weekend() else ""))
        if user_id == self._user and self._if_missed is not None and (what := asks_what_a_miss_costs(text)) is not None:
            said = self._miss_answer(what)
            if said is not None:
                return OutgoingMessage(text=said)
        if user_id != self._user or not is_release_question(text):
            return None
        if self._unlocked(now):
            return OutgoingMessage(text=NOT_LOCKED)
        held, tokens = self._holds()
        lines: list[str] = []
        if "supervision_active" in held:
            lines.append("- **Supervision:** your recent check-in record is still too weak. " + self._supervision_line(now))
        if "penalty_window_active" in held:
            lines.append("- **A penalty window** is running. It ends on its own when its time is up.")
        if "release_debt" in held:
            lines.append("- **Lines you owe:** write them first; then they stop holding it.")
        token = ("You have a token ready." if tokens == 1 else f"You have {tokens} tokens ready." if tokens > 1
                 # owner, 2026-11-29: a partner release may be an advance; the next tokens pay it back first
                 else "You owe a token: the next one you earn pays it back first." if tokens < 0
                 else "You don't have a token yet; it builds with clean days.") + (self._when_it_comes() + self._what_it_needs() if tokens < 1 else "")
        resting = self._resting(now)
        if resting:
            token += " Lines you owe don't hold it during your health break; they wait until it's over."
        if not lines:
            body = ("Nothing holds your release right now. " + token +
                    (" You still earn it on the day: the day's training or your release lines first." if tokens and not resting else ""))
            return OutgoingMessage(text=body)
        return OutgoingMessage(text="What holds your release right now:\n" + "\n".join(lines) + "\n\n" + token)

    def _miss_answer(self, what: str) -> str | None:
        training = what == "training"
        try:
            before, after = self._if_missed(training)
        except Exception:
            logger.exception("What a missed task would cost could not be read; the question goes on as usual.")
            return None
        if before is None:
            return None
        thing = "a full workout" if training else "a task" if what == "task" else "a check-in"
        cost = ("that day earns nothing toward your token, and the missed workout takes one clean day's progress off on top" if training
                else "that day earns nothing toward your token")
        moved = f"from **{day_words(before)}** to **{day_words(after)}**" if after is not None else f"from **{day_words(before)}** to beyond a year"
        lines = " It also brings lines, and lines you owe hold your release until they're written." if what != "check-in" else ""
        lines += self._what_it_needs()
        return (f"Skipping {thing} without an explanation makes it a confirmed miss: {cost}. Your release token would move {moved}.{lines} "
                "If you have plans, tell me and it moves at no cost; if you're unwell, ask for an exemption: health always comes first.")

    def _what_it_needs(self) -> str:
        try:
            needs = self._waits_for()
        except Exception:
            logger.exception("What the next token needs could not be read; the answer leaves it out.")
            return ""
        return f" It also needs **{needs}** first; your points wait until then." if needs else ""

    def _when_it_comes(self) -> str:
        """Only the day of the token, never the hour of the release."""
        try:
            day = self._token_day()
        except Exception:
            logger.exception("The expected day of the release token could not be read; the answer leaves it out.")
            return ""
        return "" if day is None else (f" If every day stays clean, the one that pays for your release comes on **{day_words(day)}**; a bad day moves it back. "
                                       "The hour I open your lock stays my secret.")

    def _supervision_line(self, now: datetime) -> str:
        try:
            photos = self._photos()
            extra = {"good_weight": SUPERVISION_PHOTO_WEIGHT} if photos else {}
            ends = [e for e in (self._end(d, now, self._future(now, photos), **extra) for d in self._domains()) if e is not None]
        except Exception:
            logger.exception("The supervision estimate could not be read; the answer leaves it out.")
            ends = []
        if len(ends) != len(self._domains()) or not ends:
            return "It ends once most of your recent check-ins are answered; every miss pushes it back."
        when = self._cfg.local(max(ends))
        return (f"If you answer every {'photo check-in' if photos else 'check-in'}, it should end about **{when.strftime('%A')} {self._part(when)}** "
                f"({when.strftime('%d %b').lstrip('0')}). Every miss pushes it back.")

    def _photos(self) -> bool:
        try:
            return bool(self._photo_mode())
        except Exception:
            log_fallback(logger, "Whether check-ins need a photo could not be read; the answer speaks of plain check-ins.")
            return False

    def _future(self, now: datetime, photos: bool = False) -> list[datetime]:
        today = self._cfg.local(now).date()
        if photos:
            return [self._cfg.to_utc(today + timedelta(days=k), PHOTO_HOUR) for k in range(_DAYS_AHEAD)]
        return [self._cfg.to_utc(today + timedelta(days=k), t) for k in range(_DAYS_AHEAD) for t in ANSWER_HOURS]

    @staticmethod
    def _part(local: datetime) -> str:
        return "morning" if local.hour < 12 else "afternoon" if local.hour < 17 else "evening" if local.hour < 23 else "night"
