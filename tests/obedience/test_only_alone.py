"""D163 (owner, 2026-12-10: "personalise his lock and tasks"): a wearer whose tasks come only while they are alone. A task ends before anyone is home,
and with somebody there it comes off with no consequence. Fake Chaster, no network."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta

from custom_tasks.service import CustomTasks
from kinks.catalogue import CATALOGUE
from kinks.service import KinkProfile
from obedience.service import ASK_KEY, CLEAR_UP, without_photo, task_minutes
from tests.obedience.test_obedience import MORNING, U, World

END = MORNING.replace(hour=15)


class Alone(World):
    """Alone from 9 to 15; tasks from the kink catalogue."""

    def __init__(self, tmp_path, kinks="kinks love nudity chastity exercise", owned=frozenset()) -> None:
        super().__init__(tmp_path)
        inside = lambda at: 9 <= at.hour < 15
        self.tasks._ports = replace(self.tasks._ports, task_time=inside, free_time=inside, only_alone=lambda at: True,
                                    alone_until=lambda at: at.replace(hour=15, minute=0, second=0, microsecond=0) if inside(at) else None)
        self.tasks.custom = CustomTasks(self.core, user_id=U)
        self.tasks.default_owned = owned
        self.tasks.kinks = KinkProfile(self.core, user_id=U, owned=lambda: owned)
        self.tasks.kinks.command(U, kinks, MORNING)
        self.tasks.tick(MORNING)

    def ask(self, at: datetime) -> None:
        with self.core.transaction() as tx:
            tx.execute("UPDATE obedience_tasks SET planned_at = ?", (at.isoformat().replace("+00:00", "Z"),))
        self.tasks.tick(at)

    def press(self, action, at):
        return self.tasks.press(user_id=U, row_id=self.row()["id"], action=action, now=at)

    def notes(self):
        with self.core.transaction() as tx:
            return [dict(r) for r in tx.fetch_all("SELECT dedupe_key, text, actions_json FROM notifications ORDER BY rowid")]


def test_the_task_fits_the_time_that_is_left(tmp_path) -> None:
    w = Alone(tmp_path)
    for room in (25, 40, 60, 90):
        for _ in range(40):
            assert task_minutes(w.tasks._pick_custom(date(2026, 11, 15), "alone", frozenset(), room).text) + 15 <= room


def test_the_deadline_and_the_card_leave_time_to_dress(tmp_path) -> None:
    w = Alone(tmp_path)
    at = MORNING.replace(hour=13, minute=55)
    w.ask(at)
    card = w.notes()[-1]["text"]
    assert "It's only for when you are" in card and "discreet" not in card
    assert w.press("alone", at) == "It's in Chaster now."
    assert datetime.fromisoformat(w.row()["deadline"].replace("Z", "+00:00")) <= END - CLEAR_UP
    assert "Be dressed and have everything put away by 14:50." in w.notes()[-1]["text"] and "Someone's around\"" in w.notes()[-1]["actions_json"]


def test_answered_at_the_very_end_there_is_no_task(tmp_path) -> None:
    w = Alone(tmp_path)
    w.ask(MORNING.replace(hour=13, minute=50))
    assert w.press("alone", END - timedelta(minutes=20)) == "Noted."
    assert (w.row()["status"], w.row()["outcome"]) == ("skipped", "no_free_slot") and w.chaster.assigned == [] and w.failures == []
    assert "too little time left" in w.notes()[-1]["text"]


def test_not_alone_is_asked_again_while_the_hours_last(tmp_path) -> None:
    w = Alone(tmp_path)
    at = MORNING.replace(hour=10)
    w.ask(at)
    assert w.press("discreet", at).startswith("Then not now, and it doesn't count against you.")
    assert (w.row()["status"], w.row()["catalog_key"], w.row()["mode"]) == ("planned", ASK_KEY, None) and w.due() >= at + timedelta(minutes=90)
    w.tasks.tick(w.due())
    assert w.row()["status"] == "asking" and len([n for n in w.notes() if n["dedupe_key"].startswith("obedience:ask:")]) == 2      # asked anew
    w.ask(MORNING.replace(hour=13))
    # D228 (owner, 2026-12-17): no time alone is left, so the day's task becomes a non-erotic one instead of none.
    assert w.press("discreet", MORNING.replace(hour=13)).startswith("Then something that isn't erotic")
    row = w.row()
    assert row["catalog_key"].startswith("plain:") and row["status"] == "assigned" and row["mode"] == "discreet" and w.failures == []
    assert w.chaster.assigned and w.chaster.assigned[-1].startswith(("3 rounds", "4 rounds", "10 minutes"))


def test_with_no_time_alone_left_a_non_erotic_task_comes_instead(tmp_path) -> None:
    """D228: never erotic with somebody home; never yesterday's; an assigned erotic task interrupted still just comes off."""
    from obedience.service import NOT_ALONE_TASKS
    assert all(t.kind == "workout" and not t.needs for t in NOT_ALONE_TASKS)
    w = Alone(tmp_path)
    at = MORNING.replace(hour=13, minute=30)
    w.ask(at)
    assert w.press("discreet", at).startswith("Then something that isn't erotic")
    assert w.row()["catalog_key"] in {t.key for t in NOT_ALONE_TASKS} and w.row()["text"] in {t.text for t in NOT_ALONE_TASKS}


def test_someone_comes_home_during_the_task(tmp_path) -> None:
    w = Alone(tmp_path)
    at = MORNING.replace(hour=13)
    w.ask(at)
    w.press("alone", at)
    assert w.tasks.has_task_now() and w.press("later", at + timedelta(minutes=5)).startswith("Then there's no task now")
    assert w.chaster.unassigned == 1 and w.row()["outcome"] == "not_alone" and w.failures == [] and not w.tasks.has_task_now()
    assert w.tasks.not_alone(at) is None


def test_what_they_love_comes_most_and_not_two_days_running(tmp_path) -> None:
    w = Alone(tmp_path, kinks="kinks love nudity")
    w.tasks.kinks.command(U, "kinks like chastity", MORNING)
    picked = [w.tasks._pick_custom(date(2026, 11, 20), "alone", frozenset()).key for _ in range(300)]
    love = sum(k.startswith("kink:nudity") for k in picked)
    assert love > 180
    with w.core.transaction() as tx:
        tx.execute("UPDATE obedience_tasks SET catalog_key = 'kink:nudity:1', local_date = '2026-11-19'")
    assert all(w.tasks._pick_custom(date(2026, 11, 20), "alone", frozenset()).key.startswith("kink:chastity") for _ in range(30))


def test_every_catalogue_task_works_without_its_photo() -> None:
    assert all("Photo" not in without_photo(t.text) and len(without_photo(t.text)) > 20 for t in CATALOGUE)
