"""
protocol/service.py

The protocol ladder, no debate with brat lines, how the bot addresses him, and the wellbeing check (owner, 2026-11-15/16; roadmap 6b, 6c,
6d, P2; autonomous queue A2, A3, A4). Since D299 (owner, 2026-12-25) the ladder is a one-year program of 25 steps, for every wearer who says yes;
the words of its steps are in program.py. See README.md.

Nothing here touches a lock, a token or Trust directly. A missed evening, inspection or toy care is a missed check-in, written by supervision
(`open_duty`); this module only decides when one is owed. Every check is code; no model decides anything here.
"""

from __future__ import annotations

import logging
import random
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Callable

from infrastructure.database import Database as CoreDatabase, Transaction, apply_transition
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from application.models import ActionSpec
from infrastructure.decision_log import decision
from notifications.queue import enqueue_in_transaction
from protocol import program as year
from protocol.program import EXAMS, TOP_STEP, Can, step_text

__all__ = ["ProtocolLadder", "Ports", "HOLD_DAYS", "MAX_MISSES", "ASK_PROPERLY", "RULES_STAND", "WINDOW_OVER", "CALM_CHECK", "is_pushback", "is_hard",
           "is_request", "mentions_safety", "get_protocol_state", "get_draw_rewards"]

from infrastructure.pass_errors import log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.protocol")

HOLD_DAYS = 14                      # a rung is held this long with at most MAX_MISSES misses before the next one is announced
MAX_MISSES = 1
ANNOUNCE_AHEAD = timedelta(days=1)  # announced a day ahead
EXAM_AGAIN = timedelta(days=14)     # an exam not passed is tried again two weeks later
DUTY_SLOT = 95                      # supervision: the check-in row of a missed evening, inspection or toy care
MISSED = ("missed", "late", "abandoned")            # a task outcome that counts as a missed check-in (a rejected photo is only not passed)
MOVES = ("plans", "exemption", "no_free_slot", "own_fault")        # it comes back on another day of the same week
ANNOUNCE_FROM, ANNOUNCE_UNTIL = time(8, 0), time(15, 0)
SHORT_NOTICE = timedelta(hours=2)
DRAW_UNTIL_DAY = 7                  # the month's draw is offered on its first day the bot is on, up to this one
DRAW_PROGRESS = "0.10"
REVIEW_AT = time(19, 0)             # the Sunday review's time (weekly_review)

ASK_PROPERLY = "Ask properly: please, and why."
RULES_STAND = "The rules stand. Arguing changes nothing."
WINDOW_OVER = "Window's over. Good boy for getting through it."
CALM_CHECK = ("That sounds hard. Nothing you write here ever counts against you. If your body needs a break, ask for a health exemption and "
              "it's granted at once. Tell me what's going on.")      # bug fix 2026-11-16: `vacation` can only be scheduled while unlocked
FINISHED = ("You finished the year. All 25 steps, every exam. I'm proud of you. The rules you learned stay, and there is no new one to wait for.")
OFFER = ("I have something bigger for you: a one-year program. 25 steps, a new one about every two weeks: posture, a weekly inspection, one evening a "
         "week that is mine, and an exam every few months that earns you progress toward a token. It's built from what you own and like, never from "
         "your limits; nothing public, no strong pain, no face in any photo, and it never adds time to your lock. A missed evening or inspection "
         "counts as a missed check-in, plans always move it for free, and you can stop at any time by saying \"stop the program\". Do you want it?")
OFFER_LATER = "Fine, no program. If you change your mind, say \"start the program\"."
STOPPED = "The program is off. Say \"start the program\" and you go on from the step you had."

_PUSHBACK = re.compile(r"\b(unfair|why do i have to|why should i|i won'?t do (it|that|this)|that'?s stupid|this is stupid|you can'?t make me|not fair|"
                       r"nespravedliv\w*|proč musím|nebudu to dělat|to je blbost|to je hloupost)\b", re.I)
