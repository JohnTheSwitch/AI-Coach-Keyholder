"""
kinks/service.py

D152 (owner, 2026-12-09: "I want the system to be highly adaptable to different people's kinks"; he chose "Kink profile + catalogue"):
another wearer rates each kink area (kinks/catalogue.py AREAS) love / like / maybe / limit, and their daily erotic task is drawn from the
shared catalogue: only areas they love or like, only tasks their gear allows, never one they rejected. The tasks the owner writes for them
(custom_tasks/) stay beside it.

    kinks                              their profile, and how to set it
    kinks love bondage discipline      set areas (love | like | maybe | limit)
    kink tasks                         the catalogue tasks that fit them now, numbered, and the ones they rejected
    kink reject 12 / kink allow 12     never that task again / give it back

Consent goes first: a limit, a lower rating and a rejection apply at once, also while locked (unlike a switch-off, which waits 24 hours;
features/), because withdrawing consent is never delayed. An unrated area gives no tasks.

The only writer of `kink_profile` and `kink_task_rejections` (migration 119). Events: `kinks.profile_changed`, `kinks.task_rejected`,
`kinks.task_allowed`. Not wired for the owner: his own catalogue (obedience/) is his.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Callable

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from kinks.catalogue import AREAS, BY_KEY, CATALOGUE, GROUPS, KinkTask

logger = logging.getLogger("ai_coach_keyholder.kinks")

__all__ = ["KinkProfile", "LEVELS", "ASK_TEXT", "get_kink_profile"]

LEVELS = ("love", "like", "maybe", "limit")
GIVES_TASKS = ("love", "like")
_WORDS = {words: area for area, (words, _about) in AREAS.items()}
_NUMBER = {t.key: i + 1 for i, t in enumerate(CATALOGUE)}
_CLAUSE = re.compile(r"(?:^|\s)`?kinks?\s+(loves?|likes?|maybe|limits?|no)[\s:]+", re.IGNORECASE)
_LEVEL = {"loves": "love", "likes": "like", "limits": "limit", "no": "limit"}
# D157 (live, 2026-12-10: such words were refused): other words for an area. Only where the area says the same thing.
_SAME = {"collars": "collar", "furry": "pet_play", "pup": "pet_play", "puppy": "pet_play", "petplay": "pet_play", "spanking": "impact",
         "spankings": "impact", "chores": "service", "rules": "discipline", "kneeling": "protocol", "vibrator": "vibration", "vibrators": "vibration",
         "plug": "anal", "plugs": "anal", "dildo": "anal", "denial": "edging", "blindfold": "sensory", "clamps": "clips", "clothespins": "clips",
         "piss": "watersports", "pee": "watersports", "workout": "exercise", "workouts": "exercise", "degradation": "humiliation",
         "exhibitionism": "nudity", "naked": "nudity", "nude": "nudity", "deepthroat": "gagging", "deepthroating": "gagging", "gag": "gagging", "gags": "gagging",
         "gag reflex": "gagging", "face fucking": "gagging", "blowjob": "oral",
         "sissy": "feminization", "ballbusting": "cbt", "role play": "roleplay", "roleplaying": "roleplay", "lines": "writing",
         "nipple": "clips", "nipples": "clips", "nipple clamps": "clips", "nipple torture": "clips"}
_DECIDE = re.compile(r"^kinks?\s+(reject|allow)\s+(\d+)$", re.IGNORECASE)

ASK_TEXT = ("Your kinks, so tasks fit you: one line per level (love, like, maybe, limit), for example\n"
            "`kinks love bondage discipline`\n`kinks limit feminization cbt`\n"
            "Areas: " + ", ".join(words for words, _a in AREAS.values()) + ".\n"
            "Only love and like give tasks; a limit is never touched. `kinks` shows your profile, `kink tasks` the tasks that fit, "
            "`kink reject <number>` removes one.")       # D247 (owner, 2026-12-20): shorter


def get_kink_profile(core: CoreDatabase, user_id: str) -> dict[str, str]:
    """Read-only: area -> level for this wearer (unrated areas are missing)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT area, level FROM kink_profile WHERE user_id = ?", (user_id,))
    return {r["area"]: r["level"] for r in rows if r["area"] in AREAS}


