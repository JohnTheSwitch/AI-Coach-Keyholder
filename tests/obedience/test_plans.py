"""Owner, 2026-11-29: "the system shouldn't clash with social and especially romantic life ... so able to postpone". "I have plans" takes the
day's task off with no consequence: no incident, the day is a paused day (streak kept, no token), an erotic task comes back on his next day,
no limit (the weekly review shows each use). And yesterday's incident, withdrawn. Fake Chaster, no network."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from obedience.service import PLANS_DONE, PLANS_LABEL, get_plans_days, is_plans_mention
from tests.obedience.test_obedience import MORNING, U, World


def _insert(w, day: str, key: str, status: str, outcome: str | None, text="Kneel by the bed, collar on. Photo of the collar only.") -> None:
    with w.core.raw_connection() as conn:
        conn.execute("INSERT INTO obedience_tasks (id, user_id, local_date, catalog_key, text, planned_at, status, created_at, outcome, slot) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)", (f"t-{day}-{key}", U, day, key, text, f"{day}T10:00:00Z", status, f"{day}T08:00:00Z",
                                                              outcome))
        conn.commit()


def test_the_words_that_offer_it() -> None:
    for said in ("I will go on a date today afternoon to night", "Going out with friends tonight", "jdu na rande", "family dinner later",
                 "it's my sister's birthday", "Mám plány na večer"):
        assert is_plans_mention(said), said
    for said in ("update the lock", "What's my task?", "I'm tired"):
        assert not is_plans_mention(said), said


def test_i_have_plans_takes_the_task_off_without_consequence(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    w.start()
    with w.core.transaction() as tx:
        note = tx.fetch_one("SELECT actions_json FROM notifications WHERE dedupe_key LIKE 'obedience:task:%'")
    assert PLANS_LABEL not in note["actions_json"]          # owner, 2026-11-29: never on the card ("It leads me to use it")
    reply = w.tasks.press(user_id=U, row_id=w.row()["id"], action="plans", now=w.due() + timedelta(minutes=3))
    assert reply.startswith(PLANS_DONE) and "comes back once" in reply          # owner, 2026-12-06: it says when it comes back
    assert (w.row()["status"], w.row()["outcome"]) == ("cancelled", "plans") and w.failures == [] and w.chaster.unassigned == 1
    assert get_plans_days(w.core, U, "2026-11-01", "2026-11-30") == [w.row()["local_date"]]
    assert w.tasks.press(user_id=U, row_id=w.row()["id"], action="plans", now=w.due()) == "That task is already decided."


def test_not_after_the_deadline_and_not_once_the_photo_is_in(tmp_path) -> None:
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    w.start()
    late = datetime.fromisoformat(w.row()["deadline"].replace("Z", "+00:00")) + timedelta(minutes=1)
    assert w.tasks.press(user_id=U, row_id=w.row()["id"], action="plans", now=late).startswith("The deadline has passed")
    assert w.row()["status"] == "assigned"
    with w.core.raw_connection() as conn:
        conn.execute("UPDATE obedience_tasks SET status = 'submitted'")
        conn.commit()
    assert w.tasks.press(user_id=U, row_id=w.row()["id"], action="plans", now=w.due()).startswith("Your photo is already in")


def test_mentioning_plans_offers_the_button_for_todays_open_task(tmp_path) -> None:
    w = World(tmp_path)
    assert w.tasks.plans_offer(U, MORNING) is None                              # nothing planned yet
    w.tasks.tick(MORNING)
    offer = w.tasks.plans_offer(U, MORNING + timedelta(minutes=5))
    assert offer is not None and offer.actions[0].action_id == f"obedience:plans:{w.row()['id']}" and "no consequence" in offer.text
    assert w.tasks.plans_offer("someone", MORNING) is None
    w.start()
    w.tasks.press(user_id=U, row_id=w.row()["id"], action="plans", now=w.due())
    assert w.tasks.plans_offer(U, w.due()) is None                              # already off


def test_an_erotic_task_comes_back_the_next_day_a_workout_does_not(tmp_path) -> None:
    w = World(tmp_path)
    _insert(w, "2026-11-28", "pose:kneel+collar", "cancelled", "plans")
    task = w.tasks._pick_raw(date(2026, 11, 29), "alone")
    assert task.key == "pose:kneel+collar" and task.text.startswith("Kneel by the bed")
    assert w.tasks._carried(date(2026, 11, 29), "discreet") is None            # it was not a discreet task
    _insert(w, "2026-11-29", "pose:kneel+collar", "passed", "verified")
    assert w.tasks._carried(date(2026, 11, 30), "alone") is None               # given again since: once only
    w2 = World(tmp_path / "w2")
    _insert(w2, "2026-11-28", "training:legs_b", "cancelled", "plans", text="Workout done: Leg day B. Photo of the gym only.")
    assert w2.tasks._carried(date(2026, 11, 29), "alone") is None             # the training plan keeps it waiting by itself


def test_a_missed_task_corrected_to_plans_once(tmp_path) -> None:
    w = World(tmp_path)
    _insert(w, "2026-11-28", "training:legs_a", "failed", "missed")
    now = datetime(2026, 11, 29, 9, 0, tzinfo=timezone.utc)
    assert w.tasks.correct_to_plans("2026-11-28", reason="test", now=now)
    assert (w.row()["status"], w.row()["outcome"]) == ("cancelled", "plans")
    assert not w.tasks.correct_to_plans("2026-11-28", reason="test", now=now)
    with w.core.transaction() as tx:
        assert tx.fetch_one("SELECT 1 FROM domain_events WHERE event_type = 'obedience.task_corrected'") is not None


def test_a_plans_day_is_a_paused_day_unless_something_else_went_wrong() -> None:
    from system.daily_evaluation import DailyEvaluationTask
    task = DailyEvaluationTask.__new__(DailyEvaluationTask)
    paused = []
    task._trust = SimpleNamespace(get_domain_state=lambda d: SimpleNamespace(score=0.8))
    task._domain, task._paused_between = "routine", None
    task._record_paused = lambda day, facts, score, now, counted=None: paused.append(day) or True
    task.plans_on = lambda day: True
    task._facts = lambda day: SimpleNamespace(violations=0, goals_assigned=0, goals_met=0, check_ins_due=1, check_ins_ok=1)
    assert task._evaluate(date(2026, 11, 28), MORNING) and paused == [date(2026, 11, 28)]
    task._facts = lambda day: SimpleNamespace(violations=1, goals_assigned=0, goals_met=0, check_ins_due=0, check_ins_ok=0)
    task._core = None
    try:
        task._evaluate(date(2026, 11, 29), MORNING)
    except Exception:
        pass                                                                    # evaluated as usual (no database here)
    assert paused == [date(2026, 11, 28)]
    # Owner, 2026-11-30 ("Plans don't hide a missed check-in"): a plans day with a missed check-in is evaluated as usual.
    task._facts = lambda day: SimpleNamespace(violations=0, goals_assigned=0, goals_met=0, check_ins_due=1, check_ins_ok=0)
    try:
        task._evaluate(date(2026, 11, 30), MORNING)
    except Exception:
        pass
    assert paused == [date(2026, 11, 28)]


def test_the_weekly_review_shows_each_use() -> None:
    from weekly_review.service import WeekFacts, render_week
    facts = WeekFacts(start=date(2026, 11, 23), end=date(2026, 11, 29), plans_days=(date(2026, 11, 28),))
    assert "Tasks off for your plans: 1" in render_week(facts)


def test_the_paused_day_is_promised_only_while_it_can_be_kept(tmp_path) -> None:
    """Live, 2026-12-21: "today counts as a paused day (your streak stays)" was said after two check-ins had been missed that day."""
    from obedience.service import PAUSED_DAY, SPOILED_DAY
    w = World(tmp_path)
    w.tasks.tick(MORNING)
    w.start()
    assert "unless something else is missed today" in w.tasks.plans_offer(U, w.due()).text
    w.tasks.day_spoiled = lambda day: True
    offer = w.tasks.plans_offer(U, w.due()).text
    reply = w.tasks.press(user_id=U, row_id=w.row()["id"], action="plans", now=w.due() + timedelta(minutes=3))
    for text in (offer, reply):
        assert SPOILED_DAY in text and PAUSED_DAY not in text
    assert w.row()["outcome"] == "plans"                                       # the task itself still costs nothing


def test_every_promise_has_its_spoiled_wording(tmp_path) -> None:
    from obedience.service import PAUSED_DAY, PLANS_DONE_TRAINING, SPOILED_DAY
    w = World(tmp_path)
    w.tasks.day_spoiled = lambda day: True
    for text in (PLANS_DONE, PLANS_DONE_TRAINING, f"I move it: no consequence, {PAUSED_DAY}."):
        said = w.tasks._honest_day(text, MORNING)
        assert SPOILED_DAY in said and "your streak stays" not in said and "o consequence" not in said

    def broken(day):
        raise RuntimeError("unreadable")
    w.tasks.day_spoiled = broken
    assert w.tasks._honest_day(PLANS_DONE, MORNING) == PLANS_DONE


def test_the_wiring_asks_the_daily_evaluation() -> None:
    from system.daily_evaluation import DailyEvaluationTask
    from system.plans_wiring import wire_plans
    daily = DailyEvaluationTask.__new__(DailyEvaluationTask)
    obedience = SimpleNamespace(user_id=U)
    wire_plans(obedience, None, SimpleNamespace(), daily)
    for ok, spoiled in ((1, False), (0, True)):
        daily._facts = lambda day, ok=ok: SimpleNamespace(violations=0, goals_assigned=0, goals_met=0, check_ins_due=1, check_ins_ok=ok)
        assert obedience.day_spoiled(date(2026, 11, 28)) is spoiled