_HARD = re.compile(r"\b(bad|awful|terrible|struggling|depressed|anxious|hurts?|exhausted|burn(ed|t)? out|hopeless|"
                   r"špatně|nezvládám|smutn\w*|vyčerpan\w*|bolí)\b", re.I)
_REQUEST = re.compile(r"\b(unlock|open (the |my )?(lock|cage)|hygiene|exemption|release|let me cum|can i cum|odemkn\w*|uvoln\w*)\b", re.I)
_PLEASE = re.compile(r"\b(please|pls|prosím|prosim)\b", re.I)
_BYPASS = re.compile(r"\b(health\w*|safe\w*|emergenc\w*|hurt\w*|pain\w*|bleed\w*|numb|doctor|hospital|sick|ill|injur\w*|swollen|zdrav\w*|bolest\w*|"
                     r"nouz\w*|nemocn\w*|doktor\w*|krv\w*)\b", re.I)
_START = re.compile(r"\W*(?:(?:yes|ok|okay|please)\W+)?(?:i want to )?(?:start|begin|do) (?:the |my |your )?(?:one-year |year )?program(?: please)?\W*", re.I)
# Live, 2026-12-25: "Sure, but a one-year program? ... But sure, I'm interested" got a chat reply, and the program never started.
_WANTS = re.compile(r"\bi'?m (?:\w+ )?interested(?! in (?!it\b|this\b|that\b|the program|your program))|\bcount me in\b|\bsign me up\b|\bi'?m in(?=\s*(?:[.,!]|$))|"
                    r"\blet'?s (?:do|try|start) (?:it|this|that|the program)\b|\bi accept\b|\b(?:yes|sure|ok|okay)\b.*\bprogram", re.I | re.S)
_WANTS_NOT = re.compile(r"\b(?:no|not|don'?t|won'?t|can'?t|never|maybe|later|think about)\b", re.I)
OFFER_STANDS = timedelta(days=3)
_STOP = re.compile(r"\W*(?:please )?(?:i want to )?(?:stop|quit|end|leave) (?:the |my |your )?(?:one-year |year )?program(?: please)?\W*", re.I)


def is_pushback(text: str) -> bool:
    return bool(_PUSHBACK.search(text or ""))


def is_hard(text: str) -> bool:
    return bool(_HARD.search(text or ""))


_ASKING = re.compile(r"\b(can|may|could) i\b|\bi (want|need|would like)\b|\blet me\b|\bmůžu\b|\bmohl bych\b|\bchci\b|\bpotřebuj\w*", re.I)


# D179 (live, 2026-12-11): "Does that mean I can unlock myself whenever I want to?" got "Ask properly: please, and why."
_ABOUT = re.compile(r"\b(does (that|this|it) mean|do you mean|you mean|is it true|unlock myself|release myself|what happens|what if|when (can|may|will|do) i|how (do|can|long|often)|why (can't|can|do|did|am|is))\b", re.I)


def is_request(text: str) -> bool:
    """A request for an opening, an exemption or a release (not a question about one)."""
    said = (text or "").replace("’", "'")
    return bool(_REQUEST.search(said)) and bool(_ASKING.search(said)) and _ABOUT.search(said) is None


def _bypass(text: str) -> bool:
    return bool(_BYPASS.search(text or ""))


def mentions_safety(text: str) -> bool:
    """Health, safety or an emergency is mentioned: no fixed answer comes before it."""
    return _bypass(text)


def _without_photo(text: str) -> str:
    from obedience.service import without_photo
    return without_photo(text)