def _one(item: str) -> str | None:
    """The area for one named item, or None."""
    item = " ".join(item.split())
    hit = _WORDS.get(item) or (item if item in AREAS else None) or _SAME.get(item)
    if hit is None and item.endswith(" play") and item != "pet play":        # "anal play", "nipple play" (live, 2026-12-20)
        hit = _one(item[:-5])
    if hit is None and " " not in item and len(item) >= 5:                    # a typo: "disciplin" (live, 2026-12-20)
        import difflib
        close = difflib.get_close_matches(item, [*_WORDS, *_SAME], n=1, cutoff=0.85)
        hit = (_WORDS.get(close[0]) or _SAME.get(close[0])) if close else None
    return hit


def _areas_from(text: str) -> tuple[list[str], list[str]]:
    """(known areas, unknown items) from the rest of a `kinks <level> ...` line. Each comma-separated item is matched whole first ("pet play",
    "nipple play"), then word by word; an unknown item is named as it was written (live, 2026-12-20: "gagging, nipple play" came back as
    "gagging nipple play play")."""
    found: list[str] = []
    unknown: list[str] = []
    for raw in re.split(r",|;|\n", text.lower()):
        item = " ".join(w.strip(".!:`'\"()") for w in raw.replace(" and ", " ").split()).strip()
        if not item:
            continue
        whole = _one(item)
        if whole is not None:
            hits, missing = [whole], []
        else:
            hits, missing, words, i = [], [], item.split(), 0
            while i < len(words):
                pair = _one(" ".join(words[i:i + 2])) if i + 1 < len(words) else None
                if pair is not None:
                    hits.append(pair)
                    i += 2
                    continue
                single = _one(words[i])
                (hits if single is not None else missing).append(single or words[i])
                i += 1
            if missing and not hits:
                missing = [item]
        for area in hits:
            if area not in found:
                found.append(area)
        unknown.extend(m for m in missing if m not in unknown)
    return found, unknown


