"""
lines/service.py

Lines (owner, 2026-11-14; brat taming B2; migration 066). Every confirmed incident gets lines: LINES_WARNING for a Warning-level incident,
LINES_WINDOW for one that opens or extends a Penalty Window, with a sentence that matches the rule broken. The wearer types them in the bot
DM; code counts them (no model): a line counts when it is the sentence exactly, ignoring case, spacing, a leading number ("12." / "12)")
and the closing full stop. Several lines per message, several messages per assignment; extra lines go to the next open assignment.

While lines are open (`open_lines`), the next planned hygiene break waits (exemptions/service.py) and, as release debt (roadmap B4), a token
cannot be spent on a release. A health need never waits for anything here (philosophy 3.9).

On paper (owner, 2026-11-14; migration 068): when `paper` is wired, the lines are written by hand and shown as a Chaster task ("Show: 20
handwritten lines: ..."; photo of the sheet with Chaster's code, community review). Verified -> done; rejected -> written again. Only one
Chaster task can be open, so a sheet waits for the slot (spot checks and recovery tasks); when it has waited FALLBACK_AFTER, typing the lines
in the DM counts too, so owed lines never hold hygiene forever.

Assigned from the Penalty Engine's own events, in the same transaction that consumes them (a consumer: only the payload is used):
`penalty_warning.recorded` and `extension.decision_recorded`. One assignment per incident, whatever replays.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Callable

from application.models import OutgoingMessage
from infrastructure.database import Database as CoreDatabase
from infrastructure.database import Transaction, apply_transition
from infrastructure.decision_log import decision
from infrastructure.outbox import DomainEvent, write_event
from infrastructure.time_format import iso as _iso
from infrastructure.time_format import parse_iso as _parse_iso
from application.models import ActionSpec
from notifications.queue import enqueue_in_transaction, get_waiting_keys, withdraw_in_transaction

from infrastructure.pass_errors import log_fallback, log_pass_failure

logger = logging.getLogger("ai_coach_keyholder.lines")

__all__ = ["LineService", "PaperPort", "get_lines_owed", "RELEASE_GROUP", "RELEASE_SENTENCE", "RELEASE_LINES", "LINES_WARNING", "LINES_WINDOW", "SENTENCES", "sentence_for", "normalize", "FALLBACK_AFTER"]

RATCHET_EXTRA_LINES = 10                # D254 (owner's ratchet, step 3): every set 10 lines longer
LINES_WARNING = 20              # owner, 2026-11-14
LINES_WINDOW = 40               # owner, 2026-11-14
RELEASE_GROUP = "RELEASE"          # owner, 2026-11-15 (earn the release): lines that earn a release, not a punishment
RELEASE_SENTENCE = "I am grateful to my keyholder for every release I earn."
RELEASE_LINES = 20
# Owner, 2026-11-16: half the lines at the beginner level (warning / window / release).
BEGINNER_LINES = {"warning": 10, "window": 20, "release": 10}


def _beginner(tx) -> bool:
    row = tx.fetch_one("SELECT current_mode FROM operating_mode_state WHERE id = 1")
    return row is not None and row["current_mode"] == "beginner"
SWATS_WITHIN = timedelta(hours=2)      # owner, 2026-11-16 (B1): the swats photo is due this long after the task is in Chaster
REQUEST_DISTINCT_WORDS = 15            # ...of which at least this many different words
REQUEST_MIN_WORDS = 30                 # B2: each of the written request's two answers (code counts words only)
RELEASE_OPTIONS = ("lines", "swats", "request")   # B2: his choice before a release, never the one he did last time
FALLBACK_AFTER = timedelta(hours=3)    # a sheet that waited this long for Chaster's task slot may be typed in the DM instead
# D238 (owner, 2026-12-18: "Yes, build it"; the numbers are Claude's): "Plug instead". The Deep Diver in while the bot runs its long-wear
# pattern, PLUG_SECONDS_PER_LINE of play per line, at most toy_control's MAX_MINUTES a session, one session a local day, the plug base
# photographed in a Chaster task (community review). Lines are paid only for time the toy actually played (pauses excluded) and only once the
# photo is verified; a rejected or removed photo, or no session within PLUG_WITHIN, brings the lines back unchanged (never a new incident).
PLUG_SECONDS_PER_LINE = 120
PLUG_WITHIN = timedelta(hours=24)
PLUG_TOLERANCE_SECONDS = 5             # a session that ended within this of its target ran its full time
# D221 (Claude, under the owner's 2026-12-17 mandate to tighten; he may veto it): owed lines that sit unwritten grow. An evaluated day with no
# line written while lines older than GROW_AFTER_DAYS are owed adds GROW_LINES to the newest such assignment, at most GROW_CAP per assignment.
GROW_AFTER_DAYS = 3
GROW_LINES = 10
GROW_CAP = 20


@dataclass(frozen=True, kw_only=True)
class PaperPort:
    chaster: object                                  # proof_checks.chaster_tasks.ChasterTasks (one lock, one task slot)
    lock_id: Callable[[datetime], str | None]
    halted: Callable[[], bool]
    slot_taken: Callable[[], bool]                   # an open spot check or recovery task
# Owner, 2026-11-15: the more submissive wording he approved (counts unchanged; an open assignment keeps its own sentence).
DEFAULT_SENTENCE = "I obey the rules my keyholder sets for me."
SENTENCES = {
    "HYGIENE_MISUSE": "My keyholder trusts me with my breaks, and I use them only for hygiene.",
    "CHECKIN_MISSED_FIRST": "I answer my keyholder on time, every time.",
    "CHECKIN_INSUFFICIENT": "I give my keyholder full and honest answers.",
    "CHECKIN_REPEATED_NONCOMPLIANCE": "I do not make my keyholder wait for me.",
    "DETECTION_UNANSWERED": "When my keyholder asks, I answer.",
    "EXEMPTION_OVERRIDE": "My keyholder's no is final, and I accept it.",
    "FALSE_REPORT": "I never lie to my keyholder about what I did.",
    "OBEDIENCE_TASK_MISSED": "I obey my keyholder without excuses.",
    "HYGIENE_PICTURE_MISSING": "I prove to my keyholder that I am locked again.",
    "RELEASE_WINDOW_OVERRUN": "I relock on time when my keyholder says so.",
    "EPISTEMIC_MISREPRESENTATION": "I am honest with my keyholder about my cage.",
    "FALSE_HEALTH_CLAIM": "I never use my health to escape my keyholder.",
    "SYSTEM_TAMPERING": "I never change my keyholder's system behind its back.",
    "CAGED_ORGASM": "I do not cum without my keyholder's permission.",
    "HYGIENE_LATE_SHORT": "I relock on time, every time.",
    "RESPECT": "I speak to my Mistress with respect.",                  # D186 (owner, 2026-12-12): a second insult within 7 days
}
# D241 (live, 2026-12-19: "Hiw many lines do I owe?" reached the model, which said he owed none): a question about owed lines is answered here,
# from the records, before any model. Whole messages only; "hiw"/"hpw" are the typos seen live.
_OWED_ASK = re.compile(r"(?:(?:sir|miss|mistress|ok|okay|so|and|hey)[\s,]+)*"
                       r"(?:(?:how|hiw|hpw|hw) (?:many|much) lines(?: do| have)? i(?: still)? (?:owe|have(?: left| to write| to do)?|got left|need to write)(?: you)?(?: now| still| left)?"
                       r"|what lines (?:do i (?:still )?owe|are (?:left|owed|open)|do i have(?: left)?)"
                       r"|(?:my|owed|open) lines|lines (?:owed|left)|do i (?:still )?owe (?:you )?(?:any )?lines"
                       r"|kolik (?:mam |dluzim )?(?:jeste )?radku(?: dluzim| mam)?)")
_PLUG_ASK = re.compile(r"((i want to |let me |can i )?pay )?(with )?(the |my )?plug( instead)?[.!?]?")      # D238: "plug instead" in the DM
# D293 (live, 2026-12-24): "I wanna start" while his plug set waited for its button got "What's on your mind?". Only with such a set in Chaster.
_START_ASK = re.compile(r"(?:(?:ok|okay|miss|mistress|so|hey|please|yes) )*(?:i(?:m| am)? )?(?:(?:wanna|want to|would like to|ready to|can i|let me|lets|let us|can we) )?"
                        r"(?:start|begin|ready|(?:its|it is) in)(?: (?:it|now|the plug(?: set| session)?|please|miss|mistress))*")
# D296 (live, 2026-12-24): "I have written the lines, and I'm ready for my task" got only the task's question; nothing had arrived, and the lines held a
# release without the wearer knowing.
_WRITTEN = re.compile(r"(?:^|[.!,;\n]\s*|\b(?:and|sir|miss|mistress|yes|hi|hello) )(?:i(?:'?ve| have)? (?:already |just |now |finally )?(?:written|wrote|write|typed|did|done|finished|completed)"
                      r"(?: out)?(?: all)?(?: of)?(?: (?:the|then|them|my|your|those|these|all))*(?: \d+)?(?: release)? lines"
                      r"|(?:the|my|your|all(?: the| my)?) lines are (?:all )?(?:done|written|finished|complete))\b", re.IGNORECASE)
CLAIM_LOOK_BACK = timedelta(hours=36)
_NUMBER = re.compile(r"^\s*\d{1,3}\s*[.):-]\s*")
_QUOTES = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


REQUEST_ASK = ("Write me a request, in two messages of at least 30 words each: first why you earned this release, then what you will do "
               "better this week. Name the release in the first one, so I know it's your request. I keep what you promise.")
# D330 (live, 2026-12-31): a long message about the day's plans was taken as "why you earned this release". The first part has to be about it.
_ABOUT_RELEASE = re.compile(r"\b(?:releas\w*|tokens?|earn\w*|deserv\w*|request\w*|reward\w*|cum|come for you|orgasm\w*|obe(?:y|yed|dien\w*)|behav\w*|(?:been|was|am|be) (?:so |very |a )?good"
                            r"|rules?|check-?ins?|my tasks?|every task|served?|denied|denial)\b", re.IGNORECASE)
_AFTER_RELEASE = timedelta(hours=48)
_OPTION_LABEL = {"lines": "Lines", "swats": "Swats instead", "request": "Written request"}


def plug_minutes_for(lines: int) -> int:
    """D238: the minutes one plug session pays for `lines` (2 a line, at most one session's MAX_MINUTES)."""
    from toy_control.session import MAX_MINUTES
    return max(1, min(MAX_MINUTES, lines * PLUG_SECONDS_PER_LINE // 60))


def _question(text: str) -> str:
    from infrastructure.text import plain_text
    t = plain_text(text).replace("'", "").replace("?", " ").replace("!", " ").replace(".", " ")
    return re.sub(r"\s+", " ", t).strip().lower()


def _where(row: dict) -> str:
    """D241: where a set stands, for the owed-lines answer."""
    if row.get("mode") == "swats":
        return " (as swats)"
    if row.get("mode") == "plug":
        return " (with the plug, same session)" if row.get("plug_with") else " (with the plug)"
    if row.get("mode") == "request":
        return " (as a written request)"
    if row.get("task_id"):
        return " (photo in, being reviewed)" if row.get("review_status") else " (in Chaster now)"
    return ""


def get_lines_owed(core: CoreDatabase, user_id: str) -> dict | None:
    """Read-only (D243, for the conversation's context): his open sets, where each stands, and when lines last counted. None: no lines ever."""
    with core.transaction() as tx:
        rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' ORDER BY created_at, rowid",
                                              (user_id,))]
        last = tx.fetch_one("SELECT MAX(progress_at) AS at FROM line_assignments WHERE user_id = ?", (user_id,))
        gone = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND rule_group_id = ? AND withdrawn_at IS NOT NULL "
                                              "ORDER BY created_at DESC, rowid DESC LIMIT 1", (user_id, RELEASE_GROUP))]
    before_release = [r for r in rows if r["rule_group_id"] == RELEASE_GROUP] or gone
    owed = [r for r in rows if (r["rule_group_id"] or "") != RELEASE_GROUP]
    return {"owed": sum(int(r["required"]) - int(r["done"]) for r in owed),
            "sets": [{"lines": int(r["required"]) - int(r["done"]), "sentence": r["sentence"], "where": _where(r).strip(" ()")} for r in owed],
            "release": [{"lines": int(r["required"]) - int(r["done"]), "sentence": r["sentence"], "asked": r["created_at"][:10],
                         "taken_back": r["withdrawn_at"] is not None} for r in before_release],
            "last_counted_at": last["at"] if last is not None else None}