@dataclass
class Ports:
    local: Callable[[datetime], datetime]                       # UTC -> local
    to_utc: Callable[..., datetime]                             # (local date, local time) -> UTC
    quiet_end: time
    quiet_start: time
    paused: Callable[[datetime], bool]                          # vacation / halt / wear exemption: nothing new is owed
    open_lines: Callable[[], int]
    todays_task_open: Callable[[datetime], bool]                # today's task is in Chaster and not done
    window_left_hours: Callable[[datetime], float | None]       # an active Penalty Window's remaining hours, or None
    open_duty: Callable[..., str | None]                        # supervision: (slot, local_date, deadline, now) -> check-in id
    duty_misses: Callable[[str], int]                           # supervision: check-ins, inspections and evenings missed since an ISO time
    enabled: Callable[[], bool] = lambda: True                  # owner, 2026-11-16 (features/): the wearer's "program" switch
    can: Callable[[], Can] = Can                                # what fits this wearer
    held_from: Callable[[datetime], datetime | None] = lambda now: None      # the end of the last health break: 14 good days count from there
    plan_task: Callable[..., str | None] | None = None          # obedience: (local date, key, text, planned_at, now) -> task id
    tasks: Callable[[date, date], list[dict]] = lambda lo, hi: []            # obedience: the program's tasks of those local dates
    set_text: Callable[[str, str], bool] = lambda row_id, text: False        # obedience: another text for a task that is not out yet
    slot: Callable[..., datetime | None] = lambda day, minutes, now: None    # obedience: the latest start that fits that day
    day_ok: Callable[[date], bool] = lambda day: True           # an evening may be on that day (no training, no day without tasks)
    training_open: Callable[[datetime], bool] = lambda now: False            # today's workout is still to be done (without a plan: today's task)
    # Another wearer's program is offered and needs their yes (None: the owner, whose program simply runs).
    may_offer: Callable[[datetime], bool] | None = None
    switch: Callable[[bool, datetime], object] | None = None    # their "program" switch
    said: Callable[[datetime, datetime], list[str]] = lambda since, now: []          # what they wrote in between


def get_draw_rewards(core: CoreDatabase, user_id: str, lo: str, hi: str) -> Decimal:
    """Read-only (D299): what the monthly draws paid toward a token in [lo, hi)."""
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT reward FROM protocol_draws WHERE user_id = ? AND reward IS NOT NULL AND drawn_at >= ? AND drawn_at < ?",
                            (user_id, lo, hi))
    return sum((Decimal(r["reward"]) for r in rows), Decimal(0))


def get_protocol_state(core: CoreDatabase, user_id: str) -> dict | None:
    """Read-only: the program row (its step is `rung`), or None before the ladder started."""
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT * FROM protocol_ladder WHERE user_id = ?", (user_id,))
    return None if row is None else dict(row)


