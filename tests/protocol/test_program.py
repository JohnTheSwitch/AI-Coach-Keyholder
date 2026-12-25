"""D299 (owner, 2026-12-25): the one-year program of 25 steps. No network."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from protocol import program as year
from protocol.program import EXAMS, TOP_STEP, Can, evening, evening_kind, step_text, sunday_pose
from protocol.service import EXAM_AGAIN, FINISHED, OFFER, STOPPED, get_draw_rewards
from tests.protocol.test_protocol import MON, U, World

FULL = Can(plug="the clear Bijou", cuffs="the leather cuffs", wear=("the bondage harness on, cuffs open",), blindfold=True,
           vibrator="your wand resting against the cage. Photo of the wand only. 15 minutes.")
NOTHING = Can(photos=False, photos_of_tasks=False, workouts=False, toys=False)


def at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=timezone.utc)


def program_row(w) -> dict:
    with w.core.transaction() as tx:
        return dict(tx.fetch_one("SELECT * FROM obedience_tasks WHERE slot = 4"))


def week_of(w: World, monday: date, *, status: str = "passed", hours=(9, 18, 19)) -> list[dict]:
    """A whole week: whatever is planned is out and decided as `status` that evening."""
    before = len(w.tasks)
    for i in range(7):
        for h in hours:
            w.ladder.tick(at(monday + timedelta(days=i), h))
        for r in w.tasks[before:]:
            if r["status"] == "planned":
                r["status"], r["outcome"] = status, "verified" if status == "passed" else "missed" if status == "failed" else "plans"
    return w.tasks[before:]


class TestTheWords:
    @pytest.mark.parametrize("can", [Can(), FULL, NOTHING])
    def test_every_step_and_evening_has_words_that_fit(self, can) -> None:
        assert all(step_text(n, can) for n in range(1, TOP_STEP + 1))
        monday = date(2027, 1, 4)
        for step in range(year.EVENING, TOP_STEP + 1):
            for week in range(52):
                day = monday + timedelta(weeks=week)
                for exam in (True, False):
                    text = evening(evening_kind(day, step, exam=exam), day, step, can)
                    assert "None" not in text and "face" not in text.lower(), text
                    if not can.photos_of_tasks:
                        from obedience.service import without_photo
                        assert "hoto" not in without_photo(text), text

    def test_no_photos_means_no_photo_in_any_step(self) -> None:
        assert not [n for n in range(1, TOP_STEP + 1) if "photo" in step_text(n, NOTHING).lower()]

    def test_restraints_stay_under_half_an_hour(self) -> None:
        from obedience.service import task_minutes
        for week in range(104):
            day = date(2027, 1, 4) + timedelta(weeks=week)
            for step in (6, 15, 21, 24):
                for text in (evening(evening_kind(day, step, exam=False), day, step, FULL), *year.choices(day, step, FULL)):
                    if "leather cuffs" in text:
                        assert task_minutes(text) <= (20 if step >= year.BLINDFOLD else 30), text

    def test_sunday_poses_grow(self) -> None:
        day = date(2027, 1, 10)
        assert "Hold it" not in sunday_pose(day, 4) and "3 minutes" in sunday_pose(day, 10) and "5 minutes" in sunday_pose(day, 4, long=True)


def test_the_whole_year_takes_about_360_days(tmp_path) -> None:
    w = World(tmp_path)
    w.can = FULL
    day, start = MON.date(), MON.date()
    while w.ladder.state() is None or w.ladder.state()["finished_at"] is None:
        for h in (9, 11, 18, 19):
            w.ladder.tick(at(day, h))
        for r in w.tasks:
            if r["status"] == "planned":
                r["status"], r["outcome"] = "passed", "verified"
        day += timedelta(days=1)
        assert (day - start).days < 460
    assert w.rung() == TOP_STEP and 355 <= (day - start).days <= 400
    assert w.notes()[-1] == FINISHED or FINISHED in w.notes()
    assert {r["key"] for r in w.tasks} >= {"kneel:evening", "kneel:care", *(f"kneel:exam:{n}" for n in EXAMS.values())}


class TestHerEvening:
    def test_once_a_week_announced_that_morning_and_plans_move_it(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(year.EVENING)
        monday = MON.date()
        rows = week_of(w, monday)
        assert len(rows) == 1 and "Tonight is mine. At 20:00:" in w.notes()[-1]
        w2 = World(tmp_path / "b") if (tmp_path / "b").mkdir() is None else None
        w2.climb_to(year.EVENING)
        moved = week_of(w2, monday, status="cancelled")
        assert len(moved) > 1 and len({r["local_date"] for r in moved}) == len(moved) and w2.duties == []

    def test_a_missed_one_is_a_missed_check_in(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(year.EVENING)
        [row] = week_of(w, MON.date(), status="failed")
        w.ladder.tick(at(date.fromisoformat(row["local_date"]), 23))
        assert (95, row["local_date"]) in w.duties

    def test_nothing_during_a_break(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(year.EVENING)
        w.paused = True
        assert week_of(w, MON.date()) == []

    def test_two_hours_ahead_from_step_eighteen(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(year.SHORT_NOTICE)
        assert week_of(w, MON.date(), hours=(9, 12)) == [] or all(r["key"] == "kneel:care" for r in w.tasks)
        assert [r for r in week_of(w, MON.date() + timedelta(days=7)) if r["key"] != "kneel:care"]

    def test_the_wearer_picks_one_of_three(self, tmp_path) -> None:
        w = World(tmp_path)
        w.can = FULL
        w.climb_to(year.CHOOSE)
        monday = next(m for m in (MON.date() + timedelta(weeks=i) for i in range(8)) if year.month_index(m) == 2)
        for i in range(7):
            if w.tasks and w.tasks[-1]["key"] == "kneel:evening":
                break
            w.ladder.tick(at(monday + timedelta(days=i), 18))
        row = w.tasks[-1]
        now = at(date.fromisoformat(row["local_date"]), 18)
        assert w.ladder.press(user_id=U, row_id=row["id"], action="pick2", now=now).startswith("Your choice")
        assert row["text"] == year.choices(monday, year.CHOOSE, FULL)[2]
        assert w.ladder.press(user_id="else", row_id=row["id"], action="pick1", now=now) == "That isn't yours to decide."


class TestTheExam:
    def test_it_has_to_be_passed_and_comes_again_after_two_weeks(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(8)
        [row] = week_of(w, MON.date(), status="failed")
        assert row["key"] == "kneel:exam:1"
        w.duties.clear()
        w.misses = 0
        w.ladder.tick(MON + timedelta(days=15))
        assert w.rung() == 8 and not [n for n in w.notes() if "Tomorrow step" in n]
        keys = [r["key"] for i in range(1, 5) for r in week_of(w, MON.date() + timedelta(weeks=i))]
        assert keys.count("kneel:exam:1") == 1 and keys[0] == "kneel:evening"
        failed, again = (date.fromisoformat(r["local_date"]) for r in w.tasks if r["key"] == "kneel:exam:1")
        assert again - failed >= EXAM_AGAIN

    def test_passing_pays_once_through_the_task(self, tmp_path) -> None:
        from obedience.service import get_program_tasks, get_surprise_rewards, plan_program_task
        from tests.obedience.test_obedience import MORNING, World as OW
        w = OW(tmp_path)
        t0 = MORNING.replace(hour=20, minute=0)
        assert plan_program_task(w.core, "wearer", MORNING.date(), "kneel:exam:1", "Exam: 10 minutes kneeling. Photo from behind only.", t0, MORNING)
        assert plan_program_task(w.core, "wearer", MORNING.date(), "kneel:evening", "x", t0, MORNING) is None
        w.tasks.tick(t0)
        row = program_row(w)
        assert row["status"] == "assigned"
        assert w.tasks._believed(row, t0 + timedelta(minutes=20))[0] == 1
        assert str(get_surprise_rewards(w.core, "wearer", "2000", "2100")) == "0.25"
        assert get_program_tasks(w.core, "wearer", MORNING.date(), MORNING.date())[0]["status"] == "passed"

    def test_a_missed_task_is_never_an_obedience_incident(self, tmp_path) -> None:
        from obedience.service import plan_program_task
        from tests.obedience.test_obedience import MORNING, World as OW
        w = OW(tmp_path)
        t0 = MORNING.replace(hour=20, minute=0)
        plan_program_task(w.core, "wearer", MORNING.date(), "kneel:evening", "Kneeling. Photo from behind only. 20 minutes.", t0, MORNING)
        w.tasks.tick(t0)
        w.tasks.tick(datetime.fromisoformat(program_row(w)["deadline"].replace("Z", "+00:00")) + timedelta(minutes=5))
        assert program_row(w)["status"] == "failed" and w.failures == []


class TestTheDraw:
    def test_one_card_a_month(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(year.DRAW)
        first = datetime(2026, 12, 1, 11, tzinfo=timezone.utc)
        w.ladder.tick(first)
        w.ladder.tick(first + timedelta(days=1))
        assert len([n for n in w.notes() if "three cards" in n]) == 1
        said = w.ladder.press(user_id=U, row_id="2026-12", action="card2", now=first)
        assert "card" in said and "already" in w.ladder.press(user_id=U, row_id="2026-12", action="card1", now=first)
        assert "over" in w.ladder.press(user_id=U, row_id="2026-11", action="card1", now=first)

    def test_what_the_cards_do(self, tmp_path) -> None:
        w = World(tmp_path)
        w.climb_to(year.DRAW)
        with w.core.transaction() as tx:
            tx.execute("INSERT INTO protocol_draws (user_id, month, offered_at, drawn_at, drawn_on, card, reward) VALUES "
                       "(?, '2026-12', 'x', '2026-12-01T11:00:00Z', '2026-12-01', 'free_sunday', NULL), "
                       "(?, '2027-01', 'x', '2027-01-01T11:00:00Z', '2027-01-01', 'long_pose', NULL), "
                       "(?, '2027-02', 'x', '2027-02-01T11:00:00Z', '2027-02-01', 'progress', '0.10')", (U, U, U))
        assert w.ladder.inspection(date(2026, 12, 2)) == "" and w.ladder.inspection(date(2026, 12, 8))
        assert "5 minutes" in w.ladder.photo_words(at(date(2027, 1, 3), 12))
        assert str(get_draw_rewards(w.core, U, "2027-02-01T00:00:00Z", "2027-02-02T00:00:00Z")) == "0.10"


class TestTheOffer:
    def test_another_wearer_is_asked_once_and_starts_with_a_yes(self, tmp_path) -> None:
        w = World(tmp_path)
        w.on, w.asks = False, True
        w.ladder.tick(MON)
        w.ladder.tick(MON + timedelta(days=3))
        assert w.notes() == [OFFER] and w.ladder.state() is None
        assert "step 1 of 25" in w.ladder.press(user_id=U, row_id="offer", action="yes", now=MON)
        assert w.on and w.rung() == 1

    def test_start_and_stop_in_plain_words(self, tmp_path) -> None:
        w = World(tmp_path)
        w.on = False
        assert w.ladder.gate(U, "I love this programme on TV", MON) is None
        assert "You're in" in w.ladder.gate(U, "Yes, start the program please", MON)
        w.climb_to(5)
        assert w.ladder.gate(U, "stop the program", MON) == STOPPED and not w.on and w.ladder.step() == 0
        assert "step 5 of 25" in w.ladder.gate(U, "start the program", MON)


def test_the_good_days_count_from_the_end_of_a_health_break(tmp_path) -> None:
    w = World(tmp_path)
    w.climb_to(2)
    w.held = MON + timedelta(days=6)
    w.ladder.tick(MON + timedelta(days=15))
    assert not w.notes()
    w.ladder.tick(MON + timedelta(days=20))
    assert "Tomorrow step 3 of 25" in w.notes()[-1]


def test_the_photo_check_in_gets_its_words_and_sunday(tmp_path) -> None:
    from tests.supervision.test_checkins import MON as SMON, local
    from tests.supervision.test_photo_check_ins import TestWhenOneIsAsked, photo_env, photos
    e = photo_env(tmp_path)
    e.svc.photo_instead = True                                     # two a week
    e.svc.inspection, e.svc.photo_words = lambda day: "on all fours.", lambda now: "On your knees for it."
    e.svc.photo_within = lambda: timedelta(minutes=90)
    TestWhenOneIsAsked._week(e, 6)
    days = [r["local_date"] for r in photos(e)]
    assert len(days) == 2 and (SMON + timedelta(days=6)).isoformat()[:10] in days
    assert all(r["prompt_text"].endswith("On your knees for it.") for r in photos(e))


def test_the_extras_wait_for_the_workout(tmp_path) -> None:
    w = World(tmp_path)
    w.training = True
    w.climb_to(4)
    assert not w.ladder.training_first(MON)
    w.climb_to(5)
    assert w.ladder.training_first(MON)
    w.on = False
    assert not w.ladder.training_first(MON)


def test_the_words_for_an_opening_read_no_database(tmp_path) -> None:
    """They are asked for inside the opening's own transaction: a read there would fail and block the opening."""
    w = World(tmp_path)
    w.climb_to(year.RELEASE_KNEEL)
    w.ladder.tick(MON)
    with w.core.transaction():
        assert "Kneel before you open it." in w.ladder.release_words() and "on your knees" in w.ladder.relock_words()
    w.on = False
    w.ladder.tick(MON)
    assert w.ladder.release_words() == ""