class KinkProfile:
    def __init__(self, core: CoreDatabase, *, user_id: str, owned: Callable[[], frozenset] = lambda: frozenset()) -> None:
        """`owned`: the wearer's gear (ObedienceTasks.owned_gear through obedience.service.effective)."""
        self._core = core
        self.user_id = user_id
        self._owned = owned
        self.shown: Callable[[str], str] = lambda text: text           # D165: a task's text as they see it (without its photo, when theirs need none)
        # D157: (words, now) -> bool, keeps a limit that is no area among the hard limits their keyholder reads (custom_tasks). Set in the wiring.
        self.keep_limit: Callable[[str, datetime], bool] | None = None

    # ------------------------------------------------------------------ reads

    def levels(self) -> dict[str, str]:
        return get_kink_profile(self._core, self.user_id)

    def rejected(self) -> set[str]:
        with self._core.transaction() as tx:
            return {r["task_key"] for r in tx.fetch_all("SELECT task_key FROM kink_task_rejections WHERE user_id = ?", (self.user_id,))}

    def fitting(self, owned: frozenset | None = None, mode: str = "alone") -> list[KinkTask]:
        """The catalogue tasks they may be given now: an area they love or like, gear for every group, not rejected, suiting `mode`."""
        levels, rejected = self.levels(), self.rejected()
        have = self._owned() if owned is None else owned
        return [t for t in CATALOGUE if all(levels.get(a) in GIVES_TASKS for a in (t.area, *t.also)) and t.key not in rejected and mode in t.modes
                and all(GROUPS[g] & have for g in t.needs)]

    def wanting_gear(self) -> dict[str, list[str]]:
        """D163: areas they love that give no task only because no piece for it is known -> the gear groups that would open it."""
        levels, fits = self.levels(), {t.area for t in self.fitting()}
        out: dict[str, list[str]] = {}
        for t in CATALOGUE:
            if levels.get(t.area) == "love" and t.area not in fits and t.needs:
                out.setdefault(t.area, []).extend(g for g in sorted(t.needs) if g not in out.get(t.area, []))
        return out

    def weight(self, task: KinkTask) -> int:
        """D163: how often a task comes compared with others: what they love most, then combinations of what they love, then what they like."""
        levels = self.levels()
        return (3 if levels.get(task.area) == "love" else 1) + sum(1 for a in task.also if levels.get(a) == "love")

    def rate_new(self, text: str, now: datetime) -> list[str]:
        """D163: from a message with `kinks <level> ...` lines they sent earlier, only the areas they have not rated at all (a word that meant no
        area then may mean one now). Returns the areas set."""
        said, new, have = " ".join((text or "").split()), [], self.levels()
        clauses = list(_CLAUSE.finditer(said))
        for i, m in enumerate(clauses):
            level = _LEVEL.get(m.group(1).lower(), m.group(1).lower())
            areas = [a for a in _areas_from(said[m.end():(clauses[i + 1].start() if i + 1 < len(clauses) else None)])[0] if a not in have]
            if areas and self._set(areas, level, now):
                new += areas
        return new

    def gear_for(self, task: KinkTask, owned: frozenset) -> frozenset:
        """The pieces of theirs a task uses (one of each group), for the daily task's `needs`."""
        return frozenset(sorted(GROUPS[g] & owned)[0] for g in task.needs if GROUPS[g] & owned)

    def not_ready(self) -> str | None:
        """None when at least one catalogue task fits them now; else why (for `erotic tasks on`)."""
        if self.fitting():
            return None
        if not self.levels():
            return "Rate the kink areas first, so your tasks fit you. Send `kinks` to see how."
        return "No catalogue task fits your profile and gear yet. Check `kinks` and `gear`."

    # ------------------------------------------------------------------ the DM

    def command(self, user_id: str, text: str, now: datetime) -> str | None:
        if user_id != self.user_id:
            return None
        said = " ".join((text or "").split())
        low = said.lower().strip(" .!")
        if low in ("kinks", "kink", "my kinks", "kink profile"):
            return self._show()
        if low in ("kink tasks", "kinks tasks"):
            return self._tasks()
        if (m := _DECIDE.match(low)) is not None:
            return self._decide(m.group(1) == "reject", int(m.group(2)), now)
        clauses = list(_CLAUSE.finditer(said))
        if clauses and clauses[0].start() == 0:
            return self._rate([(_LEVEL.get(m.group(1).lower(), m.group(1).lower()), said[m.end():(clauses[i + 1].start() if i + 1 < len(clauses) else None)])
                               for i, m in enumerate(clauses)], now)
        return None

    def _rate(self, clauses: list[tuple[str, str]], now: datetime) -> str:
        """One or several `kinks <level> ...` clauses of one message (D157: the questionnaire's own four-line example was refused when sent at
        once). What is known is set, what is not is named, and an unknown LIMIT is kept in their own words: a limit is never lost."""
        known = changed = False
        kept, unknown = [], []
        for level, words in clauses:
            areas, rest = _areas_from(words)
            known = known or bool(areas)
            if areas:
                changed = self._set(areas, level, now) or changed
            if rest:
                (kept if level == "limit" and self._keep(" ".join(rest), now) else unknown).append(" ".join(rest))
        notes = []
        if kept:
            notes.append(f"Kept as hard limits, in your own words: {', '.join(kept)}. `limits` shows them.")
        if unknown:
            notes.append(f"I don't know \"{', '.join(unknown)}\", so nothing is saved for it. Areas: {', '.join(w for w, _a in AREAS.values())}.")
        if not known:
            return "\n".join(notes) or "Name at least one area, for example `kinks like protocol`."
        return "\n".join([("Done." if changed else "That's already set."), *notes, *self._profile(), "`kinks` shows how to change it."])

    def rate(self, levels: dict[str, str], now: datetime) -> list[str]:
        """D160: areas read from the wearer's own sentences. A limit or a lower wish always counts; a love they gave before is not lowered by a
        plain "enjoy". Returns the areas left alone because they are a limit: a sentence never lifts one."""
        current, kept = self.levels(), []
        for level in LEVELS:
            areas = []
            for area, wanted in levels.items():
                if wanted != level or area not in AREAS:
                    continue
                if current.get(area) == "limit" and level != "limit":
                    kept.append(area)
                elif not (level == "like" and current.get(area) == "love"):
                    areas.append(area)
            if areas:
                self._set(areas, level, now)
        return kept

    def _keep(self, words: str, now: datetime) -> bool:
        if self.keep_limit is None:
            return False
        try:
            return bool(self.keep_limit(words, now))
        except Exception:
            logger.exception("A limit in the wearer's own words could not be kept; they are told it wasn't.")
            return False

    def _show(self) -> str:
        return "\n".join([*self._profile(), "", ASK_TEXT])

    def _profile(self) -> list[str]:
        levels = self.levels()
        lines = []
        for level in LEVELS:
            names = [AREAS[a][0] for a in AREAS if levels.get(a) == level]
            if names:
                lines.append(f"{level.capitalize()}: {', '.join(names)}.")
        unrated = [AREAS[a][0] for a in AREAS if a not in levels]
        if unrated:
            lines.append(f"Not rated yet: {', '.join(unrated)}.")
        head = "Your kink profile:" if levels else "You haven't rated any kink areas yet."
        return [head, *lines]

    def _tasks(self) -> str:
        fits, rejected = self.fitting(), self.rejected()
        out = []
        if fits:
            out.append("Tasks that fit you now:")
            out.extend(f"{_NUMBER[t.key]}. ({AREAS[t.area][0]}) {self.shown(t.text)}" for t in fits)
            out.append("`kink reject <number>` removes one at once.")
        else:
            out.append("No catalogue task fits you yet: rate areas with `kinks love ...` / `kinks like ...`, and tell me what gear you have.")
        if rejected:
            out.append("Rejected: " + ", ".join(str(_NUMBER[k]) for k in sorted(rejected, key=lambda k: _NUMBER.get(k, 0)) if k in _NUMBER)
                       + ". `kink allow <number>` gives one back.")
        return "\n".join(out)

    # ------------------------------------------------------------------ writes

    def _set(self, areas: list[str], level: str, now: datetime) -> bool:
        def write(tx: Transaction, _s: object) -> list[str]:
            changed = []
            for area in areas:
                old = tx.fetch_one("SELECT level FROM kink_profile WHERE user_id = ? AND area = ?", (self.user_id, area))
                if old is not None and old["level"] == level:
                    continue
                tx.execute("INSERT INTO kink_profile (user_id, area, level, changed_at) VALUES (?, ?, ?, ?) ON CONFLICT (user_id, area) DO UPDATE "
                           "SET level = excluded.level, changed_at = excluded.changed_at", (self.user_id, area, level, _iso(now)))
                write_event(tx, DomainEvent(event_type="kinks.profile_changed", source_module="kinks", occurred_at=now,
                                            payload={"user_id": self.user_id, "area": area, "level": level,
                                                     "previous": old["level"] if old else None}))
                changed.append(area)
            return changed

        changed = apply_transition(self._core, write=write) or []
        if changed:
            decision("kinks", "The wearer rated kink areas.", areas=changed, level=level)
        return bool(changed)

    def reject(self, key: str, now: datetime) -> str | None:
        """D164: never that task again, by its key; None when it is no catalogue task."""
        return self._decide(True, _NUMBER[key], now) if key in _NUMBER else None

    def _decide(self, reject: bool, number: int, now: datetime) -> str:
        if not 1 <= number <= len(CATALOGUE):
            return f"There's no task {number}. `kink tasks` lists them."
        key = CATALOGUE[number - 1].key

        def write(tx: Transaction, _s: object) -> bool:
            there = tx.fetch_one("SELECT 1 FROM kink_task_rejections WHERE user_id = ? AND task_key = ?", (self.user_id, key)) is not None
            if reject == there:
                return False
            if reject:
                tx.execute("INSERT INTO kink_task_rejections (user_id, task_key, rejected_at) VALUES (?, ?, ?)", (self.user_id, key, _iso(now)))
            else:
                tx.execute("DELETE FROM kink_task_rejections WHERE user_id = ? AND task_key = ?", (self.user_id, key))
            write_event(tx, DomainEvent(event_type="kinks.task_rejected" if reject else "kinks.task_allowed", source_module="kinks",
                                        occurred_at=now, payload={"user_id": self.user_id, "task_key": key}))
            return True

        if not apply_transition(self._core, write=write):
            return "That's already so."
        decision("kinks", "A catalogue task was rejected." if reject else "A rejected catalogue task was given back.", task=key)
        return f"Done: task {number} {'will never be given' if reject else 'can be given again'}."

    def ask_tick(self, now: datetime) -> bool:
        """Once, while the profile is empty: the questionnaire, queued (quiet hours hold it)."""
        if self.levels():
            return False
        from notifications.queue import enqueue_in_transaction

        def write(tx: Transaction, _s: object) -> bool:
            return bool(enqueue_in_transaction(tx, user_id=self.user_id, kind="kinks", dedupe_key="kinks:ask", text=ASK_TEXT, now=now))

        return bool(apply_transition(self._core, write=write))


def task_of(key: str) -> KinkTask | None:
    return BY_KEY.get(key)
