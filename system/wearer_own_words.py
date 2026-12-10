"""
system/wearer_own_words.py

D160 (live, 2026-12-10): saves what another wearer says about themselves in ordinary sentences (system/wearer_words.py reads it) through the
modules that own it, answers who sets the tasks, and once makes good what an older version missed. The reply shows exactly what was saved, so a
wrong reading is visible and corrected with `gear`, `kinks` or `limits`.

Consent: a limit or a lower wish always counts at once; a sentence never raises a limit (that needs `kinks like ...`).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from infrastructure.decision_log import decision
from kinks.catalogue import AREAS
from system.wearer_words import asks_who_sets_tasks, gear_from_words, kinks_from_prose

logger = logging.getLogger("ai_coach_keyholder.system.wearer_own_words")

__all__ = ["OwnWords", "FIXED_AT"]

# Messages before this moment were still answered by the version that missed them.
FIXED_AT = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
LOOK_BACK = timedelta(days=7)
_LEVEL_WORDS = {"love": "Love", "like": "Like", "maybe": "Only with care", "limit": "Never"}


class OwnWords:
    def __init__(self, *, user_id: str, obedience, kinks, custom, features) -> None:
        """`obedience` may be None (no tasks possible): then no gear is taken."""
        self.user_id = user_id
        self.photos = lambda: True               # D162: False when their tasks need no photo
        self.alone = None                        # D161: `()` -> (hours or None) they are alone today, for the model; None when never said
        self._obedience, self._kinks, self._custom, self._features = obedience, kinks, custom, features

    def attach(self, obedience) -> None:
        self._obedience = obedience

    def is_gear_list(self, user_id: str, text: str) -> bool:
        return user_id == self.user_id and gear_from_words(text) is not None

    def command(self, user_id: str, text: str, now: datetime) -> str | None:
        """The answer when the message was about their gear, their kinks or who sets the tasks; None for any other message."""
        if user_id != self.user_id:
            return None
        parts = [p for p in (self.take_gear(text, now), self.take_kinks(text, now)) if p]
        if parts:
            return "\n\n".join([*parts, *([self.about_tasks()] if self._tasks_off() else [])])
        return self.about_tasks() if asks_who_sets_tasks(text) else None

    # ------------------------------------------------------------------ gear and kinks

    def take_gear(self, text: str, now: datetime) -> str | None:
        read = gear_from_words(text) if self._obedience is not None else None
        if read is None:
            return None
        pieces, unknown = read
        for piece, label in pieces:
            self._obedience.set_gear(piece, 1, now, label=label)
        names = [label or self._obedience.gear_name(piece) for piece, label in pieces]
        out = f"Your gear is saved: {', '.join(names)}."
        if unknown:
            out += f" I don't know \"{', '.join(unknown)}\", so no task will use it."
        return out + " `gear` shows the list; `gear remove <piece>` takes one off."

    def take_kinks(self, text: str, now: datetime) -> str | None:
        if self._kinks is None or self._custom is None:
            return None
        read = kinks_from_prose(text)
        if read is None:
            return None
        kept_limits = self._kinks.rate(read.levels, now)
        lost = [w for w in read.hard if not self._custom.add_hard_limit(w, now)]
        noted = [w for w in read.notes if self._custom.add_like(w, now)]
        lines, saved = ["Saved, from your own words:"], self._kinks.levels()
        for level in ("love", "like", "maybe", "limit"):
            names = [AREAS[a][0] for a in read.levels if saved.get(a) == level and a not in kept_limits]     # what is stored, not what was read
            if names:
                lines.append(f"- {_LEVEL_WORDS[level]}: {', '.join(names)}.")
        hard = [w for w in read.hard if w not in lost]
        if hard:
            lines.append(f"- Hard limit: {'; '.join(hard)}.")
        if noted:
            lines.append(f"- Noted for your tasks: {'; '.join(noted)}.")
        if kept_limits:
            lines.append(f"- Still a limit, because you set it as one: {', '.join(AREAS[a][0] for a in kept_limits)}. Only `kinks like ...` changes that.")
        if lost:
            lines.append(f"- There was no room for this limit, so it is NOT saved: {'; '.join(lost)}. Send it with `limits hard ...`.")
        decision("settings", "The wearer's kinks were read from their own sentences.", levels=read.levels, hard=len(hard), notes=len(noted))
        return "\n".join(lines) + "\nIf I read something wrong, `kinks` and `limits` show and change it."

    # ------------------------------------------------------------------ the tasks

    def _tasks_off(self) -> bool:
        return self._features is not None and self._obedience is not None and not self._features.is_on(self.user_id, "erotic_tasks")

    def about_tasks(self) -> str:
        said = ("Tasks come from me. You never have to add any to your lock; ones you add there do no harm, but I don't use them.")
        if self._features is None or self._obedience is None:
            return said
        if not self._tasks_off():
            when = "while you're alone" if self.alone is not None and self.alone() is not None else "in your free time"
            return f"{said} I give you one a day {when}. {self._how_it_ends()}"
        why = self._features.why_unavailable(self.user_id, "erotic_tasks")
        if why:
            return f"{said} {why}"
        return (f"{said} They're still switched off: say `erotic tasks on` and I give you one a day, from what you love or like and the gear you own. "
                f"{self._how_it_ends()}")

    def _how_it_ends(self) -> str:
        if self.photos():
            return "It shows up in Chaster, and you finish it with a photo that Chaster's community votes on."
        return "It shows up in Chaster. No photo is needed: you tell me when it's done, and I take your word for it."

    # ------------------------------------------------------------------ for the conversation (read-only)

    def facts(self) -> dict | None:
        """What they told the system about themselves and who gives the tasks, for the model's context; None while nothing is known."""
        if self._kinks is None or self._custom is None:
            return None
        levels, limits = self._kinks.levels(), self._custom.limits()
        by = {level: [AREAS[a][0] for a in AREAS if levels.get(a) == level] for level in _LEVEL_WORDS}
        gear = [self._obedience.gear_name(g) for g in sorted(self._obedience.owned_gear())] if self._obedience is not None else []
        return {"loves": by["love"], "likes": by["like"], "care": by["maybe"], "never": by["limit"], "hard": limits["hard"], "soft": limits["soft"],
                "words": limits["likes"], "gear": gear, "tasks_on": self._obedience is not None and not self._tasks_off(),
                "alone": self.alone() if self.alone is not None else None, "photos": self.photos()}

    def read_again(self, texts: list[str], now: datetime) -> list[str]:
        """D163, once: only areas that were never rated, from everything they wrote; a rating they already have is not touched. One line per finding."""
        if self._kinks is None:
            return []
        before = self._kinks.levels()
        for text in texts:
            self._kinks.rate_new(text, now)
            read = kinks_from_prose(text)
            if read is not None:
                self._kinks.rate({a: level for a, level in read.levels.items() if a not in before}, now)
        levels = self._kinks.levels()
        new = [a for a in AREAS if a in levels and a not in before]
        if not new:
            return []
        line = f"- New in your profile: {', '.join(f'{AREAS[a][0]} ({levels[a]})' for a in new)}."
        return [line + (" Nudity means at home, alone and with the curtains closed, never anything public." if "nudity" in new and levels["nudity"] != "limit" else "")]

    def never_again(self, key: str, now: datetime) -> str | None:
        """D164: their catalogue task is rejected for good; None when it is none."""
        return self._kinks.reject(key, now) if self._kinks is not None else None

    def what_fits(self) -> list[str]:
        """D163: how many tasks fit them now, how to strike one, and what they love that waits for gear."""
        if self._kinks is None:
            return []
        out = [f"- {len(self._kinks.fitting())} tasks fit you now. `kink tasks` lists them, and `kink reject <number>` removes one for good."]
        for area, groups in self._kinks.wanting_gear().items():
            names = " or ".join(g.replace("_", " ") for g in groups if g not in ("clips",))
            out.append(f"- You love {AREAS[area][0]}, but I know of no {names}. If you have some, say `gear add {groups[-1].replace('_', ' ')}`.")
        return out

    # ------------------------------------------------------------------ once: what was missed before

    def recover(self, messages: list[tuple[datetime, str]], now: datetime) -> str | None:
        """`messages`: what they wrote before FIXED_AT. Saves it and gives the text that tells them; None when nothing was missed."""
        gear = [self.take_gear(text, now) for _at, text in messages]
        kinks = [self.take_kinks(text, now) for _at, text in messages]
        parts = [p for p in (*gear, *kinks) if p]
        asked = any(asks_who_sets_tasks(text) for _at, text in messages)
        if not parts and not asked:
            return None
        head = "I missed some of what you told me earlier and gave you a wrong answer. That was my mistake, not yours; you don't have to send anything again."
        return "\n\n".join([head, *parts, self.about_tasks()])