def test_another_wearers_program_through_the_whole_wiring(tmp_path) -> None:
    """What fits comes from their gear and likes; the evening lands in their own hours."""
    from types import SimpleNamespace
    from system.protocol_wiring import what_fits
    obedience = SimpleNamespace(owned_gear=lambda: frozenset({"wand", "collar", "straps", "butt_plug"}), photos=lambda: False, gear_name=lambda g: g.replace("_", " "))
    kinks = SimpleNamespace(levels=lambda: {"anal": "love", "vibration": "limit", "collar": "maybe", "nudity": "like"})
    can = what_fits(obedience=obedience, check_ins=SimpleNamespace(photos_on=lambda: False), kinks=kinks, workouts=lambda: False)()
    assert can.plug.startswith("your butt plug") and can.vibrator is None and can.wear == ("wearing nothing else",) and can.cuffs is None
    assert not can.photos and not can.photos_of_tasks and not can.workouts and can.toys


def test_a_step_is_announced_although_the_old_ladder_had_one_with_its_number(tmp_path) -> None:
    """Bug fix 2026-12-25: the old ladder's messages had the keys protocol:announce:3 and protocol:rung:3; the same keys would drop the new ones."""
    from notifications.queue import enqueue_in_transaction
    w = World(tmp_path)
    w.climb_to(2)
    with w.core.transaction() as tx:
        for key in ("protocol:announce:3", "protocol:rung:3"):
            enqueue_in_transaction(tx, user_id=U, kind="protocol", dedupe_key=key, now=MON, text="old")
    w.ladder.tick(MON + timedelta(days=15))
    w.ladder.tick(MON + timedelta(days=17))
    assert [n for n in w.notes() if "Tomorrow step 3 of 25" in n] and [n for n in w.notes() if n.startswith("Step 3 of 25")]