class ProtocolLadder:
    def __init__(self, core: CoreDatabase, *, user_id: str, ports: Ports, rng: random.Random | None = None) -> None:
        self.rng = rng or random.SystemRandom()
        self._known = 0          # the step at the last pass: the words for an opening are asked inside its transaction, so they read no database
        self._core, self.user_id, self._ports = core, user_id, ports

    # ------------------------------------------------------------------ state

    def state(self) -> dict | None:
        return get_protocol_state(self._core, self.user_id)

    def _dm(self, tx: Transaction, key: str, text: str, now: datetime, actions: tuple = ()) -> bool:
        return bool(enqueue_in_transaction(tx, user_id=self.user_id, kind="protocol", dedupe_key=key, now=now, text=text, immediate=True, actions=actions))

    def _event(self, tx: Transaction, verb: str, now: datetime, **payload) -> None:
        write_event(tx, DomainEvent(event_type=f"protocol.{verb}", source_module="protocol", occurred_at=now, payload=payload))

    # ------------------------------------------------------------------ the tick

    def tick(self, now: datetime) -> None:
        try:
            self._tick(now)
        finally:
            self._remember()

    def _remember(self) -> None:
        try:
            self._known = self.step()
        except Exception:
            log_pass_failure(logger, "The program's step could not be read; openings keep their last words.")

    def _tick(self, now: datetime) -> None:
        if not self._ports.enabled():
            try:
                self._offer(now)
            except Exception:
                log_pass_failure(logger, "The program could not be offered; it is tried again.")
            return
        for step in (self._start, self._climb, self._misses, self._evening, self._sunday, self._care, self._draw, self._finish, self._window):
            try:
                step(now)
            except Exception:
                log_pass_failure(logger, "A protocol pass failed (%s); it continues.", step.__name__)

    def _start(self, now: datetime) -> None:
        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("INSERT OR IGNORE INTO protocol_ladder (user_id, rung, rung_since, created_at) VALUES (?, 1, ?, ?)",
                          (self.user_id, _iso(now), _iso(now))).rowcount:
                self._event(tx, "started", now, rung=1)

        apply_transition(self._core, write=write)

    def _climb(self, now: datetime) -> None:
        s = self.state()
        if s is None:
            return
        can = self._ports.can()
        if s["next_at"] is not None:
            if self._ports.paused(now):                 # D296 (live, 2026-12-24): announced a day before a health break, it started in the middle of it
                return
            if now >= _parse_iso(s["next_at"]):
                rung = int(s["rung"]) + 1

                def up(tx: Transaction, _s: object) -> None:
                    if tx.execute("UPDATE protocol_ladder SET rung = ?, rung_since = ?, next_at = NULL WHERE user_id = ? AND rung = ? "
                                  "AND next_at IS NOT NULL", (rung, _iso(now), self.user_id, rung - 1)).rowcount:
                        self._event(tx, "rung_started", now, rung=rung)
                        self._dm(tx, f"program:step:{rung}", f"Step {rung} of {TOP_STEP}, from now on: {step_text(rung, can)}", now)

                apply_transition(self._core, write=up)
            return
        rung = int(s["rung"])
        if rung >= TOP_STEP or self._ports.paused(now):
            return
        since = _parse_iso(s["rung_since"])
        held = self._ports.held_from(now)
        if held is not None and held > since:
            since = held
        if now - since < timedelta(days=HOLD_DAYS):
            return
        if self._ports.duty_misses(_iso(max(since, now - timedelta(days=HOLD_DAYS)))) > MAX_MISSES:
            return
        if rung in EXAMS and not self._passed(rung, now):
            return
        nxt = now + ANNOUNCE_AHEAD

        def announce(tx: Transaction, _s: object) -> None:
            if tx.execute("UPDATE protocol_ladder SET next_at = ? WHERE user_id = ? AND next_at IS NULL AND rung = ?",
                          (_iso(nxt), self.user_id, rung)).rowcount:
                self._event(tx, "rung_announced", now, rung=rung + 1)
                self._dm(tx, f"program:announce:{rung + 1}", f"{HOLD_DAYS} good days. Tomorrow step {rung + 1} of {TOP_STEP} starts: {step_text(rung + 1, can)}", now)

        apply_transition(self._core, write=announce)

    # ------------------------------------------------------------------ the evening, the inspection, toy care and the exams (D299)

    def step(self) -> int:
        """The step in force, 0 while the program is off."""
        if not self._ports.enabled():
            return 0
        s = self.state()
        return int(s["rung"]) if s else 0

    def _tasks(self, lo: date, hi: date) -> list[dict]:
        return self._ports.tasks(lo, hi)

    def _exam_rows(self, rung: int, now: datetime) -> list[dict]:
        today = self._ports.local(now).date()
        return [r for r in self._tasks(today - timedelta(days=400), today + timedelta(days=1)) if r["key"] == f"kneel:exam:{EXAMS[rung]}"]

    def _passed(self, rung: int, now: datetime) -> bool:
        return any(r["status"] == "passed" for r in self._exam_rows(rung, now))

    def _exam_open(self, rung: int, now: datetime) -> bool:
        """This step's exam is still to be passed, and the last try is two weeks ago."""
        if rung not in EXAMS:
            return False
        rows = self._exam_rows(rung, now)
        today = self._ports.local(now).date()
        return not any(r["status"] in ("passed", "submitted") or
                       r["status"] == "failed" and today - date.fromisoformat(r["local_date"]) < EXAM_AGAIN for r in rows)

    def _misses(self, now: datetime) -> None:
        """A program task that was not done is a missed check-in (never an obedience incident)."""
        today = self._ports.local(now).date()
        for r in self._tasks(today - timedelta(days=2), today):
            if r["status"] == "failed" and r["outcome"] in MISSED:
                self._ports.open_duty(DUTY_SLOT, r["local_date"], now, now)

    def _plan(self, day: date, key: str, text: str, minutes: int, now: datetime, intro: str, *, short: bool, actions=()) -> bool:
        """Plans one program task for today and announces it: in the morning, or SHORT_NOTICE ahead. False when it is not the moment."""
        at = self._ports.slot(day, minutes, now)
        if at is None or self._ports.plan_task is None:
            return False
        local = self._ports.local(now).time()
        if short:
            if not at - SHORT_NOTICE <= now < at - timedelta(minutes=45):
                return False
        elif not ANNOUNCE_FROM <= local.replace(tzinfo=None) < ANNOUNCE_UNTIL or now >= at - timedelta(minutes=45):
            return False
        row_id = self._ports.plan_task(day, key, text, at, now)
        if row_id is None:
            return False
        intro = intro.replace("{when}", "Tonight" if self._ports.local(at).hour >= 17 else "Part of today")
        said = f"{intro} At {self._ports.local(at).strftime('%H:%M')}: {text}"

        def write(tx: Transaction, _s: object) -> None:
            self._dm(tx, f"protocol:task:{row_id}", said, now,
                     (*(ActionSpec(action_id=f"protocol:{a}:{row_id}", label=label) for a, label in actions),
                      ActionSpec(action_id=f"obedience:plans:{row_id}", label="I have plans")))

        apply_transition(self._core, write=write)
        decision("protocol", "A program task was planned.", key=key, day=day.isoformat(), at=_iso(at))
        return True

    @staticmethod
    def _settled(rows: list[dict]) -> bool:
        """The week has its task (planned, out or decided); one that came off for plans, an exemption or the bot's own fault moves on."""
        return any(not (r["status"] in ("cancelled", "skipped") and r["outcome"] in MOVES) for r in rows)

    def _evening(self, now: datetime) -> None:
        """Step 6 on: once a week, on a day drawn for the week; one that moved comes back on the week's next day that suits it."""
        rung = self.step()
        if rung < year.EVENING or self._ports.paused(now):
            return
        day = self._ports.local(now).date()
        monday = year.monday_of(day)
        week = self._tasks(monday, monday + timedelta(days=6))
        rows = [r for r in week if r["key"] == "kneel:evening" or r["key"].startswith("kneel:exam:")]
        if self._settled(rows) or any(r["local_date"] == day.isoformat() for r in week) or not self._evening_day(day):
            return
        days = [monday + timedelta(days=i) for i in range(7) if self._evening_day(monday + timedelta(days=i))]
        if not rows and day < year.pick(days, "day", self.user_id, monday):
            return
        can = self._ports.can()
        kind = year.evening_kind(monday, rung, exam=self._exam_open(rung, now))
        text = year.evening(kind, monday, rung, can)
        if not can.photos_of_tasks:
            text = _without_photo(text)
        from obedience.service import task_minutes
        intro = "{when} is mine, and it's your exam." if kind.startswith("exam") else "{when} is mine."
        if rung >= year.NO_PHONE:
            intro += " No phone and no games" + (" except for the photo." if can.photos_of_tasks else ".")
        actions = ()
        if kind == "choose":
            intro += " You choose: 1 is what you get if you don't."
            options = [o if can.photos_of_tasks else _without_photo(o) for o in year.choices(monday, rung, can)]
            text = options[0]
            intro += " " + " ".join(f"{i}) {o}" for i, o in enumerate(options, 1))
            actions = tuple((f"pick{i}", f"Option {i + 1}") for i in range(3))
        self._plan(day, "kneel:" + (kind if kind.startswith("exam") else "evening"), text, task_minutes(text), now, intro,
                   short=rung >= year.SHORT_NOTICE, actions=actions)

    def _evening_day(self, day: date) -> bool:
        if day.weekday() == 6 and not self._ports.can().photos:
            return False                                         # Sunday is the inspection's own task then
        return self._ports.day_ok(day)

    def _sunday(self, now: datetime) -> None:
        """Step 4 for a wearer without photo check-ins: the inspection is a task of its own, done on their word."""
        rung = self.step()
        day = self._ports.local(now).date()
        if rung < year.SUNDAY or day.weekday() != 6 or self._ports.can().photos or self._ports.paused(now) or self._tasks(day, day):
            return
        pose = self._pose(day, rung)
        if pose:
            self._plan(day, "kneel:sunday", f"Sunday inspection: {pose}", 5, now, "It's Sunday.", short=False)

    def _care(self, now: datetime) -> None:
        """Step 12: once a month, from its first Saturday on, on the first weekend day that suits it."""
        rung = self.step()
        day = self._ports.local(now).date()
        if rung < year.CARE or day.weekday() < 5 or self._ports.paused(now):
            return
        month = self._tasks(day.replace(day=1), day)
        if self._settled([r for r in month if r["key"] == "kneel:care"]) or any(r["local_date"] == day.isoformat() for r in month):
            return
        can = self._ports.can()
        text = year.CARE_TEXT(can)
        self._plan(day, "kneel:care", text if can.photos_of_tasks else _without_photo(text), 15, now, "Toy care, once a month." if can.toys else
                   "Cage care, once a month.", short=False)

    def _finish(self, now: datetime) -> None:
        s = self.state()
        if s is None or int(s["rung"]) != TOP_STEP or s["finished_at"] is not None or not self._passed(TOP_STEP, now):
            return

        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("UPDATE protocol_ladder SET finished_at = ? WHERE user_id = ? AND finished_at IS NULL", (_iso(now), self.user_id)).rowcount:
                self._event(tx, "year_finished", now)
                self._dm(tx, "protocol:finished", FINISHED, now)

        apply_transition(self._core, write=write)

    # ------------------------------------------------------------------ what the other parts ask

    def _pose(self, day: date, rung: int) -> str:
        """That Sunday's pose, "" when a drawn card took the inspection off."""
        card = self._card_for(day)
        return "" if card == "free_sunday" else year.sunday_pose(day, rung, long=card == "long_pose")

    def inspection(self, day: date) -> str | None:
        """For the photo check-ins: None (no inspections yet), the pose of the week's Sunday, or "" (this week's came off)."""
        rung = self.step()
        return None if rung < year.SUNDAY else self._pose(day + timedelta(days=6 - day.weekday()), rung)

    def photo_words(self, now: datetime) -> str:
        """What a photo check-in adds: the Sunday pose, or that it is taken kneeling."""
        rung, day = self.step(), self._ports.local(now).date()
        if rung >= year.SUNDAY and day.weekday() == 6 and (pose := self._pose(day, rung)):
            return f"Sunday inspection: {pose} No face in it."
        return "On your knees for it." if rung >= year.KNEEL_PHOTO else ""

    def photo_within(self) -> timedelta | None:
        return timedelta(minutes=90) if self.step() >= year.FASTER else None

    def relock_words(self) -> str:
        return " Close it on your knees." if self._known >= year.RELOCK else ""

    def release_words(self) -> str:
        return (" Kneel before you open it." if self._known >= year.RELEASE_KNEEL else "") + self.relock_words()

    def training_first(self, now: datetime) -> bool:
        """Temptations and extra tasks wait: today's workout is not in yet."""
        try:
            return self.step() >= year.TRAINING_FIRST and bool(self._ports.training_open(now))
        except Exception:
            logger.exception("Whether today's workout is done could not be read; the extras stay open.")
            return False

    # ------------------------------------------------------------------ the monthly draw

    def _draw(self, now: datetime) -> None:
        local = self._ports.local(now)
        if self.step() < year.DRAW or local.day > DRAW_UNTIL_DAY or self._ports.paused(now) or not time(10, 0) <= local.time().replace(tzinfo=None) < time(21, 0):
            return
        month = local.strftime("%Y-%m")

        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("INSERT OR IGNORE INTO protocol_draws (user_id, month, offered_at) VALUES (?, ?, ?)", (self.user_id, month, _iso(now))).rowcount:
                self._dm(tx, f"protocol:draw:{month}", "My draw for this month: three cards, face down. Pick one.", now,
                         tuple(ActionSpec(action_id=f"protocol:card{i}:{month}", label=f"Card {i}") for i in (1, 2, 3)))

        apply_transition(self._core, write=write)

    def _take_card(self, month: str, picked: int, now: datetime) -> str:
        local = self._ports.local(now)
        if month != local.strftime("%Y-%m"):
            return "That draw is over. The next one comes on the 1st."
        order = ["progress", "free_sunday", "long_pose"]
        self.rng.shuffle(order)
        card = order[picked - 1]

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE protocol_draws SET drawn_at = ?, drawn_on = ?, card = ?, reward = ? WHERE user_id = ? AND month = ? AND drawn_at IS NULL",
                              (_iso(now), local.date().isoformat(), card, DRAW_PROGRESS if card == "progress" else None, self.user_id, month)).rowcount
            if done:
                self._event(tx, "card_drawn", now, card=card)
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "You already took your card this month."
        return {"progress": f"A good card: +{DRAW_PROGRESS} toward your next token.", "free_sunday": "A good card: no inspection next Sunday.",
                "long_pose": "My card: next Sunday you hold the pose for 5 minutes."}[card]

    def _card_for(self, sunday: date) -> str | None:
        """The drawn card that changes this Sunday: one drawn in the week before it."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT card FROM protocol_draws WHERE user_id = ? AND card IN ('free_sunday', 'long_pose') AND drawn_on >= ? AND drawn_on < ?",
                               (self.user_id, (sunday - timedelta(days=7)).isoformat(), sunday.isoformat()))
        return None if row is None else row["card"]

    # ------------------------------------------------------------------ the offer to another wearer, and the buttons

    def _offered_at(self, now: datetime) -> datetime | None:
        """When the program was offered, while that offer still waits for an answer."""
        if self._ports.switch is None or self._ports.enabled() or self.state() is not None:
            return None
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT created_at FROM notifications WHERE user_id = ? AND dedupe_key = 'protocol:offer' AND status = 'delivered'", (self.user_id,))
        at = None if row is None else _parse_iso(row["created_at"])
        return at if at is not None and now - at <= OFFER_STANDS else None

    @staticmethod
    def wants_it(text: str) -> bool:
        text = (text or "").replace("\u2019", "'")
        return len(text) <= 400 and _WANTS.search(text) is not None and _WANTS_NOT.search(text) is None

    def _take_lost_yes(self, now: datetime) -> None:
        """A yes to the offer that a chat reply had answered still starts the program: nobody is asked twice."""
        since = self._offered_at(now)
        if since is None or not any(self.wants_it(text) for text in self._ports.said(since, now - timedelta(minutes=2))):
            return
        text = self._accept(now)
        decision("protocol", "A yes to the program had been missed; it is taken now.")
        apply_transition(self._core, write=lambda tx, _s: self._dm(tx, "program:accepted", text, now))

    def _offer(self, now: datetime) -> None:
        self._take_lost_yes(now)
        local = self._ports.local(now).time().replace(tzinfo=None)
        if self._ports.may_offer is None or not time(9, 0) <= local < time(21, 0) or self.state() is not None or not self._ports.may_offer(now):
            return

        def write(tx: Transaction, _s: object) -> bool:
            return self._dm(tx, "protocol:offer", OFFER, now, (ActionSpec(action_id="protocol:yes:offer", label="Yes, start the program"),
                                                               ActionSpec(action_id="protocol:no:offer", label="No, not now")))

        if apply_transition(self._core, write=write):
            decision("protocol", "The one-year program was offered.")

    def _accept(self, now: datetime) -> str:
        if self._ports.switch is None or self._ports.enabled():
            return "The program is already on."
        self._ports.switch(True, now)
        self._start(now)
        self._remember()
        rung = int(self.state()["rung"])
        decision("protocol", "The wearer started the program.", step=rung)
        return f"Good. You're in: step {rung} of {TOP_STEP} from now on. {step_text(rung, self._ports.can())}"

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime) -> str:
        if user_id != self.user_id:
            return "That isn't yours to decide."
        if action == "yes":
            return self._accept(now)
        if action == "no":
            return OFFER_LATER
        if action in ("card1", "card2", "card3"):
            return self._take_card(row_id, int(action[-1]), now)
        if action in ("pick0", "pick1", "pick2"):
            today = self._ports.local(now).date()
            row = next((r for r in self._tasks(today, today) if r["id"] == row_id), None)
            if row is None or row["status"] != "planned":
                return "Too late to change it: do what you have."
            can = self._ports.can()
            text = year.choices(year.monday_of(today), self.step(), can)[int(action[-1])]
            text = text if can.photos_of_tasks else _without_photo(text)
            return f"Your choice, then: {text}" if self._ports.set_text(row_id, text) else "Too late to change it: do what you have."
        return "That isn't one of the options."

    def _window(self, now: datetime) -> None:
        """How he is addressed: the first DM after a Penalty Window ends brings the praise back."""
        s = self.state()
        if s is None:
            return
        active = self._ports.window_left_hours(now) is not None
        if active == bool(s["window_seen"]):
            return

        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("UPDATE protocol_ladder SET window_seen = ? WHERE user_id = ? AND window_seen = ?",
                          (1 if active else 0, self.user_id, 0 if active else 1)).rowcount and not active:
                self._dm(tx, f"protocol:window_over:{_iso(now)[:16]}", WINDOW_OVER, now)
                self._event(tx, "window_over_praised", now)

        apply_transition(self._core, write=write)

    # ------------------------------------------------------------------ the message gate (before the model)

    def gate(self, user_id: str, text: str, now: datetime) -> str | None:
        """A fixed reply that ends the turn, or None (the message goes on as usual). Health, safety and emergencies always pass."""
        if user_id != self.user_id or not isinstance(text, str) or not text.strip():
            return None
        if self._ports.switch is not None:                       # another wearer starts and stops the program in plain words, at once
            if _START.fullmatch(text):
                return self._accept(now)
            if self.wants_it(text) and self._offered_at(now) is not None:
                return self._accept(now)
            if _STOP.fullmatch(text) and self._ports.enabled():
                self._ports.switch(False, now)
                self._remember()
                decision("protocol", "The wearer stopped the program.")
                return STOPPED
        if not self._ports.enabled():
            return None
        text = text.strip()
        try:
            return self._gate(text, now)
        except Exception:
            logger.exception("The protocol gate failed; the message goes on as usual.")
            return None

    def _gate(self, text: str, now: datetime) -> str | None:
        s = self.state()
        rung = int(s["rung"]) if s else 0
        if _bypass(text):
            return None
        if self._ports_quiet_review(now) and is_hard(text):
            return CALM_CHECK
        if rung >= 2 and is_request(text) and not _PLEASE.search(text):
            return ASK_PROPERLY
        if is_pushback(text):
            return self._rules_stand(now)
        return None

    def _ports_quiet_review(self, now: datetime) -> bool:
        """The 24 hours after the Sunday review (the wellbeing question)."""
        local = self._ports.local(now)
        days_back = (local.weekday() - 6) % 7
        review = local.replace(hour=REVIEW_AT.hour, minute=0, second=0, microsecond=0) - timedelta(days=days_back)
        if review > local:
            review -= timedelta(days=7)
        return local - review < timedelta(hours=24)

    def _rules_stand(self, now: datetime) -> str:
        """6b: one short reply restating the open item and that arguing changes nothing; the model never sees the turn."""
        try:
            left = self._ports.window_left_hours(now)
            if left is not None:
                item = f"your Penalty Window, about {max(1, round(left))} hours left"
            elif self._ports.open_lines() > 0:
                item = f"the {self._ports.open_lines()} lines you owe"
            elif self._ports.todays_task_open(now):
                item = "today's task"
            else:
                item = None
        except Exception:
            logger.exception("The open item could not be read; the general reply goes out.")
            item = None

        def write(tx: Transaction, _s: object) -> None:
            self._event(tx, "pushback_answered", now)

        apply_transition(self._core, write=write)
        return f"The rule stands: {item}. Arguing changes nothing." if item else RULES_STAND