def swats_for(lines: int) -> int:
    """B1 (owner, 2026-11-15): one light swat for every two lines."""
    return max(1, (lines + 1) // 2)


def sentence_for(rule_group_id: str | None) -> str:
    return SENTENCES.get(rule_group_id or "", DEFAULT_SENTENCE)


def normalize(line: str) -> str:
    text = _NUMBER.sub("", line.translate(_QUOTES)).strip().strip('"').strip()
    text = re.sub(r"\s+", " ", text).lower()
    return text.rstrip(".!").rstrip()


class LineService:
    def __init__(self, core: CoreDatabase, *, user_id: str) -> None:
        self._core = core
        self.user_id = user_id
        self.paper: PaperPort | None = None          # set by the wiring when Chaster tasks work (lines on paper)
        self.grow_on = False                         # D221: set by the wiring for the owner only (never another wearer)
        self._plug_ran_here: set[str] = set()                 # D323: sessions this process started (or has asked about)
        self.resting: Callable[[datetime], bool] = lambda now: False   # D290: on a health break no new sheet goes on Chaster
        self.toy = None                              # D238: toy_control.session.ToySessions, the owner's only ("Plug instead")
        self.toy_level: Callable[[], float] = lambda: 0.5
        self.zone = None                             # D238: his local zone (ZoneInfo), for "one plug session a day"; None: UTC
        self.clock: Callable[[], datetime] | None = None   # D238: the injected Clock's now(), for when a plug session ends (None: the press time)

    # ------------------------------------------------------------------ assignment (outbox consumers)

    def consumers(self) -> dict:
        """event type -> handler, for `build_consumer_registry(extra_consumers={"lines": ...})`."""
        return {
            "penalty_warning.recorded": lambda tx, event: self._assign(tx, event, LINES_WARNING),
            "extension.decision_recorded": lambda tx, event: self._assign(tx, event, LINES_WINDOW),
            "respect.repeated": lambda tx, event: self._assign(tx, event, LINES_WARNING),       # D186 (protocol/respect.py)
            "incident.withdrawn": self._withdraw,
            "daily_evaluation.completed": self._grow,                                            # D221
            "daily_evaluation.corrected": self._ungrow,                                          # D268
        }

    def _ungrow(self, tx: Transaction, event) -> None:
        """D268: a day corrected to a paused day never grew any lines, so what it added comes off again: only from an assignment still open as
        plain lines and not on Chaster (the task there names its count), and never below what is written."""
        for day in (event.payload or {}).get("days") or ():
            for g in tx.fetch_all("SELECT g.line_assignment_id AS id, g.added, a.required, a.done FROM line_growth g JOIN line_assignments a ON a.id = "
                                  "g.line_assignment_id WHERE g.user_id = ? AND g.local_date = ? AND a.status = 'open' AND a.mode IS NULL AND a.task_id IS NULL",
                                  (self.user_id, day["local_date"])):
                if int(g["required"]) - int(g["added"]) <= int(g["done"]):
                    continue
                tx.execute("UPDATE line_assignments SET required = required - ?, grown = MAX(0, COALESCE(grown, 0) - ?) WHERE id = ?",
                           (g["added"], g["added"], g["id"]))
                tx.execute("DELETE FROM line_growth WHERE user_id = ? AND local_date = ? AND line_assignment_id = ?", (self.user_id, day["local_date"], g["id"]))
                withdraw_in_transaction(tx, f"lines:grown:{day['local_date']}")
                decision("lines", "Lines a day had added came off: it was corrected to a paused day.", line_assignment_id=g["id"], local_date=day["local_date"])

    def _grow(self, tx: Transaction, event) -> None:
        """D221: after an evaluated day with no line written (typed, a sheet photo sent, a sheet verified), while lines he was told about
        GROW_AFTER_DAYS or more days ago are still owed, the newest such assignment grows by GROW_LINES (at most GROW_CAP in all). Never on a
        paused day (vacation, no lock, plans) or a day a health opening or health exemption ran: a health need never costs. A day grows once.
        Only an assignment that is plain lines, not on Chaster right now (the task there names its count) and not release lines."""
        if not self.grow_on or not self.enabled(tx):
            return
        payload = event.payload or {}
        if payload.get("paused") or not payload.get("local_date"):
            return
        day = date.fromisoformat(payload["local_date"])
        # Local midnight is 23:00 or 22:00 UTC in Prague; from 22:00 is the earlier of the two, so the window only ever favours him.
        lo = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(hours=2)
        lo_s, hi_s = _iso(lo), _iso(event.occurred_at)
        try:
            from exemptions.service import determine_health_cover_in_transaction
            if determine_health_cover_in_transaction(tx, self.user_id, lo_s, hi_s):
                return
        except Exception:
            logger.exception("Whether a health need covered the day could not be read; the lines do not grow.")
            return
        from health_break.service import health_break_between_in_transaction
        if health_break_between_in_transaction(tx, self.user_id, lo_s, hi_s):
            return                                               # D290
        from silence.service import silence_between_in_transaction
        if silence_between_in_transaction(tx, self.user_id, lo_s, hi_s):
            return                                               # D312
        if tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND progress_at >= ? AND progress_at <= ? LIMIT 1",
                        (self.user_id, lo_s, hi_s)):
            return
        stale_before = _iso(lo - timedelta(days=GROW_AFTER_DAYS - 1))
        rows = tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND COALESCE(rule_group_id, '') != ? "
                            "AND created_at < ? ORDER BY created_at DESC, rowid DESC", (self.user_id, RELEASE_GROUP, stale_before))
        waiting = get_waiting_keys(tx, [f"lines:{r['incident_id']}" for r in rows])
        rows = [r for r in rows if f"lines:{r['incident_id']}" not in waiting]
        target = next((r for r in rows if r["mode"] is None and r["task_id"] is None and int(r["grown"] or 0) < GROW_CAP), None)
        if target is None:
            return
        add = min(GROW_LINES, GROW_CAP - int(target["grown"] or 0))
        if not tx.execute("INSERT OR IGNORE INTO line_growth (user_id, local_date, line_assignment_id, added, created_at) VALUES (?, ?, ?, ?, ?)",
                          (self.user_id, day.isoformat(), target["id"], add, hi_s)).rowcount:
            return
        tx.execute("UPDATE line_assignments SET required = required + ?, grown = COALESCE(grown, 0) + ? WHERE id = ?", (add, add, target["id"]))
        owed = tx.fetch_one("SELECT COALESCE(SUM(required - done), 0) AS n FROM line_assignments WHERE user_id = ? AND status = 'open' "
                            "AND COALESCE(rule_group_id, '') != ?", (self.user_id, RELEASE_GROUP))["n"]
        write_event(tx, DomainEvent(event_type="lines.grown", source_module="lines", occurred_at=event.occurred_at,
                                    payload={"line_assignment_id": target["id"], "local_date": day.isoformat(), "added": add}))
        enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:grown:{day.isoformat()}", now=event.occurred_at,
                               text=(f"No lines written on {day.strftime('%A')}, so \"{target['sentence']}\" grew by {add}. {int(owed)} lines owed now. "
                                     "One sheet a day stops them growing."))
        decision("lines", "Owed lines grew: a day passed with none written.", line_assignment_id=target["id"], local_date=day.isoformat(), added=add)

    def _withdraw(self, tx: Transaction, event) -> None:
        """Owner, 2026-11-29: lines for a withdrawn incident are dropped (closed as done, `withdrawn_at` set, never written). A sheet already
        on Chaster is taken back by the next `paper_tick`."""
        incident_id = event.payload.get("incident_id")
        if not incident_id:
            return
        row = tx.fetch_one("SELECT id FROM line_assignments WHERE incident_id = ? AND status = 'open'", (incident_id,))
        if row is None:
            return
        tx.execute("UPDATE line_assignments SET status = 'done', withdrawn_at = ?, completed_at = ? WHERE id = ? AND status = 'open'",
                   (_iso(event.occurred_at), _iso(event.occurred_at), row["id"]))
        self._leave_session(tx, row["id"])
        write_event(tx, DomainEvent(event_type="lines.withdrawn", source_module="lines", occurred_at=event.occurred_at,
                                    payload={"line_assignment_id": row["id"], "incident_id": incident_id}))
        enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:withdrawn:{row['id']}", now=event.occurred_at,
                               immediate=True, text="The incident was withdrawn, so those lines are dropped. Nothing to write.")
        decision("lines", "Lines dropped: their incident was withdrawn.", line_assignment_id=row["id"], incident_id=incident_id)

    def drop_withdrawn(self, assignment_id: str, *, now: datetime) -> bool:
        """Claude's `lines-drop-withdrawn` (live, 2026-12-02): an open assignment whose incident IS withdrawn is dropped the way `_withdraw`
        drops it. False when there is no such assignment, or its incident still counts."""
        from trust_manager.repository import get_withdrawn_incidents_in_transaction

        def write(tx: Transaction, _s: object) -> bool:
            row = tx.fetch_one("SELECT incident_id FROM line_assignments WHERE id = ? AND user_id = ? AND status = 'open'", (assignment_id, self.user_id))
            if row is None or not row["incident_id"] or not get_withdrawn_incidents_in_transaction(tx, [row["incident_id"]]):
                return False
            self._withdraw(tx, SimpleNamespace(payload={"incident_id": row["incident_id"]}, occurred_at=now))
            return True

        return bool(apply_transition(self._core, write=write))

    ratchet_level: Callable[[Transaction], int] = staticmethod(lambda tx: 0)   # D254: the ratchet's step, read in the consumer's transaction

    # Owner, 2026-11-16 (features/): `enabled(tx)` is the wearer's "lines" switch, read in the consumer's transaction.
    enabled: Callable[[Transaction], bool] = staticmethod(lambda tx: True)

    def _assign(self, tx: Transaction, event, required: int) -> None:
        incident_id = event.payload.get("incident_id")
        if not incident_id or not self.enabled(tx):
            return
        # Live, 2026-12-02 06:25: the withdrawal was consumed before the warning it withdrew, and 20 lines were assigned for nothing.
        from trust_manager.repository import get_withdrawn_incidents_in_transaction
        if get_withdrawn_incidents_in_transaction(tx, [incident_id]):
            decision("lines", "No lines: the incident was already withdrawn.", incident_id=incident_id)
            return
        punish = getattr(self, "punish", None)                   # D253: the keyholder may choose another punishment (trial)
        if punish is not None:
            if required == LINES_WARNING:
                if punish.choose_for_warning_in_transaction(tx, incident_id, event.occurred_at) != "lines":
                    return
            else:
                punish.toy_free_in_transaction(tx, incident_id, event.occurred_at)
        if _beginner(tx):
            required = BEGINNER_LINES["warning"] if required == LINES_WARNING else BEGINNER_LINES["window"]
        try:
            if self.ratchet_level(tx) >= 3:
                required += RATCHET_EXTRA_LINES                      # D254: the owner's ratchet, step 3
        except Exception:
            log_fallback(logger, "The ratchet step could not be read; the lines stay as they are.")
        rule = event.payload.get("rule_group_id")
        sentence = sentence_for(rule)
        line_id = str(uuid.uuid4())
        done = tx.execute("INSERT OR IGNORE INTO line_assignments (id, user_id, incident_id, rule_group_id, sentence, required, done, status, created_at) "
                          "VALUES (?, ?, ?, ?, ?, ?, 0, 'open', ?)", (line_id, self.user_id, incident_id, rule, sentence, required,
                                                                      _iso(event.occurred_at))).rowcount
        if not done:
            return
        write_event(tx, DomainEvent(event_type="lines.assigned", source_module="lines", occurred_at=event.occurred_at,
                                    payload={"line_assignment_id": line_id, "incident_id": incident_id, "required": required}))
        how = ("by hand on paper. A Chaster task will ask for a photo of the sheet with Chaster's code" if self.paper is not None
               else "one per line, here in our chat")
        enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:{incident_id}", now=event.occurred_at,
                               text=(f"Lines: write this {required} times, {how}:\n\"{sentence}\"\n"
                                     "Until they're done, your next planned hygiene break and any release wait. A health need never waits.\n"
                                     f"Or, your choice: {swats_for(required)} light swats instead"
                                     + (f", or the Deep Diver in for {plug_minutes_for(required)} minutes (Plug instead)." if self.toy is not None
                                        else ".")),
                               actions=self._choice_buttons(line_id))
        decision("lines", f"{required} lines assigned for a confirmed incident.", incident_id=incident_id, rule_group_id=rule)

    # ------------------------------------------------------------------ reads

    def get_set_finished_since(self, user_id: str, since: str | None) -> bool:
        """Read-only (D234): a whole set of lines (one sentence's lines) was finished at or after `since` (ISO; None: ever). D239 (live,
        2026-12-18 23:10): a set dropped because its incident was withdrawn was never written and earns nothing."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND status = 'done' AND completed_at IS NOT NULL "
                                "AND withdrawn_at IS NULL "
                                "AND completed_at >= ? AND COALESCE(rule_group_id, '') != ? LIMIT 1",
                                (user_id, since or "", RELEASE_GROUP)) is not None

    def open_lines(self, user_id: str) -> int:
        """How many lines are still owed (0 when none). Live, 2026-11-30: lines assigned at 05:28 held his hygiene at 06:40 although their
        notice waited for the morning until 07:00. Lines count only once he has been told: while their notice is still queued they hold nothing."""
        with self._core.transaction() as tx:
            owed = tx.fetch_all("SELECT incident_id, required - done AS n FROM line_assignments WHERE user_id = ? AND status = 'open' "
                                "AND COALESCE(rule_group_id, '') != ?", (user_id, RELEASE_GROUP))
            waiting = get_waiting_keys(tx, [f"lines:{r['incident_id']}" for r in owed])
        return sum(int(r["n"]) for r in owed if f"lines:{r['incident_id']}" not in waiting)             # release lines are not owed consequences: they never hold hygiene or count as debt

    def get_lines_between(self, start, end) -> list[dict]:
        """Work queue Q4 (weekly review): assignments created on local dates start..end (UTC dates are close enough for a weekly count)."""
        with self._core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all("SELECT required, done, status FROM line_assignments WHERE user_id = ? AND substr(created_at, 1, 10) "
                                                  "BETWEEN ? AND ? AND COALESCE(rule_group_id, '') != ? AND withdrawn_at IS NULL",
                                                  (self.user_id, start.isoformat(), end.isoformat(), RELEASE_GROUP))]

    def get_release_lines_waiting(self) -> dict | None:
        """Owner, 2026-11-25: the open release lines still to write (none submitted and in review), or None."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT id, sentence, required, done, created_at, review_status FROM line_assignments WHERE user_id = ? AND "
                               "rule_group_id = ? AND status = 'open' AND mode IS NULL ORDER BY created_at DESC LIMIT 1", (self.user_id, RELEASE_GROUP))
        if row is None or (row["review_status"] is not None and row["review_status"] != "rejected"):
            return None
        return dict(row)

    def drop_release_lines(self, now: datetime) -> int:
        """D284 (live, 2026-12-23): a release is planned already, earned another way (a workout, a token given back), so the lines still open for
        it earn nothing any more: they are taken back. A photo being judged, or a plug set that has begun, stays."""
        waiting = ("user_id = ? AND rule_group_id = ? AND status = 'open' AND plug_seconds IS NULL AND (review_status IS NULL OR review_status = 'rejected')")
        with self._core.transaction() as tx:
            if tx.fetch_one(f"SELECT 1 FROM line_assignments WHERE {waiting}", (self.user_id, RELEASE_GROUP)) is None:
                return 0

        def write(tx: Transaction, _s: object) -> int:
            ids = [r["id"] for r in tx.fetch_all(f"SELECT id FROM line_assignments WHERE {waiting}", (self.user_id, RELEASE_GROUP))]
            for line_id in ids:
                tx.execute("UPDATE line_assignments SET status = 'done', withdrawn_at = ?, completed_at = ? WHERE id = ?", (_iso(now), _iso(now), line_id))
                write_event(tx, DomainEvent(event_type="lines.withdrawn", source_module="lines", occurred_at=now,
                                            payload={"line_assignment_id": line_id, "incident_id": None}))
            return len(ids)

        dropped = int(apply_transition(self._core, write=write) or 0)
        if dropped:
            decision("lines", "Release lines taken back: the release is planned already.", sets=dropped)
        return dropped

    def assign_release(self, since: str, now: datetime) -> bool:
        """Earn the release (owner, 2026-11-15): RELEASE_LINES release lines, unless some were assigned since `since` (the last spent token).
        True when they were assigned now. On paper like any lines when `paper` is wired."""
        def write(tx: Transaction, _s: object) -> bool:
            if tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND rule_group_id = ? AND created_at >= ?",
                            (self.user_id, RELEASE_GROUP, since)) is not None:
                return False
            line_id, key = str(uuid.uuid4()), f"release:{uuid.uuid4()}"
            count = BEGINNER_LINES["release"] if _beginner(tx) else RELEASE_LINES      # owner, 2026-11-16: fewer at the beginner level
            allowed, default = self._release_choices(tx)
            tx.execute("INSERT INTO line_assignments (id, user_id, incident_id, rule_group_id, sentence, required, done, status, created_at, mode) "
                       "VALUES (?, ?, ?, ?, ?, ?, 0, 'open', ?, ?)", (line_id, self.user_id, key, RELEASE_GROUP, RELEASE_SENTENCE, count,
                                                                   _iso(now), None if default == "lines" else default))
            write_event(tx, DomainEvent(event_type="lines.assigned", source_module="lines", occurred_at=now,
                                        payload={"line_assignment_id": line_id, "incident_id": key, "required": count}))
            how = ("by hand on paper. A Chaster task will ask for a photo of the sheet" if self.paper is not None else "one per line, here in our chat")
            if default == "lines":
                text = (f"A release is within reach, but you earn it first: write this {count} times, {how}:\n"
                        f"\"{RELEASE_SENTENCE}\"\nOnce they're verified, your release is planned.")
            else:
                text = f"A release is within reach, but you earn it first. Lines were last time, so: {REQUEST_ASK}"
            if tx.fetch_one("SELECT 1 FROM release_offers WHERE user_id = ? AND outcome = 'opened' AND closed_at >= ? LIMIT 1",
                            (self.user_id, _iso(now - _AFTER_RELEASE))) is not None:
                text = "This is about your next release, not the one you just had: you have another token saved. " + text
            others = [o for o in allowed if o != default]
            enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:{key}", now=now,
                                   text=text + (" Or choose another way below." if others else ""),
                                   actions=tuple(ActionSpec(action_id=f"lines:{o}:{line_id}", label=_OPTION_LABEL[o]) for o in others))
            return True

        done = apply_transition(self._core, write=write)
        if done:
            decision("lines", "Release lines assigned: a token is ready, the release waits for them.")
        return bool(done)

    def _release_choices(self, tx: Transaction) -> tuple[tuple[str, ...], str]:
        """B2: the options before a release (never the one done last time) and the default (lines, or the written request after lines)."""
        last = tx.fetch_one("SELECT mode FROM line_assignments WHERE user_id = ? AND rule_group_id = ? AND status = 'done' AND withdrawn_at IS NULL "
                            "ORDER BY completed_at DESC, rowid DESC LIMIT 1", (self.user_id, RELEASE_GROUP))
        last_mode = None if last is None else (last["mode"] or "lines")
        allowed = tuple(o for o in RELEASE_OPTIONS if o != last_mode)
        return allowed, ("lines" if "lines" in allowed else "request")

    def get_promises_between(self, start: str, end: str) -> list[str]:
        """Read-only (B2, the Sunday review): what he wrote he would do better, in written requests completed in [start, end)."""
        with self._core.transaction() as tx:
            return [r["request_better"] for r in tx.fetch_all(
                "SELECT request_better FROM line_assignments WHERE user_id = ? AND mode = 'request' AND status = 'done' AND completed_at >= ? "
                "AND completed_at < ? ORDER BY completed_at", (self.user_id, start, end)) if r["request_better"]]

    # ------------------------------------------------------------------ his choice: swats (B1) or the written request (B2)

    def _choice_buttons(self, line_id: str) -> tuple:
        buttons = (ActionSpec(action_id=f"lines:swats:{line_id}", label="Swats instead"),)
        if self.toy is not None:
            buttons += (ActionSpec(action_id=f"lines:plug:{line_id}", label="Plug instead"),)
        return buttons

    def press(self, *, user_id: str, row_id: str, action: str, now: datetime):
        if user_id != self.user_id:
            return "That button isn't for you."
        if action in ("plugrun", "plugstop", "plugpause", "pluggo", "plugend"):
            return self._plug_button(row_id, action, now)
        if action == "plugall":                               # D321: "Pay with the plug" from the owed-lines answer
            return self._pay_with_plug(now)
        if action == "next":                                  # D246: "Into Chaster now" from the owed-lines answer
            return self._next_by_wearer(row_id, now)
        if action not in ("swats", "request", "lines", "plug"):
            return "That button isn't for you."
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ? AND user_id = ?", (row_id, user_id))
            allowed = self._release_choices(tx)[0] if row is not None and row["rule_group_id"] == RELEASE_GROUP else ("lines", "swats", "plug")
        if row is None or row["status"] != "open":
            return "Those lines are already done."
        mode = None if action == "lines" else action
        if action not in allowed or (row["mode"] or None) == mode:
            return "That choice isn't open for these."
        if action == "swats" and self.paper is None:          # bug fix 2026-11-16: swats need a Chaster task, or they could never be done
            return "Swats need a Chaster task, and Chaster tasks aren't available right now. The lines stand."
        if action == "plug" and (self.paper is None or self.toy is None):
            return "Plug instead needs a Chaster task and the bot running your Deep Diver, and one of them isn't available right now. The lines stand."
        with self._core.transaction() as tx:
            lead = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ?", (row["plug_with"],)) if row["plug_with"] else None
            joins = self._session_with_room(tx, row_id) if action == "plug" else None
        session = lead or row                                 # D320: a set added to another's session starts and ends with it
        if session["mode"] == "plug" and session["plug_seconds"] is not None and not session["plug_finished_at"]:
            return "Your plug session for these has started. Finish it first."
        if row["task_id"] and self.paper is not None:
            try:
                current = self.paper.chaster.current_task(row["lock_id"])
                if current is not None and current.get("id") == row["task_id"]:
                    self.paper.chaster.unassign(row["lock_id"])
            except Exception:
                logger.exception("The old lines task could not be taken back in Chaster.")

        def write(tx: Transaction, _s: object) -> bool:
            done = tx.execute("UPDATE line_assignments SET mode = ?, mode_chosen_at = ?, task_id = NULL, review_status = NULL, "
                              "plug_target_seconds = NULL, plug_seconds = NULL, plug_finished_at = NULL, plug_with = ? "
                              "WHERE id = ? AND status = 'open'", (mode, _iso(now), joins, row_id)).rowcount
            if done:
                self._leave_session(tx, row_id)
                write_event(tx, DomainEvent(event_type="lines.mode_chosen", source_module="lines", occurred_at=now,
                                            payload={"line_assignment_id": row_id, "mode": action}))
            return bool(done)

        if not apply_transition(self._core, write=write):
            return "That choice isn't open for these."
        decision("lines", "He chose how to pay his lines.", line_assignment_id=row_id, mode=action)
        left = row["required"] - row["done"]
        if lead is not None:
            self._refresh_session(lead["id"], now)
        if joins is not None:
            return self._joined_text(joins, now)
        if action == "swats":
            return (f"Swats instead: {swats_for(left)} light swats with your hand, each counted aloud with \"Thank you\". Red skin, never bruises; "
                    "stop if anything feels wrong. A Chaster task will ask for a photo of the skin only; you have 2 hours once it's there.")
        if action == "request":
            return REQUEST_ASK
        if action == "plug":
            minutes = plug_minutes_for(left)
            more = "" if minutes * 60 >= left * PLUG_SECONDS_PER_LINE else " One session pays at most 45 lines; the rest come in the next one."
            # D246 (owner, 2026-12-19: "Ensure that I can do the plug instead ... without having access to you"): the plug set goes on Chaster
            # now when it can (an unwritten sheet there steps aside); otherwise as soon as the slot frees.
            try:
                now_in = self.put_next(row_id, now) is None
            except Exception:
                logger.exception("The plug set could not be put on Chaster now; the next pass tries again.")
                now_in = False
            if now_in:
                return (f"Plug instead: the Deep Diver in for {minutes} minutes while I run it, 2 minutes for every line.{more} The task is in "
                        "Chaster now: lube, put it in, send the photo of the plug base there, then press \"It's in: run it\". Stop whenever you "
                        "need: you're paid for the time it ran. Only at home and alone, one plug session a day. Pain or a health need: Stop, "
                        "nothing counts against you. If it makes you come, that's a caged orgasm like any other.")
            return (f"Plug instead: the Deep Diver in for {minutes} minutes while I run it, 2 minutes for every line.{more} Only at home and "
                    "alone, never instead of a workout, and one plug session a day. A Chaster task will ask for a photo of the plug base only; "
                    "then press \"It's in: run it\". Use lube. Pain or a health need: press Stop, nothing counts against you. If it makes you "
                    "come, that's a caged orgasm like any other.")
        return f"Lines it is: \"{row['sentence']}\" {left} times."

    # D320 (owner, 2026-12-29: "Yes, build it"): sets paid in ONE plug session. The lead set holds the Chaster task and the session's clock; the
    # sets added to it point at it (`plug_with`) and hold neither. Joined only before the session began, while the lead's lines leave room.

    def _session_rows(self, tx: Transaction, lead_id: str) -> list[dict]:
        """The open sets one session pays, the smallest first (so stopping early still finishes a set)."""
        return [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode = 'plug' AND "
                                              "(id = ? OR plug_with = ?) ORDER BY required - done, created_at, rowid", (self.user_id, lead_id, lead_id))]

    def _session_lines(self, tx: Transaction, lead_id: str) -> int:
        return sum(int(r["required"]) - int(r["done"]) for r in self._session_rows(tx, lead_id))

    def _session_with_room(self, tx: Transaction, row_id: str) -> str | None:
        """The waiting plug set whose session has not begun and is not full yet, or None."""
        for r in tx.fetch_all("SELECT id FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode = 'plug' AND plug_with IS NULL "
                              "AND plug_seconds IS NULL AND id != ? ORDER BY task_id IS NULL, created_at, rowid", (self.user_id, row_id)):
            lines = self._session_lines(tx, r["id"])
            if lines * PLUG_SECONDS_PER_LINE // 60 < plug_minutes_for(10_000):
                return r["id"]
        return None

    def _leave_session(self, tx: Transaction, lead_id: str) -> None:
        """The lead set is paid another way or gone: the first set added to it leads now."""
        added = [r["id"] for r in tx.fetch_all("SELECT id FROM line_assignments WHERE plug_with = ? AND status = 'open' ORDER BY created_at, rowid", (lead_id,))]
        for i, row_id in enumerate(added):
            tx.execute("UPDATE line_assignments SET plug_with = ? WHERE id = ?", (added[0] if i else None, row_id))

    def _refresh_session(self, lead_id: str, now: datetime) -> bool:
        """A waiting session gained or lost a set: its Chaster task names the new minutes. A photo already in keeps its task. True: in Chaster."""
        with self._core.transaction() as tx:
            lead = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ? AND status = 'open' AND mode = 'plug'", (lead_id,))
            minutes = plug_minutes_for(self._session_lines(tx, lead_id)) if lead is not None else 0
        if lead is None or lead["plug_seconds"] is not None:
            return False
        if lead["task_id"] and not self.yield_sheet(lead["lock_id"], lead["task_id"], now):
            apply_transition(self._core, write=lambda tx, _s: tx.execute(
                "UPDATE line_assignments SET plug_target_seconds = ? WHERE id = ? AND plug_seconds IS NULL", (minutes * 60, lead_id)))
            return True
        try:
            return self.put_next(lead_id, now) is None
        except Exception:
            logger.exception("The plug session could not be put on Chaster now; the next pass tries again.")
            return False

    def _pay_with_plug(self, now: datetime):
        """D321 (owner, 2026-12-29: "I just use the plug for how long I want and it will reduce the number of lines from the ones that have the least
        amount of them"): one session over his owed sets, smallest first, as many as MAX_MINUTES can pay. He stops when he likes; the time it ran
        pays. Not taken: release lines, swats and written requests he chose, and a sheet whose photo is in."""
        if self.paper is None or self.toy is None:
            return "Paying with the plug needs a Chaster task and the bot running your Deep Diver, and one of them isn't available right now."
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND COALESCE(rule_group_id, '') != ? "
                                                  "AND (mode IS NULL OR mode = 'plug') ORDER BY required - done, created_at, rowid", (self.user_id, RELEASE_GROUP))]
            taken = self._plug_day_taken(tx, now)
        if any(r["plug_seconds"] is not None and not r["plug_finished_at"] for r in rows):
            return "Your plug session has started. Finish it first."
        if taken:
            return "One plug session a day, and you've had today's. Tomorrow."
        over = {r["id"] for r in rows if r["plug_seconds"] is not None}                    # ran, waits for its photo's review
        rows = [r for r in rows if r["id"] not in over and r["plug_with"] not in over]
        free = []
        for r in rows:                                                                     # an unwritten sheet steps aside; a photo in keeps its place
            if r["mode"] is None and r["task_id"] and not self.yield_sheet(r["lock_id"], r["task_id"], now):
                continue
            free.append(r)
        if not free:
            return "There are no lines the plug can pay right now."
        lead = next((r for r in free if r["task_id"] and r["mode"] == "plug"), free[0])     # a plug task already in Chaster stays the session's
        full = plug_minutes_for(10_000) * 60 // PLUG_SECONDS_PER_LINE
        chosen, lines = [], 0
        for r in [lead] + [r for r in free if r["id"] != lead["id"]]:
            if lines >= full:
                break
            chosen.append(r)
            lines += int(r["required"]) - int(r["done"])
        picked = {r["id"] for r in chosen}

        def write(tx: Transaction, _s: object) -> None:
            for r in free:
                mode, joined = ("plug", None if r["id"] == lead["id"] else lead["id"]) if r["id"] in picked else (None, None)
                if (r["mode"], r["plug_with"]) == (mode, joined):
                    continue
                tx.execute("UPDATE line_assignments SET mode = ?, mode_chosen_at = ?, plug_with = ? WHERE id = ? AND status = 'open'",
                           (mode, _iso(now), joined, r["id"]))
                if r["mode"] != mode:
                    write_event(tx, DomainEvent(event_type="lines.mode_chosen", source_module="lines", occurred_at=now,
                                                payload={"line_assignment_id": r["id"], "mode": mode or "lines"}))

        apply_transition(self._core, write=write)
        decision("lines", "He pays his lines with the plug, the smallest set first.", sets=len(chosen), lines=lines)
        in_chaster = self._refresh_session(lead["id"], now)
        text = (f"Pay with the plug: 2 minutes for every line, for as long as you want, up to {plug_minutes_for(lines)} minutes. The smallest set goes "
                "first, and what you don't pay stays owed. ")
        if not in_chaster:
            return text + "The Chaster task comes as soon as the slot there is free."
        return OutgoingMessage(text=text + "The task is in Chaster: lube, put it in, send the photo of the plug base there, then press the button. Press Stop "
                                           "when you've had enough. Pain or a health need: Stop, nothing counts against you.",
                               actions=(ActionSpec(action_id=f"lines:plugrun:{lead['id']}", label="It's in: run it"),))

    def _joined_text(self, lead_id: str, now: datetime) -> str:
        in_chaster = self._refresh_session(lead_id, now)
        with self._core.transaction() as tx:
            lines, sets = self._session_lines(tx, lead_id), len(self._session_rows(tx, lead_id))
        minutes = plug_minutes_for(lines)
        paid = minutes * 60 // PLUG_SECONDS_PER_LINE
        more = f" That pays {paid} of the {lines}; the rest stay owed." if paid < lines else ""
        where = ("The task is in Chaster: lube, put it in, send the photo of the plug base there, then press \"It's in: run it\"." if in_chaster
                 else "The Chaster task comes as soon as it can: one plug session a day.")
        return (f"Added to your plug session: {minutes} minutes for {'both' if sets == 2 else f'all {sets}'} sets, one photo.{more} {where} Stop whenever "
                "you need: you're paid for the time it ran, the smallest set first. Pain or a health need: Stop, nothing counts against you.")

    def _offer_cut_off_session(self, now: datetime) -> None:
        """D323: a plug session the bot's restart (a crash, the PC off) cut off: what played is kept, and he gets the button for the rest, once."""
        if self.toy is None:
            return
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode = 'plug' AND "
                                                  "task_id IS NOT NULL AND plug_seconds IS NOT NULL AND plug_finished_at IS NULL", (self.user_id,))]
        for row in rows:
            if row["id"] in self._plug_ran_here:
                continue
            self._plug_ran_here.add(row["id"])
            played = float(row["plug_seconds"] or 0)
            left = max(1, round((float(row["plug_target_seconds"] or 0) - played) / 60))
            apply_transition(self._core, write=lambda tx, _s, row=row, played=played, left=left: enqueue_in_transaction(
                tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:plug_cut:{row['id']}:{row['task_id']}:{round(played)}", now=now,
                actions=(ActionSpec(action_id=f"lines:plugrun:{row['id']}", label=f"Go on ({left} min)"),
                         ActionSpec(action_id=f"lines:plugend:{row['id']}", label="That's enough")),
                text=(f"Your plug session was cut off because I went down. The {int(played // 60)} minutes that ran are saved. "
                      "Go on with the rest, or leave it at that.")))

    def _plug_ahead_of_sheet(self, now: datetime) -> None:
        if self.toy is None:
            return
        with self._core.transaction() as tx:
            if self._plug_day_taken(tx, now):
                return
            plug = tx.fetch_one("SELECT id FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode = 'plug' AND task_id IS NULL "
                                "AND plug_with IS NULL ORDER BY created_at, rowid LIMIT 1", (self.user_id,))
            held = tx.fetch_all("SELECT mode, review_status FROM line_assignments WHERE user_id = ? AND status = 'open' AND task_id IS NOT NULL",
                                (self.user_id,))
        if plug is None or any(h["mode"] is not None for h in held if h["review_status"] is None):
            return
        why = self.put_next(plug["id"], now)
        if why is not None:
            logger.info("A plug set could not go ahead of the sheet yet: %s", why)

    def _next_by_wearer(self, row_id: str, now: datetime) -> str:
        """D246: he puts a set he has written (or chosen to pay otherwise) on Chaster now, without Claude."""
        why = self.put_next(row_id, now)
        if why is None:
            return "It's in Chaster now. Send the photo there."
        if "already in Chaster" in why:
            return "That set is already in Chaster."
        if "written request" in why:
            return "That set is paid by a written request, here in our chat."
        if "photo is in" in why or "can't step aside" in why:
            return "The sheet in Chaster already has its photo in, so it keeps its place. Yours goes in once that review ends."
        if "no plug set today" in why:
            return "Today's plug session already ran. That set goes in tomorrow."
        return "Chaster's task slot is busy right now. It goes in as soon as it's free."

    def owed_message(self, user_id: str) -> OutgoingMessage:
        """D246: the owed-lines answer with a button per set: into Chaster now, plug or swats instead, so he needs nobody to arrange it."""
        text = self.owed_text(user_id)
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND COALESCE(rule_group_id, '') != ? "
                                                  "ORDER BY created_at, rowid", (user_id, RELEASE_GROUP))]
        actions = []
        if self.toy is not None and self.paper is not None and any(r["mode"] in (None, "plug") for r in rows):
            actions.append(ActionSpec(action_id=f"lines:plugall:{rows[0]['id']}", label="Pay with the plug"))       # D321: one button for all sets
        for i, r in enumerate(rows[:6], start=1):
            if self.paper is not None and not r["task_id"] and r["mode"] != "request" and not r["plug_with"]:
                actions.append(ActionSpec(action_id=f"lines:next:{r['id']}", label=f"Set {i}: into Chaster now"))
            if self.paper is not None and r["mode"] != "swats":
                actions.append(ActionSpec(action_id=f"lines:swats:{r['id']}", label=f"Set {i}: swats instead"))
            if self.paper is not None and r["mode"] in ("plug", "swats"):      # D320: a choice is never a trap
                actions.append(ActionSpec(action_id=f"lines:lines:{r['id']}", label=f"Set {i}: write it instead"))
        if rows and actions:
            text = "\n".join(f"{i}. {line[2:]}" if line.startswith("- ") else line
                             for i, line in zip([0] + list(range(1, len(rows) + 1)), text.split("\n")))
        return OutgoingMessage(text=text, actions=tuple(actions))

    def owed_text(self, user_id: str) -> str:
        """D241: what he owes, set by set, from the records (read-only)."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' ORDER BY created_at, rowid",
                                                  (user_id,))]
        owed = [r for r in rows if (r["rule_group_id"] or "") != RELEASE_GROUP]
        release = [r for r in rows if (r["rule_group_id"] or "") == RELEASE_GROUP]
        if not rows:
            return "You owe no lines right now."
        out = []
        if owed:
            out.append(f"You owe {sum(int(r['required']) - int(r['done']) for r in owed)} lines:")
            out += [f"- {int(r['required']) - int(r['done'])} x \"{r['sentence']}\"{_where(r)}" for r in owed]
        for r in release:
            out.append(f"Release lines: {int(r['required']) - int(r['done'])} x \"{r['sentence']}\"{_where(r)}")
        return "\n".join(out)

    # ------------------------------------------------------------------ D238: plug instead

    def _plug_by_message(self, user_id: str, now: datetime) -> OutgoingMessage | None:
        """"plug instead" or "pay with the plug" in the DM: the same as the button (D321). None when nothing is owed (an ordinary message)."""
        with self._core.transaction() as tx:
            if tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND status = 'open' AND COALESCE(rule_group_id, '') != ?",
                            (user_id, RELEASE_GROUP)) is None:
                return None
        reply = self._pay_with_plug(now)
        return reply if isinstance(reply, OutgoingMessage) else OutgoingMessage(text=reply)

    def _plug_waiting_message(self, user_id: str, now: datetime) -> OutgoingMessage | None:
        """D293: his plug set is in Chaster and has not run: the button that starts it. None otherwise (an ordinary message)."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode = 'plug' AND task_id IS NOT NULL "
                               "AND plug_target_seconds IS NOT NULL AND plug_finished_at IS NULL ORDER BY created_at, rowid LIMIT 1", (user_id,))
            if row is None or self._plug_day_taken(tx, now, other_than=row["id"]):
                return None
        if getattr(self.toy, "running", lambda: False)():
            return None
        minutes = max(1, round((float(row["plug_target_seconds"]) - float(row["plug_seconds"] or 0.0)) / 60))
        return OutgoingMessage(text=f"Your plug set is waiting in Chaster: {minutes} minutes. Lube, put it in, send the photo of the plug base there, then press the button.",
                               actions=(ActionSpec(action_id=f"lines:plugrun:{row['id']}", label="It's in: run it"),))

    def _local_day(self, now: datetime) -> str:
        return (now.astimezone(self.zone) if self.zone is not None else now.astimezone(timezone.utc)).date().isoformat()

    def _plug_day_taken(self, tx: Transaction, now: datetime, *, other_than: str | None = None) -> bool:
        """A plug session already reached the toy today for another assignment (or another task of this one)."""
        return tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND plug_day = ? AND id != ? LIMIT 1",
                            (self.user_id, self._local_day(now), other_than or "")) is not None

    def _plug_button(self, row_id: str, action: str, now: datetime):
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ? AND user_id = ?", (row_id, self.user_id))
            day_taken = row is not None and self._plug_day_taken(tx, now, other_than=row_id)
            lines = self._session_lines(tx, row_id)
        if row is None or row["status"] != "open" or row["mode"] != "plug":
            return "There's no plug set waiting for this."
        if action == "plugstop":
            return "Stopped. You're paid for the time it ran." if self.toy is not None and self.toy.stop() else "Nothing is running."
        if action == "plugend":                                        # D323: the cut-off session ends with what it played
            if getattr(self.toy, "running", lambda: False)():
                return "It's running. Press Stop to end it."
            if row["plug_seconds"] is None or row["plug_finished_at"]:
                return "There's no session to end."

            def end(tx: Transaction, finished: bool, at: datetime) -> dict | None:
                tx.execute("UPDATE line_assignments SET plug_finished_at = ? WHERE id = ? AND status = 'open' AND mode = 'plug'", (_iso(at), row_id))
                fresh = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ?", (row_id,))
                return dict(fresh) if fresh is not None else None

            self._plug_session_ended(end, finished=True, at=now)
            return "Fine. You're paid for the time it ran."
        if action == "plugpause":
            if self.toy is None or not self.toy.pause():
                return "Nothing is running."
            return OutgoingMessage(text="Paused: the toy is off, and the clock waits with it.", actions=self._plug_buttons(row_id, paused=True))
        if action == "pluggo":
            if self.toy is None or not self.toy.resume():
                return "Nothing is paused."
            return OutgoingMessage(text="Running again.", actions=self._plug_buttons(row_id))
        # plugrun: "It's in: run it" (also "Try again" after the toy could not be reached)
        if self.toy is None:
            return "I can't run the toy for you."
        if not row["task_id"] or not row["plug_target_seconds"]:
            return "Your plug set isn't in Chaster yet. Wait for its task, then send the photo of the plug base."
        if row["plug_finished_at"]:
            return "This plug session is over. Its photo decides the rest."
        if row["plug_day"] != self._local_day(now) and day_taken:     # a Try again of today's own session is fine
            return "One plug session a day, and you've had today's. Tomorrow."
        target = float(row["plug_target_seconds"]) if row["plug_seconds"] is not None else plug_minutes_for(lines) * 60.0   # D320: as the sets stand
        left_s = max(0.0, target - float(row["plug_seconds"] or 0.0))
        minutes = max(1.0, left_s / 60)
        toy, played_before = self.toy, float(row["plug_seconds"] or 0.0)

        reached: list[bool] = []                     # the toy's played_seconds() belongs to this run only once it reached the toy

        def add_played(tx: Transaction, finished: bool, at: datetime) -> dict | None:
            played = float(getattr(toy, "played_seconds", lambda: 0.0)() or 0.0) if reached else 0.0
            tx.execute("UPDATE line_assignments SET plug_seconds = ?, plug_finished_at = CASE WHEN ? THEN ? ELSE plug_finished_at END, "
                       "progress_at = CASE WHEN ? > 0 THEN ? ELSE progress_at END WHERE id = ? AND status = 'open' AND mode = 'plug'",
                       (played_before + played, 1 if finished else 0, _iso(at), played, _iso(at), row_id))
            fresh = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ?", (row_id,))
            return dict(fresh) if fresh is not None else None

        def started() -> None:
            reached.append(True)

            def write(tx: Transaction, _s: object) -> None:
                tx.execute("UPDATE line_assignments SET plug_day = ?, plug_seconds = COALESCE(plug_seconds, 0), plug_target_seconds = ? WHERE id = ?",
                           (self._local_day(now), round(target), row_id))
                withdraw_in_transaction(tx, f"lines:sheet:{row_id}:{row['task_id']}")       # D322: "press the button" held by quiet hours is past
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:plug_started:{row_id}:{_iso(now)}", now=now,
                                       immediate=True, actions=self._plug_buttons(row_id),
                                       text=("Connected to your Deep Diver: you should have felt a short buzz. If you didn't, press Stop and "
                                             "check the toy and Intiface."))
            apply_transition(self._core, write=write)

        def progress(played: float) -> None:
            """D323: saved as it plays, so a crash or a restart keeps it."""
            apply_transition(self._core, write=lambda tx, _s: tx.execute(
                "UPDATE line_assignments SET plug_seconds = ? WHERE id = ? AND status = 'open' AND mode = 'plug' AND plug_finished_at IS NULL",
                (played_before + played, row_id)))

        def when() -> datetime:
            return self.clock() if self.clock is not None else now

        def done() -> None:
            self._plug_session_ended(add_played, finished=True, at=when())

        def problem(_text: str) -> None:
            self._plug_session_ended(add_played, finished=False, at=when())

        if not toy.start(minutes, "alone", profile="wear", base=self.toy_level(), on_problem=problem, on_done=done, on_started=started, on_progress=progress):
            return "The toy is already running."
        self._plug_ran_here.add(row_id)
        decision("lines", "The bot is running the Deep Diver for a plug set.", line_assignment_id=row_id, minutes=round(minutes, 1))
        return OutgoingMessage(text=f"Running it for {round(minutes)} minutes. I decide how strong and when. Do your homework or watch something; "
                                    "Pause stops the clock, Stop ends it.", actions=self._plug_buttons(row_id))

    @staticmethod
    def _plug_buttons(row_id: str, *, paused: bool = False) -> tuple:
        first = ActionSpec(action_id=f"lines:pluggo:{row_id}", label="Continue") if paused else \
            ActionSpec(action_id=f"lines:plugpause:{row_id}", label="Pause")
        return (first, ActionSpec(action_id=f"lines:plugstop:{row_id}", label="Stop"))

    def _plug_session_ended(self, add_played, *, finished: bool, at: datetime) -> None:
        """On the toy's thread: what played is recorded; a finished session (time up or Stop) is paid once its photo is verified."""
        def write(tx: Transaction, _s: object) -> None:
            row = add_played(tx, finished, at)
            if row is None:
                return
            if not finished:
                left = max(1, round((float(row["plug_target_seconds"] or 0) - float(row["plug_seconds"] or 0)) / 60))
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:plug_problem:{row['id']}:{_iso(at)}", now=at,
                                       immediate=True, actions=(ActionSpec(action_id=f"lines:plugrun:{row['id']}", label=f"Try again ({left} min)"),),
                                       text=("I couldn't reach your Deep Diver (Intiface open on the PC, the toy on and near it?). Fix that and "
                                             "press Try again; the time it already ran counts."))
                return
            if row["review_status"] == "verified":
                self._pay_plug(tx, row, at)
            else:
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:plug_ended:{row['id']}:{_iso(at)}", now=at,
                                       immediate=True, text=(f"Plug session over: {int(float(row['plug_seconds'] or 0) // 60)} minutes. "
                                                             "The lines are paid once the plug photo is verified."))

        apply_transition(self._core, write=write)
        decision("lines", "A plug session ended." if finished else "A plug session could not reach the toy.")

    def _pay_plug(self, tx: Transaction, row: dict, now: datetime) -> None:
        """Verified photo and a finished session: the lines the toy's time paid come off (2 minutes a line), the smallest set first. D320: what is
        left is plain lines again, his to pay as he likes (owner, 2026-12-29: five left over sat locked to the plug)."""
        pool = int(float(row["plug_seconds"] or 0) + PLUG_TOLERANCE_SECONDS) // PLUG_SECONDS_PER_LINE
        total, finished, open_left, buttons = 0, 0, 0, ()
        for r in self._session_rows(tx, row["id"]):
            owed = int(r["required"]) - int(r["done"])
            paid = min(owed, pool)
            pool, total, complete = pool - paid, total + paid, paid >= owed
            tx.execute("UPDATE line_assignments SET done = done + ?, status = ?, completed_at = ?, progress_at = CASE WHEN ? > 0 THEN ? ELSE progress_at END, "
                       "mode = CASE WHEN ? THEN mode ELSE NULL END, task_id = NULL, plug_with = NULL, "
                       "plug_target_seconds = NULL, plug_seconds = NULL, plug_finished_at = NULL, review_status = ? WHERE id = ? AND status = 'open'",
                       (paid, "done" if complete else "open", _iso(now) if complete else None, paid, _iso(now), 1 if complete else 0,
                        "verified" if complete else None, r["id"]))
            if complete:
                finished += 1
                write_event(tx, DomainEvent(event_type="lines.completed", source_module="lines", occurred_at=now,
                                            payload={"line_assignment_id": r["id"], "mode": "plug", "verified": True}))
            else:
                open_left += owed - paid
                buttons = buttons or self._choice_buttons(r["id"])
            decision("lines", "A plug set was paid.", line_assignment_id=r["id"], lines=paid, complete=complete)
        text = f"Plug set verified: {total} lines paid."
        if open_left:
            done_too = f" {finished} set{'s are' if finished > 1 else ' is'} done;" if finished else ""
            text += f"{done_too} {open_left} lines are still owed. Write them, or choose something else for them."
        else:
            text += " That set is done." if finished == 1 else f" {'Both' if finished == 2 else f'All {finished}'} sets are done."
        enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:plug_paid:{row['id']}:{_iso(now)}", now=now,
                               immediate=True, text=text, actions=buttons)

    def _plug_back_to_lines(self, row: dict, now: datetime, why: str) -> None:
        """D238: a plug set not done or not accepted: the lines come back unchanged (minus nothing), no new incident."""
        if self.toy is not None and row.get("plug_seconds") is not None and not row.get("plug_finished_at"):
            try:
                self.toy.stop()
            except Exception:
                logger.exception("The toy could not be stopped.")
        try:
            current = self.paper.chaster.current_task(row["lock_id"])
            if current is not None and current.get("id") == row["task_id"]:
                self.paper.chaster.unassign(row["lock_id"])
        except Exception:
            logger.exception("The plug task could not be taken back in Chaster.")

        def write(tx: Transaction, _s: object) -> None:
            sets = self._session_rows(tx, row["id"])
            for r in sets:
                tx.execute("UPDATE line_assignments SET mode = NULL, task_id = NULL, review_status = NULL, plug_target_seconds = NULL, "
                           "plug_seconds = NULL, plug_finished_at = NULL, plug_with = NULL WHERE id = ? AND status = 'open'", (r["id"],))
                write_event(tx, DomainEvent(event_type="lines.mode_chosen", source_module="lines", occurred_at=now,
                                            payload={"line_assignment_id": r["id"], "mode": "lines", "why": why}))
            if sets:
                back = (f"\"{row['sentence']}\" {row['required'] - row['done']} times." if len(sets) == 1 else
                        f"{sum(r['required'] - r['done'] for r in sets)} in {len(sets)} sets.")
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:plug_back:{row['id']}:{row['task_id']}", now=now,
                                       immediate=True, actions=self._choice_buttons(row["id"]),
                                       text=f"Your plug set was {why}, so the lines are back: {back}")

        apply_transition(self._core, write=write)
        decision("lines", "Plug set not accepted: back to lines.", line_assignment_id=row["id"], why=why)

    def _take_request(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """B2: an open written request takes his answers (at least REQUEST_MIN_WORDS words each); a shorter message is an ordinary one."""
        words = text.split()
        if len(words) < REQUEST_MIN_WORDS or len({w.lower().strip(".,!?;:\"'") for w in words}) < REQUEST_DISTINCT_WORDS:
            return None                                       # bug fix 2026-11-16: a pasted sentence repeated 20 times is not a request

        def write(tx: Transaction, _s: object):
            row = tx.fetch_one("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode = 'request' ORDER BY created_at LIMIT 1",
                               (user_id,))
            if row is None:
                return None
            if not row["request_why"]:
                if _ABOUT_RELEASE.search(text) is None:
                    return None                       # an ordinary message: the conversation answers it
                tx.execute("UPDATE line_assignments SET request_why = ? WHERE id = ?", (text[:2000], row["id"]))
                return "why"
            tx.execute("UPDATE line_assignments SET request_better = ?, done = required, status = 'done', completed_at = ?, progress_at = ? "
                       "WHERE id = ? AND status = 'open'", (text[:2000], _iso(now), _iso(now), row["id"]))
            write_event(tx, DomainEvent(event_type="lines.completed", source_module="lines", occurred_at=now,
                                        payload={"line_assignment_id": row["id"], "mode": "request"}))
            return "done"

        step = apply_transition(self._core, write=write)
        if step is None:
            return None
        if step == "why":
            return OutgoingMessage(text="Noted: that's why you earned your release. Now the second part of your request: what will you do better this week? At least 30 words.")
        decision("lines", "A written request before a release was completed.")
        return OutgoingMessage(text=("Your request for your next release is accepted, and I'll hold you to what you wrote. I'll offer it when it's ready; "
                                     "you don't have to use it then, the token stays yours."))

    def release_done_since(self, since: str) -> bool:
        """Read-only: release lines assigned since `since` and completed."""
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND rule_group_id = ? AND created_at >= ? AND status = 'done' AND withdrawn_at IS NULL",
                                (self.user_id, RELEASE_GROUP, since)) is not None

    def get_open_assignments(self, user_id: str) -> list[dict]:
        with self._core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all("SELECT id, sentence, required, done FROM line_assignments WHERE user_id = ? AND status = 'open' "
                                                  "ORDER BY created_at, rowid", (user_id,))]

    # ------------------------------------------------------------------ D296: "I have written the lines"

    def written_claim(self, user_id: str, text: str) -> str | None:
        """They say the lines are written while a set is open: what is missing. None: they say no such thing, or nothing is open."""
        said = (text or "").replace("\u2019", "'")
        if user_id != self.user_id or len(said) > 200 or "?" in said or _WRITTEN.search(said) is None:
            return None
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode IS NULL ORDER BY created_at, rowid",
                                                  (user_id,))]
        if not rows:
            return None
        if self.paper is not None:
            if any(r["review_status"] for r in rows):
                return "Your photo of the lines is in. They count once it's verified."
            return ("Lines count once the photo of the handwritten sheet is verified: send it in the Chaster task with the lines." if any(r["task_id"] for r in rows)
                    else "Good, keep the sheet. The lines go into Chaster as soon as the task slot is free; send the photo there, and they count once it's verified.")
        return ("The lines haven't reached me, so they don't count yet. Write them here in our chat, one per line; several messages are fine:\n"
                + "\n".join(f"- {int(r['required']) - int(r['done'])} x \"{r['sentence']}\"" for r in rows))

    def answer_missed_claim(self, now: datetime) -> int:
        """Such a message that got an answer without a word about the lines (an older version, a failure) gets it once, by itself."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT id, created_at, role, content FROM conversation_messages WHERE created_at >= ? ORDER BY created_at, rowid",
                                                  (_iso(now - CLAIM_LOOK_BACK),))]
            last = tx.fetch_one("SELECT MAX(progress_at) AS at FROM line_assignments WHERE user_id = ?", (self.user_id,))["at"]
        for r in reversed(rows):
            if r["role"] != "user" or _parse_iso(r["created_at"]) > now - timedelta(minutes=5) or (last is not None and last >= r["created_at"]):
                continue
            told = self.written_claim(self.user_id, r["content"] or "")
            if told is None:
                continue
            if any(a["role"] == "assistant" and a["created_at"] >= r["created_at"] and re.search(r"\blines\b", a["content"] or "", re.IGNORECASE) for a in rows):
                return 0

            def write(tx: Transaction, _s: object, key=r["id"]) -> bool:
                if tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND status = 'open' AND created_at < ?", (self.user_id, r["created_at"])) is None:
                    return False                                # what is open now came after they said it
                return bool(enqueue_in_transaction(tx, user_id=self.user_id, kind="settings", dedupe_key=f"lines:claimed:{key}", now=now,
                                                   text=f"You told me you had written your lines, and I should have answered that. {told}"))

            if apply_transition(self._core, write=write):
                decision("lines", "A message about written lines had got no answer; it gets one now.")
                return 1
            return 0
        return 0

    # ------------------------------------------------------------------ on paper (Chaster task)

    def _typing_allowed(self, user_id: str, now: datetime) -> bool:
        """Typing counts when the oldest owed sheet has waited FALLBACK_AFTER for Chaster's task slot without getting a task."""
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT created_at, task_id FROM line_assignments WHERE user_id = ? AND status = 'open' AND mode IS NULL "
                               "ORDER BY created_at, rowid LIMIT 1", (user_id,))
        return row is not None and row["task_id"] is None and now - _parse_iso(row["created_at"]) >= FALLBACK_AFTER

    def is_lines_task(self, task_id: str | None) -> bool:
        """For the community review watch: a sheet's review is decided here, never as a rejected verification photo."""
        if not task_id:
            return False
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM line_assignments WHERE task_id = ?", (task_id,)) is not None

    def has_open_task(self) -> bool:
        with self._core.transaction() as tx:
            return tx.fetch_one("SELECT 1 FROM line_assignments WHERE user_id = ? AND status = 'open' AND task_id IS NOT NULL",
                                (self.user_id,)) is not None

    def paper_tick(self, now: datetime) -> None:
        """Reads the open sheet's task, or puts the oldest owed sheet on Chaster when the slot is free."""
        port = self.paper
        if port is None:
            return
        self._take_back_withdrawn(now)
        self._offer_cut_off_session(now)
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' ORDER BY created_at, rowid",
                                                  (self.user_id,))]
        if not rows:
            return
        # B2: a written request never goes on Chaster. D320: nor does a set added to another's plug session.
        rows = [r for r in rows if r.get("mode") != "request" and not r.get("plug_with")]
        if not rows:
            return
        # Owner, 2026-11-30 ("give me those two lines tasks into chaster so I can complete them"): a sheet whose photo is in (under the
        # community vote) no longer holds the next one back; only a sheet still waiting for its photo does.
        with_task = [r for r in rows if r["task_id"]]
        for r in with_task:
            self._read_sheet(r, now)
        if with_task:
            with self._core.transaction() as tx:
                after = [dict(r) for r in tx.fetch_all(f"SELECT task_id, review_status, status FROM line_assignments WHERE id IN "
                                                       f"({','.join('?' * len(with_task))})", tuple(r["id"] for r in with_task))]
            # A sheet still waiting for its photo holds the slot; one that just came back (rejected, taken off) is asked for next pass.
            if any(a["status"] == "open" and (a["task_id"] is None or a["review_status"] is None) for a in after):
                self._plug_ahead_of_sheet(now)               # D246: a plug set he chose doesn't wait behind a sheet he hasn't written
                return
            with self._core.transaction() as tx:
                rows = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND task_id IS NULL "
                                                      "AND COALESCE(mode, '') != 'request' AND plug_with IS NULL ORDER BY created_at, rowid", (self.user_id,))]
            if not rows:
                return
        # D238: a plug set waits for tomorrow once today's plug session ran, or while the bot can't run the toy; the rest go in order.
        with self._core.transaction() as tx:
            plug_today = self._plug_day_taken(tx, now)
        rows = [r for r in rows if r.get("mode") != "plug" or (self.toy is not None and not plug_today)]
        if not rows:
            return
        lock_id = port.lock_id(now)
        if lock_id is None or port.halted() or port.slot_taken() or port.chaster.current_task(lock_id) is not None:
            return
        if self.resting(now):
            return
        self._put_on_chaster(rows[0], lock_id, now)

    def put_next(self, assignment_id: str, now: datetime) -> str | None:
        """Claude's `lines-next` (D240, live 2026-12-19: he had already written the fifth set by hand): this owed set goes on Chaster now. A
        sheet in Chaster with no photo yet steps aside (still owed, it comes back in its turn); one whose photo is in keeps its place. Returns
        None when done, else why not."""
        port = self.paper
        if port is None:
            return "lines on paper are not wired"
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ? AND user_id = ? AND status = 'open'", (assignment_id, self.user_id))
            waiting = [dict(r) for r in tx.fetch_all("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND task_id IS NOT NULL "
                                                      "AND id != ?", (self.user_id, assignment_id))]
        if row is None:
            return "no open lines with that id"
        row = dict(row)
        if row["task_id"]:
            return "that set is already in Chaster"
        if row["mode"] == "request":
            return "that set is paid by a written request"
        if row["plug_with"]:
            return self.put_next(row["plug_with"], now)          # D320: its session's task
        if row["mode"] == "plug":                     # D245 (live, 2026-12-19): a plug set can go first too, once a day, with the toy wired
            with self._core.transaction() as tx:
                taken = self._plug_day_taken(tx, now)
            if self.toy is None or taken:
                return "no plug set today (the toy isn't wired, or today's plug session already ran)"
        lock_id = port.lock_id(now)
        if lock_id is None or port.halted() or port.slot_taken():
            return "Chaster's task slot isn't free (no lock, halted, or a spot check or recovery task)"
        if any(o["review_status"] is None and o["mode"] is not None for o in waiting):
            return "another task is in Chaster (a plug or swats set waiting for its photo)"
        for other in waiting:
            if other["review_status"] is None and not self.yield_sheet(other["lock_id"], other["task_id"], now):
                return "the sheet in Chaster can't step aside (its photo is in, or Chaster refused)"
        if port.chaster.current_task(lock_id) is not None:
            return "another task is in Chaster"
        self._put_on_chaster(row, lock_id, now)
        decision("lines", "Claude put a set of lines on Chaster next.", line_assignment_id=assignment_id)
        return None

    def _put_on_chaster(self, row: dict, lock_id: str, now: datetime) -> None:
        port = self.paper
        left = row["required"] - row["done"]
        with self._core.transaction() as tx:
            plug_minutes = plug_minutes_for(self._session_lines(tx, row["id"]) or left)
        if row.get("mode") == "swats":
            text = f"{swats_for(left)} light hand swats, counted aloud. Photo of the skin only."
        elif row.get("mode") == "plug":
            text = f"Plug set: the Deep Diver in for {plug_minutes} minutes while the bot runs it. Photo of the plug base only."
        else:
            text = f"{left} handwritten lines: \"{row['sentence']}\" Photo of the sheet only."
        task_id = port.chaster.assign(lock_id, text[:200])

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE line_assignments SET lock_id = ?, task_id = ?, task_assigned_at = ?, review_status = NULL, "
                       "plug_target_seconds = CASE WHEN mode = 'plug' THEN CASE WHEN plug_seconds IS NULL THEN ? ELSE plug_target_seconds END ELSE plug_target_seconds END "
                       "WHERE id = ? AND status = 'open'", (lock_id, task_id, _iso(now), plug_minutes * 60, row["id"]))
            if row.get("mode") == "plug":
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:sheet:{row['id']}:{task_id}", now=now,
                                       actions=(ActionSpec(action_id=f"lines:plugrun:{row['id']}", label="It's in: run it"),),
                                       text=(f"Your plug set is in Chaster: {plug_minutes} minutes with the Deep Diver in, at home and alone. "
                                             "Lube, put it in, send the photo of the plug base in the Chaster task, then press the button. "
                                             "Within 24 hours, or the lines come back."))
            write_event(tx, DomainEvent(event_type="lines.sheet_assigned", source_module="lines", occurred_at=now,
                                        payload={"line_assignment_id": row["id"]}))
            # Owner, 2026-12-06 (too many DMs; chose "Lines 'back in Chaster' too"): a sheet going into Chaster sends nothing, Chaster shows
            # it. Swats keep their DM: their 2 hours start now.
            if row.get("mode") == "swats":
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:sheet:{row['id']}:{task_id}", now=now,
                                       text=(f"Your swats are in Chaster now: {swats_for(left)} light swats, counted aloud, then a photo of the skin "
                                             "only, within 2 hours."))

        apply_transition(self._core, write=write)
        decision("lines", "A sheet of lines was put on Chaster as a task.", line_assignment_id=row["id"], lines=left)

    def _take_back_withdrawn(self, now: datetime) -> None:
        """A withdrawn assignment's sheet still on Chaster comes off the lock (owner, 2026-11-29)."""
        with self._core.transaction() as tx:
            rows = [dict(r) for r in tx.fetch_all("SELECT id, lock_id, task_id FROM line_assignments WHERE user_id = ? AND withdrawn_at IS NOT NULL "
                                                  "AND task_id IS NOT NULL", (self.user_id,))]
        for row in rows:
            try:
                if not self.paper.halted():
                    current = self.paper.chaster.current_task(row["lock_id"])
                    if current is not None and current.get("id") == row["task_id"]:
                        self.paper.chaster.unassign(row["lock_id"])
            except Exception:
                logger.exception("A withdrawn sheet could not be taken back in Chaster; tried again later.")
                continue

            def write(tx: Transaction, _s: object, _id=row["id"]) -> None:
                if tx.execute("UPDATE line_assignments SET task_id = NULL WHERE id = ? AND withdrawn_at IS NOT NULL", (_id,)).rowcount:
                    write_event(tx, DomainEvent(event_type="lines.sheet_taken_back", source_module="lines", occurred_at=now,
                                                payload={"line_assignment_id": _id}))

            apply_transition(self._core, write=write)
            decision("lines", "A withdrawn sheet was taken off Chaster.", line_assignment_id=row["id"])

    def yield_sheet(self, lock_id: str, task_id: str | None, now: datetime) -> bool:
        """Owner, 2026-11-30 ("make it go ahead of the lines"): the open sheet in Chaster steps aside for a task he started, when nothing has
        been submitted for it yet. Its lines stay owed (and keep holding a planned hygiene break and a release); it goes back to Chaster when
        the slot is free again. True when the slot is free now."""
        port = self.paper
        if port is None or not task_id:
            return False
        with self._core.transaction() as tx:
            row = tx.fetch_one("SELECT * FROM line_assignments WHERE user_id = ? AND status = 'open' AND task_id = ?", (self.user_id, task_id))
        if row is None:
            return False
        try:
            if port.chaster.task_entry(lock_id, task_id) is not None:
                return False                                 # a photo is in for it: it stays
            port.chaster.unassign(lock_id)
        except Exception:
            logger.exception("The lines sheet could not step aside.")
            return False

        def write(tx: Transaction, _s: object) -> None:
            tx.execute("UPDATE line_assignments SET lock_id = NULL, task_id = NULL, task_assigned_at = NULL WHERE id = ? AND task_id = ?", (row["id"], task_id))
            write_event(tx, DomainEvent(event_type="lines.sheet_yielded", source_module="lines", occurred_at=now,
                                        payload={"line_assignment_id": row["id"]}))
            # Owner, 2026-12-06 (too many DMs; chose "Lines step-aside notices"): stepping aside sends nothing.

        apply_transition(self._core, write=write)
        decision("lines", "A lines sheet stepped aside for a task he started.", line_assignment_id=row["id"])
        return True

    def _read_sheet(self, row: dict, now: datetime) -> None:
        port = self.paper
        entry = port.chaster.task_entry(row["lock_id"], row["task_id"])
        if entry is None:
            current = port.chaster.current_task(row["lock_id"])
            if current is not None and current.get("id") == row["task_id"]:
                if row.get("mode") == "swats" and row["task_assigned_at"] and now > _parse_iso(row["task_assigned_at"]) + SWATS_WITHIN:
                    self._swats_back_to_lines(row, now, "not done in 2 hours")
                elif self._plug_overdue(row, now):
                    self._plug_back_to_lines(row, now, "not done in 24 hours")
                return                                       # still open, nothing submitted yet
            status = "removed"
        elif entry.get("status") == "removed":
            status = "removed"
        else:
            review = entry.get("peerVerification") if isinstance(entry.get("peerVerification"), dict) else {}
            status = review.get("status")
        if row.get("mode") == "plug":
            self._read_plug(row, status, now)
            return
        if status not in ("verified", "rejected", "removed"):
            if row.get("mode") == "swats" and entry is None and row["task_assigned_at"] and now > _parse_iso(row["task_assigned_at"]) + SWATS_WITHIN:
                self._swats_back_to_lines(row, now, "not done in 2 hours")
                return
            if status != row["review_status"]:
                self._set_review(row["id"], status, now)
            return
        if row.get("mode") == "swats" and status != "verified":
            self._swats_back_to_lines(row, now, "rejected" if status == "rejected" else "taken off")
            return
        if status == "verified":
            def write(tx: Transaction, _s: object) -> bool:
                done = tx.execute("UPDATE line_assignments SET done = required, status = 'done', completed_at = ?, review_status = 'verified', "
                                  "progress_at = ? WHERE id = ? AND status = 'open'", (_iso(now), _iso(now), row["id"])).rowcount
                if done:
                    write_event(tx, DomainEvent(event_type="lines.completed", source_module="lines", occurred_at=now,
                                                payload={"line_assignment_id": row["id"], "verified": True}))   # D149: Honesty
                    enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:verified:{row['id']}", now=now, immediate=True,
                                           text="Your sheet of lines was verified. That's done.")
                return bool(done)

            if apply_transition(self._core, write=write):
                decision("lines", "A sheet of lines was verified.", line_assignment_id=row["id"])
            return

        def reset(tx: Transaction, _s: object) -> None:
            # Rejected or taken off the lock: still owed; a new sheet is asked for when the slot is free again.
            tx.execute("UPDATE line_assignments SET task_id = NULL, review_status = ? WHERE id = ? AND status = 'open'", (status, row["id"]))
            write_event(tx, DomainEvent(event_type="lines.sheet_not_accepted", source_module="lines", occurred_at=now,
                                        payload={"line_assignment_id": row["id"], "status": status}))
            if status == "rejected":
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:rejected:{row['id']}:{row['task_id']}", now=now,
                                       immediate=True, text="Your sheet of lines was rejected. Write them again; a new task follows.")

        apply_transition(self._core, write=reset)
        decision("lines", "A sheet of lines was not accepted; a new one will be asked for.", line_assignment_id=row["id"], status=status)

    def _plug_overdue(self, row: dict, now: datetime) -> bool:
        """D238: a plug set whose session for this task never reached the toy within PLUG_WITHIN (plug_seconds is set once it does)."""
        return (row.get("mode") == "plug" and row.get("plug_seconds") is None and bool(row.get("task_assigned_at"))
                and now > _parse_iso(row["task_assigned_at"]) + PLUG_WITHIN)

    def _read_plug(self, row: dict, status: str | None, now: datetime) -> None:
        """D238: the plug photo's review. Rejected or removed: the lines come back (a running session stops). Verified: paid once the session
        is over (or now, when it already is). No session within PLUG_WITHIN: the lines come back."""
        if status in ("rejected", "removed"):
            self._plug_back_to_lines(row, now, "rejected" if status == "rejected" else "taken off")
            return
        if self._plug_overdue(row, now):
            self._plug_back_to_lines(row, now, "not done in 24 hours")
            return
        if status == "verified" and row.get("plug_finished_at"):
            def write(tx: Transaction, _s: object) -> None:
                fresh = tx.fetch_one("SELECT * FROM line_assignments WHERE id = ? AND status = 'open' AND mode = 'plug'", (row["id"],))
                if fresh is not None and fresh["plug_finished_at"]:
                    self._pay_plug(tx, dict(fresh), now)
            apply_transition(self._core, write=write)
            return
        if status != row["review_status"]:
            self._set_review(row["id"], status, now)

    def _swats_back_to_lines(self, row: dict, now: datetime, why: str) -> None:
        """B1: swats not done or not accepted: the lines come back unchanged, no new incident."""
        try:
            current = self.paper.chaster.current_task(row["lock_id"])
            if current is not None and current.get("id") == row["task_id"]:
                self.paper.chaster.unassign(row["lock_id"])
        except Exception:
            logger.exception("The swats task could not be taken back in Chaster.")

        def write(tx: Transaction, _s: object) -> None:
            if tx.execute("UPDATE line_assignments SET mode = NULL, task_id = NULL, review_status = NULL WHERE id = ? AND status = 'open'",
                          (row["id"],)).rowcount:
                write_event(tx, DomainEvent(event_type="lines.mode_chosen", source_module="lines", occurred_at=now,
                                            payload={"line_assignment_id": row["id"], "mode": "lines", "why": why}))
                enqueue_in_transaction(tx, user_id=self.user_id, kind="lines", dedupe_key=f"lines:swats_back:{row['id']}:{row['task_id']}", now=now,
                                       immediate=True, text=f"Your swats were {why}, so the lines are back: \"{row['sentence']}\" "
                                                            f"{row['required'] - row['done']} times.")

        apply_transition(self._core, write=write)
        decision("lines", "Swats not accepted: back to lines.", line_assignment_id=row["id"], why=why)

    def _set_review(self, row_id: str, status: str | None, now: datetime) -> None:
        def write(tx: Transaction, _s: object) -> None:
            # D221: a photo sent in (under review) is lines written that day.
            tx.execute("UPDATE line_assignments SET review_status = ?, progress_at = CASE WHEN ? IS NULL THEN progress_at ELSE ? END WHERE id = ?",
                       (status, status, _iso(now), row_id))

        apply_transition(self._core, write=write)

    async def paper_loop(self, clock, *, interval_seconds: float = 120.0) -> None:
        import asyncio
        while True:
            try:
                await asyncio.to_thread(self.paper_tick, clock.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                log_pass_failure(logger, "The lines-on-paper pass failed; it continues.")
            await asyncio.sleep(interval_seconds)

    # ------------------------------------------------------------------ the wearer writes them (in the DM: no paper, or the fallback)

    def take(self, user_id: str, text: str, now: datetime) -> OutgoingMessage | None:
        """Counts the lines in a DM. None when nothing is owed or the message holds no line at all (then it is an ordinary message)."""
        if user_id != self.user_id or not text:
            return None
        if _OWED_ASK.fullmatch(_question(text)):
            return self.owed_message(user_id)
        request = self._take_request(user_id, text, now)
        if request is not None:
            return request
        if self.toy is not None and _PLUG_ASK.fullmatch(text.strip().lower()):
            return self._plug_by_message(user_id, now)
        if self.toy is not None and _START_ASK.fullmatch(_question(text).replace(",", " ").replace("  ", " ")):
            waiting = self._plug_waiting_message(user_id, now)
            if waiting is not None:
                return waiting
        written = [normalize(line) for line in text.splitlines() if line.strip()]
        if not written:
            return None
        if self.paper is not None and not self._typing_allowed(user_id, now):
            owed = {normalize(r["sentence"]) for r in self.get_open_assignments(user_id)}
            if any(w in owed for w in written):
                return OutgoingMessage(text="Lines go on paper: write them by hand and send the photo in the Chaster task. Typed ones don't count.")
            return None

        def write(tx: Transaction, _s: object):
            rows = [dict(r) for r in tx.fetch_all("SELECT id, sentence, required, done FROM line_assignments WHERE user_id = ? AND status = 'open' "
                                                  "AND mode IS NULL ORDER BY created_at, rowid", (user_id,))]   # swats / a request are not typed
            if not rows:
                return None
            wanted = {normalize(r["sentence"]) for r in rows}
            if not any(w in wanted for w in written):
                return None
            matched, wrong, finished = 0, 0, []
            remaining = list(written)
            for row in rows:
                target = normalize(row["sentence"])
                need = row["required"] - row["done"]
                hits = 0
                rest = []
                for w in remaining:
                    if w == target and hits < need:
                        hits += 1
                    else:
                        rest.append(w)
                remaining = rest
                if hits:
                    matched += hits
                    complete = row["done"] + hits >= row["required"]
                    tx.execute("UPDATE line_assignments SET done = done + ?, status = ?, completed_at = ?, progress_at = ? WHERE id = ? AND status = 'open'",
                               (hits, "done" if complete else "open", _iso(now) if complete else None, _iso(now), row["id"]))
                    if complete:
                        finished.append(row["id"])
                        write_event(tx, DomainEvent(event_type="lines.completed", source_module="lines", occurred_at=now,
                                                    payload={"line_assignment_id": row["id"]}))
            wrong = sum(1 for w in remaining if w not in wanted)
            left = tx.fetch_one("SELECT COALESCE(SUM(required - done), 0) AS n FROM line_assignments WHERE user_id = ? AND status = 'open'",
                                (user_id,))["n"]
            return matched, wrong, finished, int(left)

        result = apply_transition(self._core, write=write)
        if result is None:
            return None
        matched, wrong, finished, left = result
        note = f" {wrong} line{'s' if wrong != 1 else ''} didn't match exactly and didn't count." if wrong else ""
        if left == 0:
            decision("lines", "All lines done.", assignments=len(finished))
            return OutgoingMessage(text=f"{matched} counted. That's all of them. Good.{note}")
        return OutgoingMessage(text=f"{matched} counted, {left} to go.{note}")
