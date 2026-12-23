"""
training/screenshot.py

D199 (owner, 2026-12-13: he asked to "send a screenshot of the workout in the app I use"): a screenshot of a finished workout in his app counts for
that day's training session like the Chaster photo of the gym. D200 (the same day: "is it possible that the model would pick up my weights?"): the sets
on the screenshots are read too, shown to him, and logged like `log` after his yes.

He sends it in a DM. The local vision model only reads it (`read(image) -> raw JSON`, wired in bot/); this module decides in code what counts:

- only a workout app's finished or logged workout, with its date readable: "today" or "yesterday" on the screen, or the day and month, or only the
  weekday when that is all it shows;
- only today's or yesterday's workout, and only with enough of it shown (MIN_EXERCISES exercises, or MIN_MINUTES);
- the same picture never counts twice (training_screenshots, migration 129, by the hash of its bytes).

What then happens to the session is the obedience service's decision (`ObedienceTasks.screenshot_proof`). Provider-reported: a screenshot is evidence,
like the photo of the gym.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta
from typing import Callable
from uuid import uuid4

from application.models import ActionSpec, OutgoingMessage

from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.time_format import iso as _iso

logger = logging.getLogger("ai_coach_keyholder.training.screenshot")

__all__ = ["WorkoutScreenshot", "READ_PROMPT", "READ_SCHEMA", "workout_date", "merged_blocks", "log_lines", "exercise_key", "MIN_EXERCISES", "MIN_MINUTES",
           "MAX_PICTURES"]

MIN_EXERCISES = 3
MIN_MINUTES = 20
OLDER_DAYS = 60                        # D286: an older workout proves no session any more, but its weights can still be logged
MAX_PICTURES = 4                       # a long workout takes a few screenshots; each takes the vision model about 20 s
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

READ_PROMPT = (
    "This is a phone screenshot. Read it and answer with ONLY one JSON object.\n"
    "is_workout: true only if it shows a finished or logged gym workout in a workout or fitness app (a workout summary, or exercises with their sets).\n"
    "relative_day: \"today\" or \"yesterday\" only if that word itself is written on the screen for the workout, else null.\n"
    "day: the day of the month of the workout as shown, or null. month: its month as a number from 1 to 12, or null.\n"
    "weekday: the weekday name shown for the workout in English, or null.\n"
    "duration_minutes: the workout's duration in whole minutes, or null.\n"
    "blocks: every exercise block visible, top to bottom, also one cut off at the top edge (its name as far as you can read it, or null). For each: name as "
    "shown, and sets: each set row exactly as shown, like \"75 kg \u00d7 4\" or \"Bodyweight \u00d7 16\", in order, without the 1RM column.\n"
    "Copy what is on the screen; never guess."
)
READ_SCHEMA = {
    "type": "object",
    "properties": {
        "is_workout": {"type": "boolean"},
        "relative_day": {"type": ["string", "null"]},
        "day": {"type": ["integer", "null"]},
        "month": {"type": ["integer", "null"]},
        "weekday": {"type": ["string", "null"]},
        "duration_minutes": {"type": ["integer", "null"]},
        "blocks": {"type": "array", "items": {"type": "object", "properties": {"name": {"type": ["string", "null"]}, "sets": {"type": "array", "items": {"type": "string"}}},
                                              "required": ["name", "sets"]}},
    },
    "required": ["is_workout", "relative_day", "day", "month", "weekday", "duration_minutes", "blocks"],
}

# D200 (owner, 2026-12-13: "is it possible that the model would pick up my weights?"): the names his app gives the plan's exercises (the part before
# " \u00b7 Barbell"), where the plan's own names would be read wrongly ("Incline Bench Press" is not the bench press).
APP_NAMES = {
    "bench press": "bench", "pull up": "pullups", "weighted pull up": "pullups", "chin up": "pullups", "incline bench press": "incline",
    "incline dumbbell press": "incline", "seated row": "cable_row", "seated cable row": "cable_row", "cable row": "cable_row",
    "triceps pushdown": "triceps", "tricep pushdown": "triceps", "bicep curl": "curl", "biceps curl": "curl", "incline bicep curl": "curl",
    "pec deck fly": "pec_deck", "pec deck": "pec_deck", "lateral raise": "lateral", "decline crunch": "crunch", "squat": "squat",
    "back squat": "squat", "front squat": "front_squat", "bulgarian split squat": "bulgarian", "romanian deadlift": "rdl", "hip thrust": "hip_thrust",
    "calf raise": "calf", "standing calf raise": "calf", "seated calf raise": "seated_calf", "leg extension": "leg_ext", "leg curl": "leg_curl",
    "lying leg curl": "leg_curl", "seated leg curl": "leg_curl", "glute ham raise": "nordic", "nordic hamstring curl": "nordic",
}
_SET = re.compile(r"(?:(?P<w>\+?\d+(?:[.,]\d+)?)\s*(?:kg|kgs)|(?P<bw>bodyweight|body weight|bw))\s*[x\u00d7*]\s*(?P<reps>\d+)(?:\s*reps?)?", re.IGNORECASE)


def _reading(raw: object) -> dict | None:
    try:
        data = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def workout_date(reading: dict, today: date) -> date | None:
    """The workout's date from what the screen says, or None when it can't be told. A day and month come first (the model was seen adding a
    "yesterday" that wasn't there), taken in the last year, never ahead; then "today" or "yesterday"; then a weekday alone."""
    day, month = _int(reading.get("day")), _int(reading.get("month"))
    if day is not None and month is not None and 1 <= month <= 12 and 1 <= day <= 31:
        for year in (today.year, today.year - 1):
            try:
                found = date(year, month, day)
            except ValueError:
                continue
            if found <= today:
                return found
        return None
    relative = str(reading.get("relative_day") or "").strip().lower()
    if relative == "today":
        return today
    if relative == "yesterday":
        return today - timedelta(days=1)
    weekday = str(reading.get("weekday") or "").strip().lower()
    if day is None and month is None and weekday in _WEEKDAYS:          # only a weekday: one of the last seven days
        return today - timedelta(days=(today.weekday() - _WEEKDAYS.index(weekday)) % 7)
    return None


def _app_name(name: object) -> str:
    """"Bench Press \u00b7 Barbell" -> "bench press"; "Bicep Curl (Dumbbell)" -> "bicep curl"."""
    text = str(name or "").lower().replace("\u2019", "'")
    text = re.split(r"\s*[\u00b7\u2022|(]\s*|\s+-\s+", text, maxsplit=1)[0]
    return " ".join(re.sub(r"[^a-z' -]+", " ", text).split())


def exercise_key(plan, name: object) -> str | None:
    """The plan's exercise his app's name means, or None."""
    from training.service import named_exercises
    bare = _app_name(name)
    if not bare:
        return None
    key = APP_NAMES.get(bare) or plan.aliases.get(bare)
    if key is None:
        found = named_exercises(plan, bare)
        key = found[0] if len(found) == 1 else None
    return key if key in plan.exercises else None


def _blocks(reading: dict) -> list[tuple[str | None, list[str]]]:
    out = []
    for block in reading.get("blocks") or []:
        if isinstance(block, dict):
            name = block.get("name") if isinstance(block.get("name"), str) and block.get("name").strip() else None
            out.append((name, [str(s).strip() for s in (block.get("sets") or []) if str(s).strip()]))
    return out


def _same(a: tuple[str | None, list[str]], b: tuple[str | None, list[str]]) -> bool:
    return a[1] == b[1] and (a[0] is None or b[0] is None or _app_name(a[0]) == _app_name(b[0]))


def merged_blocks(pictures: list[list[tuple[str | None, list[str]]]]) -> list[tuple[str | None, list[str]]]:
    """The blocks of consecutive screenshots of one workout, each once: where the next picture repeats the end of the previous one (scrolled), the
    repeat goes; a heading cut off at the bottom gives way to the same block on the next picture. Blocks without sets are left out."""
    out: list[tuple[str | None, list[str]]] = []
    for blocks in pictures:
        if out and blocks and not out[-1][1] and (out[-1][0] is None or blocks[0][0] is None or _app_name(out[-1][0]) == _app_name(blocks[0][0])):
            out.pop()
        overlap = next((k for k in range(min(len(out), len(blocks)), 0, -1) if all(_same(out[len(out) - k + i], blocks[i]) for i in range(k))), 0)
        out += blocks[overlap:]
    return [b for b in out if b[1]]


def log_lines(plan, blocks: list[tuple[str | None, list[str]]]) -> tuple[list[str], list[str], list[str]]:
    """(lines as written after `log`, the same sets in words, names that could not be taken). Dumbbell work the plan counts per hand is shown by his app
    as both hands together (incline 40 = 20 kg per hand), so it is halved; added weight on body-weight work is `+`; the plan's plate counts and timed
    work are left to him."""
    order: list[str] = []
    sets_of: dict[str, list[tuple[float | None, int]]] = {}
    left: list[str] = []
    for name, sets in blocks:
        key = exercise_key(plan, name)
        found = [_SET.fullmatch(s.strip()) for s in sets]
        ex = plan.exercises.get(key) if key else None
        if ex is None or ex.unit not in ("kg", "kg/hand", "bw") or any(m is None for m in found):
            left.append(str(name or "an exercise cut off at the top"))
            continue
        parsed = [(None if m.group("bw") else float(m.group("w").replace("+", "").replace(",", ".")), int(m.group("reps"))) for m in found]
        if ex.unit == "kg/hand":
            parsed = [(None if w is None else w / 2, r) for w, r in parsed]
        if ex.unit != "bw" and any(w is None for w, _ in parsed):
            left.append(str(name))
            continue
        if key not in sets_of:
            order.append(key)
        sets_of.setdefault(key, []).extend(parsed)
    lines, words = [], []
    for key in order:
        ex, sets = plan.exercises[key], sets_of[key]
        if ex.unit == "bw" and any(w is None for w, _ in sets) and any(w for w, _ in sets):
            left.append(ex.name)
            continue
        if all(w is None or (ex.unit == "bw" and not w) for w, _ in sets):
            lines.append(f"{key} {','.join(str(r) for _, r in sets)}")
            words.append(f"{ex.name}: " + ", ".join(str(r) for _, r in sets))
            continue
        plus = "+" if ex.unit == "bw" else ""
        lines.append(f"{key} " + " ".join(f"{plus}{w:g}kg x {r}" for w, r in sets))
        hand = " per hand" if ex.unit == "kg/hand" else ""
        words.append(f"{ex.name}: " + ", ".join(f"{plus}{w:g} kg{hand} x {r}" for w, r in sets))
    return lines, words, left


class WorkoutScreenshot:
    def __init__(self, core: CoreDatabase, *, user_id: str, read: Callable[[bytes], str], today: Callable[[datetime], date],
                 settle: Callable[[str, datetime], tuple[str, str]], sessions: Callable[[list[str]], list[str]],
                 plan: Callable[[], object] | None = None, log: Callable[[str, datetime], str | None] | None = None) -> None:
        """`settle(local_date, now)`: ObedienceTasks.screenshot_proof; `sessions(dates)`: which of those local dates have a training session;
        `plan()`: his training plan, `log(text, now)`: the `log` command (D200: the sets read from the pictures, after his yes)."""
        self._core, self.user_id, self._read, self._today, self._settle, self._sessions = core, user_id, read, today, settle, sessions
        self._plan, self._log = plan, log
        self._pending: tuple[str, list[str]] | None = None          # (card, lines): the sets waiting for his yes
        # D286: `log_past(at, line, now)` files sets of an older workout for the day they were done; until then Claude typed them in by hand.
        self.log_past: Callable[[datetime, str, datetime], str | None] | None = None
        self._pending_at: datetime | None = None

    def handle(self, user_id: str, images: tuple[bytes, ...], now: datetime) -> str | OutgoingMessage | None:
        """The reply to a DM with pictures, or None when none of them is a workout (the message is then handled as usual). Read only when today or
        yesterday has a training session, so other pictures cost no extra reading. Several pictures of one workout go in one message."""
        if user_id != self.user_id or not images:
            return None
        today = self._today(now)
        days = [today.isoformat(), (today - timedelta(days=1)).isoformat()]
        try:
            if not self._sessions(days):
                return None
        except Exception:
            logger.exception("The training sessions could not be read; a workout screenshot is not read.")
            return None
        pictures: list[tuple[dict, str]] = []
        for image in images[:MAX_PICTURES]:
            try:
                reading = _reading(self._read(image))
            except Exception:
                logger.exception("A workout screenshot could not be read.")
                return "I couldn't read that picture right now. Try again in a few minutes."
            decision("training", "A picture was read as a workout." if reading and reading.get("is_workout") is True else "A picture was not read as a workout.",
                     reading=None if reading is None else ", ".join(f"{k}: {v}" for k, v in reading.items() if k != "blocks"),
                     blocks=None if reading is None else len(reading.get("blocks") or []), local_date=today.isoformat())
            if reading and reading.get("is_workout") is True:
                pictures.append((reading, hashlib.sha256(image).hexdigest()))
        return self._judge(pictures, today, now) if pictures else None

    def _judge(self, pictures: list[tuple[dict, str]], today: date, now: datetime) -> str | OutgoingMessage:
        when = next((d for reading, _ in pictures if (d := workout_date(reading, today)) is not None), None)
        if when is None:
            return "I can see a workout, but not its date. Send the screenshot where the workout's date or \"today\" shows, together with the others."
        if when not in (today, today - timedelta(days=1)):
            return self._older(pictures, when, today, now)
        blocks = merged_blocks([_blocks(reading) for reading, _ in pictures])
        names = list(dict.fromkeys(_app_name(n) for n, _ in blocks if n))
        minutes = next((m for reading, _ in pictures if (m := _int(reading.get("duration_minutes")))), None)
        if len(names) < MIN_EXERCISES and (minutes or 0) < MIN_MINUTES:
            return "I can't see enough of that workout. Send the summary that shows its exercises."
        digests = [digest for _, digest in pictures]
        with self._core.transaction() as tx:
            if all(tx.fetch_one("SELECT 1 FROM training_screenshots WHERE image_hash = ?", (d,)) is not None for d in digests):
                return "I've already had that screenshot." if len(digests) == 1 else "I've already had those screenshots."
        state, text = self._settle(when.isoformat(), now)
        if state in ("passed", "credited"):
            def write(tx: Transaction, _s: object) -> None:
                for digest in digests:
                    tx.execute("INSERT OR IGNORE INTO training_screenshots (image_hash, user_id, local_date, outcome, received_at) VALUES (?, ?, ?, ?, ?)",
                               (digest, self.user_id, when.isoformat(), state, _iso(now)))

            apply_transition(self._core, write=write)
        decision("training", "A workout screenshot was judged.", local_date=when.isoformat(), state=state, exercises=len(names), minutes=minutes,
                 pictures=len(pictures))
        shown = ", ".join(part for part in (f"{minutes} min" if minutes else "", f"{len(names)} exercises" if names else "") if part)
        day = "today" if when == today else "yesterday"
        said = f"Got it: your workout {day}" + (f" ({shown})" if shown else "") + f". {text}"
        return self._offer_sets(said, blocks)

    def _older(self, pictures: list[tuple[dict, str]], when: date, today: date, now: datetime) -> str | OutgoingMessage:
        """D286: too late for a session, but its sets can still be logged for their day, once."""
        day = when.strftime("%d %b").lstrip("0")
        said = f"That workout is from {day}. Only today's or yesterday's counts as a session."
        if self.log_past is None or not timedelta(0) < today - when <= timedelta(days=OLDER_DAYS):
            return said
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM training_logs WHERE user_id = ? AND substr(logged_at, 1, 10) = ?", (self.user_id, when.isoformat())) is not None:
                return f"{said} Its sets are logged already."
        offer = self._offer_sets(f"{said} I can still log its sets for {day}.", merged_blocks([_blocks(reading) for reading, _ in pictures]))
        if not isinstance(offer, OutgoingMessage):
            return said
        self._pending_at = now - (today - when)
        return offer

    def _offer_sets(self, said: str, blocks: list[tuple[str | None, list[str]]]) -> str | OutgoingMessage:
        """D200: the sets read from the pictures, logged only after his yes (a misread weight would become his next weight)."""
        plan = self._plan() if self._plan is not None and self._log is not None else None
        if plan is None:
            return said
        lines, words, left = log_lines(plan, blocks)
        if not lines:
            return said
        card = str(uuid4())
        self._pending, self._pending_at = (card, lines), None
        listed = "\n".join(f"- {w}" for w in words)
        missing = f"\nNot taken (log those yourself): {', '.join(left)}." if left else ""
        return OutgoingMessage(text=f"{said}\n\nThe sets I read:\n{listed}{missing}\nShall I log them?",
                               actions=(ActionSpec(action_id=f"workout:sets_yes:{card}", label="Yes, log them", style="primary"),
                                        ActionSpec(action_id=f"workout:sets_no:{card}", label="No")))

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        pending, self._pending = self._pending, None
        if user_id != self.user_id or pending is None or pending[0] != row_id or action not in ("sets_yes", "sets_no"):
            return "That question is closed. `log` works as usual."
        if action == "sets_no":
            return "Then nothing is logged. `log` works as usual."
        if self._pending_at is not None:
            at, self._pending_at = self._pending_at, None
            done = sum(self.log_past(at, line, now) is not None for line in pending[1])
            decision("training", "Sets of an older workout were logged after his yes.", lines=done, of=len(pending[1]))
            return f"Logged for that day: {done} of {len(pending[1])} exercises." if done < len(pending[1]) else "Logged for that day."
        said = self._log("\n".join(f"log {line}" for line in pending[1]), now)
        decision("training", "Sets read from workout screenshots were logged after his yes.", lines=len(pending[1]))
        return said or "Logged."