class TestAYesInOrdinaryWords:
    """Bug fix 2026-12-25 (live): a yes in a whole sentence got a chat reply and started nothing."""

    def _offered(self, tmp_path) -> World:
        w = World(tmp_path)
        w.on, w.asks = False, True
        w.ladder.tick(MON)
        with w.core.transaction() as tx:
            tx.execute("UPDATE notifications SET status = 'delivered'")
        return w

    @pytest.mark.parametrize("text, wanted", [
        ("Sure, a whole year sounds long. But okay, I\u2019m interested", True), ("Count me in!", True), ("Yes, I'd like the program", True),
        ("I'm not interested", False), ("Maybe later", False), ("Yes, I did the dishes", False), ("I'm interested in cooking", False), ("I'm in bed", False)])
    def test_what_counts(self, tmp_path, text, wanted) -> None:
        w = self._offered(tmp_path)
        said = w.ladder.gate(U, text, MON + timedelta(hours=1))
        assert (said is not None and "You're in" in said) is wanted and w.on is wanted

    def test_a_missed_one_is_taken_once(self, tmp_path) -> None:
        w = self._offered(tmp_path)
        w.ladder._ports.said = lambda since, now: ["Good morning", "Sure, I'm interested"]
        for minutes in (10, 20):
            w.ladder.tick(MON + timedelta(minutes=minutes))
        assert w.on and w.rung() == 1 and len([n for n in w.notes() if "You're in" in n]) == 1

    def test_without_an_offer_nothing_starts(self, tmp_path) -> None:
        w = World(tmp_path)
        w.on = False
        assert w.ladder.gate(U, "Count me in!", MON) is None and not w.on
