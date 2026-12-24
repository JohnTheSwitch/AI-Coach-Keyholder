"""D161 (live, 2026-12-10): another wearer asks for things in ordinary words, is alone at home only at certain hours, and has no Chaster connection of
their own. Every example here is invented. No network, no model."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest

from application.reply_guard import needs_care_line
from chaster.models import ChasterProviderStatus
from obedience.service import ASK_KEY, ObedienceTasks, Ports
from schedule_settings.alone import AloneHours, AloneSettings, alone_hours_for, read_hours
from system.wearer_everyday import ABOUT_PHOTOS, ASK_WHEN_ALONE, HOURS_FIXED_AT
from system.wearer_intent import may_be_a_request, read_label
from system.wearer_words import gym_from_words, kinks_from_prose
from system.wearer_requests import (never_again, says_done, says_not_alone, alone_from_words, hours_alone, safeword, says_back, switch_request, wants_a_task, wants_to_stop, work_hours_from_words)
from system.tenant_factory import TenantFactory
from system.wearer_rules import rule_answer, rule_question
from tests.system.test_chaster_wearer_e2e import E2E
from tests.system.test_tenant_factory import NOW

THURSDAY = datetime(2026, 10, 15, 9, 30, tzinfo=timezone.utc)
WEEK = ("0", "1", "2", "3", "4")


class TestReading:
    @pytest.mark.parametrize("text, wanted", [
        ("erotic tasks on", ("erotic tasks", "on")), ("`erotic tasks on`", ("erotic tasks", "on")), ("Yes Sir, erotic tasks on please", ("erotic tasks", "on")),
        ("Please turn on the daily tasks, Miss", ("erotic tasks", "on")), ("I'm ready for tasks", ("erotic tasks", "on")),
        ("Could you switch the protocol on?", ("protocol", "on")), ("Good evening. Tasks on, please.", ("erotic tasks", "on")),
        ("I was only saying that I'm ready for erotic tasks from you", ("erotic tasks", "on")),
        ("Stop the tasks please", ("erotic tasks", "off")), ("I would like to turn off the lines", ("lines", "off"))])
    def test_a_switch_in_ordinary_words(self, text, wanted) -> None:
        assert switch_request(text) == wanted

    @pytest.mark.parametrize("text", ["I finished my tasks", "Should I turn on erotic tasks?", "I love erotic tasks", "I'll tell you when I'm ready for tasks", "I don't think I'm ready for tasks", "The tasks are on my mind", "If I turn tasks on, what then?",
                                      "I turned on the oven, lines were long", "I want a task"])
    def test_talk_switches_nothing(self, text) -> None:
        assert switch_request(text) is None

    def test_whole_messages(self) -> None:
        assert all(wants_a_task(t) for t in ("Can I have a task?", "Give me another task please, Sir", "I'm ready for my next task", "Any tasks for me?", "You have a task for me?"))
        assert not any(wants_a_task(t) for t in ("What is my task today?", "I need a break from tasks", "My boss gave me a task", "You have a task"))
        assert all(wants_to_stop(t) for t in ("I want to quit", "How do I leave?", "I'd like to stop all of this")) and not wants_to_stop("I want to quit smoking")
        assert all(says_back(t) for t in ("I'm back", "I relocked, Sir", "Locked up again", "I have put it back on")) and not says_back("I'm back at work")
        assert all(safeword(t) for t in ("Red", "RED RED", "safeword!", "I'm using my safeword")) and not any(safeword(t) for t in ("I like red", "stop", "My car is red"))

    @pytest.mark.parametrize("text, days, hours", [
        ("I'm home alone until 2", ("2026-10-15",), (time(9, 30), time(14))),
        ("My flat is empty. I'll be on my own until my sister gets back around 4.  I have a call at 6", ("2026-10-15",), (time(9, 30), time(16))),
        ("I'm alone on weekdays from 10 to 3", WEEK, (time(10), time(15))), ("Usually I'm home alone from 8am to 1pm", WEEK, (time(8), time(13))),
        ("On Mondays and Fridays I'm alone 10-14", ("0", "4"), (time(10), time(14))), ("Tomorrow nobody is home till noon", ("2026-10-16",), (time(7), time(12))),
        ("I work from 8 to 5 but I'm home alone until 3", ("2026-10-15",), (time(9, 30), time(15))),
        ("From 9 to 3 on weekdays I'm alone", WEEK, (time(9), time(15))), ("Tomorrow I'm home alone until 3", ("2026-10-16",), (time(7), time(15))),
        ("On Saturday I'm by myself from 12 to 6", ("2026-10-17",), (time(12), time(18)))])
    def test_when_they_are_alone(self, text, days, hours) -> None:
        found = alone_from_words(text, THURSDAY)
        assert (found.days, found.hours) == (days, hours)

    @pytest.mark.parametrize("text", ["I'm not alone until 8", "Am I alone until 3?", "I was home alone until 5 yesterday", "I feel alone, 3 days now", "I live alone", "I'm alone for 3 hours",
                                      "Leave me alone until 5", "I'm home alone until 9 in the morning"])
    def test_no_hours_in_it(self, text) -> None:
        assert alone_from_words(text, THURSDAY) is None

    def test_the_bare_answer_and_the_work_hours(self) -> None:
        assert hours_alone("Weekdays 9 to 3", THURSDAY).days == WEEK and hours_alone("mon-fri 9-15", THURSDAY).hours == (time(9), time(15))
        assert work_hours_from_words("I work from 8 to 4 and cook after that") == (time(8), time(16))
        assert work_hours_from_words("I work from 8 to 4 today") is None and work_hours_from_words("I work nights") is None

    def test_clock_times(self) -> None:
        assert read_hours("9", "3") == (time(9), time(15)) and read_hours("1", "4") == (time(13), time(16)) and read_hours("9:15", "noon") == (time(9, 15), time(12))
        assert read_hours(None, "3", now=time(16)) is None and read_hours("9", "9:10") is None and read_hours("30", "40") is None

    def test_the_task_is_done(self) -> None:
        assert all(says_done(t) for t in ("Done", "Done, Sir", "All done", "It's done", "I did it, Sir", "I've completed my task", "Task completed", "My task is done",
                                          "Finished the task", "I am done with my task"))
        assert not any(says_done(t) for t in ("I'm not done", "Almost done", "Is it done?", "I'm done with this lock", "Done with work", "I did the dishes", "Well done you"))

    def test_a_sore_spot_at_the_device_names_the_way_out(self) -> None:
        assert needs_care_line("My skin is chafed under the ring") and not needs_care_line("My legs are sore from squats")


class TestAloneHours:
    def settings(self, tmp_path):
        from database.database import Database
        from infrastructure.database import Database as Core
        Database(tmp_path / "a.db").migrate(now=NOW)
        return AloneSettings(Core(tmp_path / "a.db"), db_path=tmp_path / "a.db", user_id="u", local=lambda at: at)

    def test_a_date_wins_over_the_weekday_and_it_is_stored(self, tmp_path) -> None:
        s = self.settings(tmp_path)
        assert "Friday: 09:00-15:00" in s.command("weekdays 9:00-15:00".split(), THURSDAY)
        s.command("today none".split(), THURSDAY)
        assert s.hours.get(THURSDAY.date()) is None and s.hours.known(THURSDAY.date()) and s.hours.get(THURSDAY.date() + timedelta(days=1)) == (time(9), time(15))
        from schedule_settings import alone
        alone._SHARED.clear()
        assert alone_hours_for(tmp_path / "a.db").all() == s.hours.all()
        s.command(["none"], THURSDAY)
        assert s.hours.all() == {} and "I don't know when you're alone" in s.listing()

    @pytest.mark.parametrize("said", ["9:00-15:00", "weekdays", "weekdays 15-14", "noday 9-15", "today until 9:40"])
    def test_what_it_cannot_read_changes_nothing(self, tmp_path, said) -> None:
        s = self.settings(tmp_path)
        assert s.command(said.split(), THURSDAY).startswith("Name the days and the time") and s.hours.all() == {}

    def test_covers(self) -> None:
        h = AloneHours({"3": (time(9), time(15))})
        assert h.covers(THURSDAY) and not h.covers(THURSDAY.replace(hour=15)) and not h.covers(THURSDAY + timedelta(days=1)) and not h.known(THURSDAY.date() + timedelta(days=1))
        assert h.settled(THURSDAY.date() + timedelta(days=1)) and not AloneHours({"2026-10-15": (time(9), time(15))}).settled(THURSDAY.date() + timedelta(days=1))


class Day:
    """A wearer who joined over Chaster, locked, with tasks on; the spot checks' Chaster side is a fake."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        self.e = E2E(tmp_path)
        self.e.reg.set_timezone(self.e.tenant_id, "UTC", NOW) if hasattr(self.e.reg, "set_timezone") else None
        self.rt = self.e.runtime
        self.svc, self.user = self.rt.application_service, self.rt.wearer_user_id

    def ask(self, text, at=None):
        said = self.svc.everyday(self.user, text, at or NOW)
        return getattr(said, "text", said)


@pytest.fixture
def day(tmp_path, monkeypatch):
    return Day(tmp_path, monkeypatch)


class TestTheLockQuestion:
    def test_no_own_connection_is_needed(self, day) -> None:
        assert day.svc.lock_read_by_keyholder and "You don't have to connect anything" in day.svc._handle_chaster_connect(None).text
        ctx = SimpleNamespace(now=NOW, user=SimpleNamespace(id=day.user))
        for reply in (day.svc._handle_lock_status(ctx), day.svc._answer_chaster_status_question(ctx), day.svc._handle_chaster_status(ctx)):
            assert "I can't see a lock of yours right now" in reply.text and "chaster connect" not in reply.text
        day.svc.held_lock = lambda: SimpleNamespace(status=ChasterProviderStatus.LOCKED, is_frozen=True, fetched_at=NOW)
        day.svc.held_lock_days = lambda now: 3.4
        text = day.svc._answer_chaster_status_question(ctx).text
        assert "**locked**" in text and "frozen by your keyholder" in text and "running for 3 days" in text

    def test_the_model_gets_no_tool_that_sends_them_to_connect(self, day) -> None:
        assert getattr(day.rt.application_service._conversation_engine, "_tool_executor", None) is None


class TestAsking:
    def ready(self, day) -> None:
        day.rt.kinks.command(day.user, "kinks love bondage collar edging writing", NOW)
        day.ask("Gear: collar, cuffs, wand")

    @pytest.mark.parametrize("yes", ["Yes Sir, that's fine", "1", "I agree", "Ok"])
    def test_tasks_start_only_after_a_yes_to_who_sees_the_photos(self, day, yes) -> None:
        self.ready(day)
        assert ABOUT_PHOTOS in day.ask("Yes Sir, erotic tasks on please") and not day.rt.features.is_on(day.user, "erotic_tasks")
        said = (day.rt.everyday.press(user_id=day.user, row_id="photos", action="votes_yes", now=NOW) if yes == "1" else day.ask(yes))
        assert said.startswith("Good. Erotic tasks are on") and day.rt.features.is_on(day.user, "erotic_tasks")

    def test_a_no_keeps_them_off_and_a_later_yes_means_something_else(self, day) -> None:
        self.ready(day)
        day.svc.features_command(day.user, "erotic tasks on", NOW)
        assert "never counts against you" in day.ask("No, Sir") and not day.rt.features.is_on(day.user, "erotic_tasks")
        assert day.ask("Yes Sir") is None and not day.rt.features.is_on(day.user, "erotic_tasks")
        assert day.rt.everyday.press(user_id="someone-else", row_id="photos", action="votes_yes", now=NOW) == "That isn't one of the options."

    def test_without_photos_there_is_nothing_to_agree_to(self, day) -> None:
        self.ready(day)
        day.rt.everyday.photos = day.rt.own_words.photos = lambda: False
        said = day.ask("Yes Sir, erotic tasks on please")
        assert "No photo: you tell me when it's done" in said and day.rt.features.is_on(day.user, "erotic_tasks") and "community" not in said
        assert "Nobody sees a photo" in day.ask("How do tasks work?") and "Nobody sees a photo" in day.ask("Who sees my photos?")
        pressed = []
        day.rt.everyday.obedience = SimpleNamespace(open_task=lambda: {"id": "t1"}, press=lambda **kw: pressed.append(kw["action"]) or "Good.")
        assert day.ask("Done, Sir") == "Good." and day.ask("I've finished my task") == "Good." and pressed == ["done", "done"]
        day.rt.everyday.obedience = SimpleNamespace(open_task=lambda: None)
        assert day.ask("Done, Sir") is None                                                # no task is out: an ordinary message

    def test_the_numbered_answer_in_chaster(self, day) -> None:
        self.ready(day)
        for text in ("hi", "english", "male", "1"):                                        # onboarding
            day.e.say(text)
        asked = day.e.say("Thank you, Sir. Erotic tasks on")
        assert asked.endswith("Is that all right with you?") and "Answer with the number" not in asked      # D191: a yes-or-no has no list
        day.e.say("1")                                                                     # the number still works
        assert day.rt.features.is_on(day.user, "erotic_tasks")

    def test_yes_and_more_in_one_message(self, day) -> None:
        self.ready(day)
        day.ask("Erotic tasks on")
        assert day.ask("When is my next check-in?") is not None                            # another question in between closes nothing
        said = day.ask("Yes Sir, that's fine. I'm alone on weekdays from 9 to 3.")
        assert day.rt.features.is_on(day.user, "erotic_tasks") and "Saved: you're alone Monday to Friday, 09:00 to 15:00" in said

    def test_switching_on_is_explained_and_the_answer_is_kept(self, day) -> None:
        self.ready(day)
        day.ask("Yes Sir, erotic tasks on please")
        assert ASK_WHEN_ALONE in day.ask("Yes")
        assert "Monday to Friday, 09:00 to 15:00" in day.ask("Weekdays 9 to 3")
        assert day.rt.schedule.alone.hours.weekly()[0] == (time(9), time(15))
        assert "on those days" in day.svc.features_command(day.user, "schedule alone", NOW).lower()

    def test_a_bare_time_is_only_an_answer_after_the_question(self, day) -> None:
        assert day.ask("Weekdays 9 to 3") is None and day.rt.schedule.alone.hours.all() == {}

    def test_stopping_names_every_way(self, day) -> None:
        text = day.ask("I want to quit")
        assert all(w in text for w in ("`leave`", "`halt`", "emergency unlock", "`<feature> off`"))

    def test_back_means_back_only_while_something_is_open(self, day) -> None:
        assert day.ask("I'm back") is None
        ended = []
        day.rt.everyday.exemptions = SimpleNamespace(in_force=lambda u: "x1", end_early=lambda u, ident, now: ended.append(ident) or "Welcome back.")
        assert day.ask("I relocked, Sir") == "Welcome back." and ended == ["x1"]

    def test_the_safeword_goes_first_and_ends_the_task(self, day) -> None:
        stopped = []
        day.rt.everyday.obedience = SimpleNamespace(stop_today=lambda now: stopped.append(now) or True)
        day.svc.protocol_gate = lambda *a: "Address me properly."
        assert day.e.say("red") is not None
        assert day.svc.stop_word(day.user, "Red!", NOW).startswith("Stopped.") and stopped
        assert day.svc.stop_word("someone-else", "red", NOW) is None


class TestTheRules:
    @pytest.mark.parametrize("text, topic", [
        ("How do I earn a release?", "release"), ("Sir, how many tokens do I have?", "release"), ("Why is my lock frozen?", "frozen"), ("Who sees my photos?", "tasks"),
        ("What kind of tasks will I get?", "tasks"), ("What happens if I miss a check-in?", "missed"), ("How often should I check in, Sir?", "check_ins"),
        ("Do I have a safeword?", "safeword"), ("What is my trust score?", "trust"), ("Thank you Sir. How do releases work?", "release"),
        ("How can I bring up my honesty score?", "trust"), ("Do you keep a trust score?", "trust"), ("How do I raise my trust?", "trust")])
    def test_the_question_is_recognised(self, text, topic) -> None:
        assert rule_question(text) == topic

    @pytest.mark.parametrize("text", ["I missed a check-in", "How do I earn more money?", "I have a question about my lock", "My tasks at work are boring", "I trust you"])
    def test_ordinary_talk_is_no_question(self, text) -> None:
        assert rule_question(text) is None

    def test_the_answers_name_nothing_hidden(self, day) -> None:
        for topic in ("release", "frozen", "tasks", "missed", "check_ins", "safeword", "trust"):
            text = rule_answer(topic, day.rt.everyday.rules())
            hidden = ("token pool", "threshold", "conditioning", "%") + (() if topic == "trust" else ("score",))   # D208: the Trust score is named, never shown
            assert len(text) < 1200 and not any(w in text.lower() for w in hidden)
            assert re.search(r"\d\.\d", text) is None
        assert "Chaster's community votes" in rule_answer("tasks", day.rt.everyday.rules())
        assert rule_answer("trust", day.rt.everyday.rules()).startswith("I keep a score of how much I can trust you, but I don't show it.")
        assert "You earn it." in day.ask("How do I earn a release?")


class TestOnceForAnEarlierYes:
    def test_tasks_wait_for_the_answer_about_the_photos(self, day) -> None:
        tenant = day.e.reg.get(day.e.tenant_id)
        TestAsking().ready(day)
        day.rt.features.set(day.user, "erotic_tasks", True, NOW)
        for _ in range(2):                                                                 # a second start asks nothing again
            TenantFactory._ask_about_photos(day.rt, day.rt.core, tenant, NOW)
        with day.rt.core.transaction() as tx:
            rows = tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'settings:photos'")
        assert len(rows) == 1 and ABOUT_PHOTOS in rows[0]["text"] and not day.rt.features.is_on(day.user, "erotic_tasks")
        assert day.ask("Yes, that's fine").startswith("Good. Erotic tasks are on")


class TestShapedAroundThem:
    """D163 (owner, 2026-12-10: "From the messages he sent, personalise his lock and tasks")."""

    def with_tasks(self, day):
        gear = set()
        day.rt.everyday.obedience = SimpleNamespace(
            owned_gear=lambda: frozenset(gear), set_gear=lambda piece, owned, now, label=None: gear.add(piece), gear_name=lambda g: {"rower": "rowing machine"}.get(g, g),
            has_task_now=lambda: True, not_alone=lambda now: "Then there's no task now.", open_task=lambda: None)
        day.rt.own_words.attach(day.rt.everyday.obedience)
        return gear

    @pytest.mark.parametrize("text, pieces", [
        ("I train in my home gym (treadmill, rowing machine and dumbbells) most days", ["treadmill", "rower", "weights"]),
        ("At home I have resistance bands and an exercise bike", ["exercise_bike", "bands"]), ("I ran on the treadmill at the hotel", []),
        ("I don't have a gym at home, no treadmill", []), ("My gym is closed today", [])])
    def test_the_home_gym_in_a_message(self, text, pieces) -> None:
        assert gym_from_words(text) == pieces

    def test_it_is_asked_and_added_on_yes(self, day) -> None:
        """D165: nothing goes on their list without a yes."""
        from system.gear_talk import GearTalk
        gear = self.with_tasks(day)
        task = day.rt.everyday.obedience
        task.generic_names, task.gear_command = True, lambda user, text, now: gear.add(text.split()[2])
        day.rt.everyday.gear = GearTalk(user_id=day.user, obedience=task)
        asked = day.svc.noticed(day.user, "Good morning! I'll be in my home gym later, treadmill and rowing machine.", NOW)
        assert asked.text == "Do you want me to add a treadmill and a rowing machine to your gear?" and not gear
        assert day.ask("Yes") == "Added: treadmill and rowing machine. Tasks can use them from now on." and gear == {"treadmill", "rower"}
        assert day.svc.noticed(day.user, "Back from my home gym, treadmill done", NOW) is None

    def test_the_agreed_partner_weekend_is_told_once(self, day, monkeypatch) -> None:
        """D166, D167: only to a wearer who has it, and that they can open it alone only once their lock is set for it."""
        import system.composition as composition
        from exemptions.service import set_partner_weekend
        state, built = {"holds": False, "problems": []}, {}
        monkeypatch.setattr(composition, "build_wearer_lock_guard", lambda cfg, core, **kw: built.update(kw) or SimpleNamespace(
            run=lambda at: state["problems"], has_corrected=lambda lock: False, holds=lambda lock, at: state["holds"]))
        exemptions = SimpleNamespace(partner_possible=True, in_force=lambda user: None, weekend_opens_at=lambda user, at: None, last_opening=lambda lock: None)
        factory = day.e.supervisor._factory
        factory._shared = replace(factory._shared, keyholder_token_manager=object(), lock_client=object())
        day.rt.extra_ticks.clear()
        factory._lock_setup(day.rt, day.rt.core, None, SimpleNamespace(held_lock_id=lambda now=None: "lock-1"), exemptions, day.user)
        [(_name, tick)] = day.rt.extra_ticks

        def told():
            with day.rt.core.transaction() as tx:
                return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'settings:partner_weekend:once'")]

        set_partner_weekend(day.rt.core, day.user, True, NOW)
        tick(NOW)
        assert told() == [] and built["opening"](object(), NOW) is None          # halted: nothing yet; no weekend: the lock stays as it is
        state["holds"] = True
        tick(NOW + timedelta(minutes=16)), tick(NOW + timedelta(minutes=32))
        assert len(told()) == 1 and "a free release of 3 hours" in told()[0] and "If I don't answer on the weekend, open it without me" in told()[0]

    def test_a_treadmill_without_an_incline_changes_the_plan(self, day) -> None:
        """D180: said in an ordinary message, also in one from before this was read."""
        said, changes = "I'll do it, though my treadmill doesn't have an incline. A fast walk instead?", []
        everyday = day.rt.everyday
        plan = SimpleNamespace(adjust_plan=lambda change, now: not changes and bool(changes.append(change) or True), plan_in_force_since=lambda: NOW - timedelta(hours=2))
        everyday.custom = plan
        assert everyday.notice(day.user, "I like my treadmill", NOW) is None and changes == []
        line = everyday.notice(day.user, said, NOW)
        assert getattr(line, "text", line) == "(Saved: from now on your plan says a brisk walk instead of the uphill one.)" and everyday.notice(day.user, said, NOW) is None
        changes.clear()
        asked = []
        db = SimpleNamespace(get_user_messages_between=lambda a, b: asked.append((a, b)) or [(NOW, "Good morning"), (NOW, said)])
        TenantFactory._plan_fits(day.rt, db, NOW)
        assert len(changes) == 1 and asked == [(NOW - timedelta(hours=2), NOW)]
        TenantFactory._plan_fits(day.rt, SimpleNamespace(get_user_messages_between=lambda a, b: 1 / 0), NOW)                # never in the way of the start
        everyday.custom = None
        TenantFactory._plan_fits(day.rt, db, NOW)

    def test_gear_that_was_refused_is_saved_once(self, day) -> None:
        self.with_tasks(day)
        db = SimpleNamespace(get_user_messages_between=lambda a, b: [(NOW, "Gear add blindfold.  Gear add leash"), (NOW, "I have a collar"), (NOW, "gear add wand")])
        with day.rt.core.transaction() as tx:
            tx.execute("INSERT INTO obedience_gear (user_id, gear, owned, changed_at) VALUES (?, 'wand', 0, ?)", (day.user, NOW.isoformat()))
        tenant = day.e.reg.get(day.e.tenant_id)
        for _ in range(2):
            TenantFactory._gear_again(day.rt, day.rt.core, db, tenant, NOW)
        with day.rt.core.transaction() as tx:
            rows = tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'settings:gear_again'")
        assert len(rows) == 1 and rows[0]["text"].startswith("On your gear list now: blindfold and leash, for your tasks.")
        assert day.rt.everyday.obedience.owned_gear() == {"blindfold", "leash"}

    def test_the_list_shows_no_photo_when_none_is_needed(self, day) -> None:
        day.rt.kinks.command(day.user, "kinks love writing", NOW)
        assert "Photo:" in day.rt.kinks.command(day.user, "kink tasks", NOW)
        from obedience.service import without_photo
        day.rt.kinks.shown = without_photo
        said = day.rt.kinks.command(day.user, "kink tasks", NOW)
        assert "Photo" not in said and "(writing) Write" in said

    def test_the_question_stands_below_the_reply_and_the_model_knows_it(self, day, monkeypatch) -> None:
        from system.gear_talk import GearTalk
        gear = self.with_tasks(day)
        task = day.rt.everyday.obedience
        task.generic_names, task.gear_command = True, lambda user, text, now: gear.add(text.split()[2])
        for text in ("hi", "english", "male", "1"):
            day.e.say(text)
        day.rt.everyday.gear = GearTalk(user_id=day.user, obedience=task)
        seen, engine = {}, day.svc._conversation_engine
        real = engine.generate_response
        monkeypatch.setattr(engine, "generate_response", lambda **kw: seen.update(kw) or real(**kw))
        said = day.e.say("By the way, I have a collar and I like it")
        assert said.count("Do you want me to add a collar to your gear?") == 1 and "Answer with the number" not in said
        assert "do not say it is done" in seen["extra_system_context"] and seen["remember_exchange"] is True
        assert "Added: collar" in day.e.say("1") and gear == {"collar"}

    @pytest.mark.parametrize("text", ["I'm not alone anymore", "My sister just got home", "Someone's here", "Sir, my roommate is back", "Somebody walked in"])
    def test_somebody_is_home(self, text) -> None:
        assert says_not_alone(text)

    @pytest.mark.parametrize("text", ["My sister comes home at 5", "I'm alone until my wife is back", "Is somebody here?", "I'll tell you when my cousin is home", "My back hurts",
                                      "I'm home alone", "My mate is usually around on Sundays"])
    def test_that_is_not_now(self, text) -> None:
        assert not says_not_alone(text)

    def test_somebody_home_takes_the_task_off(self, day) -> None:
        self.with_tasks(day)
        assert day.ask("My sister just got home") is None                                  # they never said when they are alone: the buttons decide
        day.rt.schedule.alone.command("weekdays 9:00-15:00".split(), NOW)
        assert day.ask("My sister just got home").startswith("Then there's no task now. If you're alone again today")
        assert day.rt.schedule.alone.hours.get(NOW.date()) is None and day.rt.schedule.alone.hours.known(NOW.date())

    def test_everything_they_wrote_is_read_again(self, day) -> None:
        gear = self.with_tasks(day)
        day.rt.kinks.command(day.user, "kinks limit collar", NOW)
        said = day.rt.everyday.read_again([(NOW, "Kinks love collars exhibitionism clips"), (NOW, "Yes Sir"), (NOW, "I use my home gym, treadmill mostly.")], NOW)
        assert "New in your profile: clips (love), nudity (love)." in said and "never anything public" in said and "Your home gym counts now: treadmill." in said
        assert "You love clips, but I know of no clothespins or clamps. If you have some, just tell me." in said
        assert day.rt.kinks.levels()["collar"] == "limit" and gear == {"treadmill"} and "tasks fit you now" in said
        assert day.rt.everyday.read_again([(NOW, "Kinks love collars exhibitionism clips")], NOW) is None

    def test_at_the_next_start_once(self, day, monkeypatch) -> None:
        self.with_tasks(day)
        tenant = day.e.reg.get(day.e.tenant_id)
        db = SimpleNamespace(get_user_messages_between=lambda a, b: [(NOW, "Kinks love exhibitionism")])
        for _ in range(2):
            TenantFactory._read_again(day.rt, day.rt.core, db, tenant, NOW)
        with day.rt.core.transaction() as tx:
            rows = tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'settings:read_again'")
        assert len(rows) == 1 and "nudity (love)" in rows[0]["text"]

    def test_their_lock_is_set_up_by_a_tick_and_told(self, day, monkeypatch) -> None:
        import system.composition as composition
        built, ran = {}, []
        monkeypatch.setattr(composition, "build_wearer_lock_guard", lambda cfg, core, **kw: built.update(kw) or SimpleNamespace(run=lambda at: ran.append(at) or [],
                                                                                                                                    has_corrected=lambda lock: len(ran) > 1))

        def held(now=None):                                             # live, 2026-12-10: it reads the same database, so it can't be asked inside a write
            with day.rt.core.transaction() as tx:
                tx.fetch_one("SELECT 1 AS n")
            return "lock-1"

        source = SimpleNamespace(held_lock_id=held)
        factory = day.e.supervisor._factory
        factory._shared = replace(factory._shared, keyholder_token_manager=object(), lock_client=object())
        day.rt.extra_ticks.clear()
        factory._lock_setup(day.rt, day.rt.core, None, source, None, day.user)
        [(name, tick)] = day.rt.extra_ticks
        tick(NOW), tick(NOW + timedelta(minutes=5))

        def told():
            with day.rt.core.transaction() as tx:
                return [r["text"][:49] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE 'lock_setup:%'")]

        assert name == "lock setup" and len(ran) == 1 and built["busy"]() is False and built["lock_of"]() == "lock-1" and told() == []
        tick(NOW + timedelta(minutes=16)), tick(NOW + timedelta(minutes=32))
        assert len(ran) == 3 and told() == ["Your lock is set up for you now: only I give task"]

    def test_being_made_to_do_something_is_a_like(self) -> None:
        read = kinks_from_prose("For my kinks: I really enjoy bondage. I don't really enjoy service, but I can enjoy being made to do things, like deep throat a toy.")
        assert read.levels == {"bondage": "love", "service": "maybe", "oral": "like"}
        read = kinks_from_prose("As for kinks, I love being ordered naked when I'm home alone. Anything public is off limits.")
        assert read.levels == {"nudity": "love"} and read.hard

    def test_how_far_teasing_goes_follows_their_rating(self, day) -> None:
        from conversation_engine.prompt_builder import _render_wearer_profile
        assert "Teasing" not in _render_wearer_profile(day.rt.own_words.facts())
        day.rt.kinks.command(day.user, "kinks maybe humiliation", NOW)
        text = _render_wearer_profile(day.rt.own_words.facts())
        assert "Teasing: gentle and warm" in text and "Never an insult" in text and "No slogans" in text


class TestAnyWording:
    """D164 (a wearer's feedback, 2026-12-10: they thought a request had to be "as simple as possible")."""

    @pytest.mark.parametrize("text, switch", [
        ("I'd like to start doing erotic tasks if that's okay with you Sir", ("erotic tasks", "on")), ("Hi Sir, can we start with the tasks today?", ("erotic tasks", "on")),
        ("Can you turn off the tasks for now, I'm too busy this week", ("erotic tasks", "off")), ("I would like to pause the workouts", ("workouts", "off")),
        ("Let's do workouts as well", ("workouts", "on")), ("I have tasks at work today", None), ("My boss wants to start the tasks on Monday", None)])
    def test_switching(self, text, switch) -> None:
        assert switch_request(text) == switch

    def test_more_than_the_bare_words(self) -> None:
        assert all(wants_a_task(t) for t in ("Sir, may I have another task? I really enjoyed the last one", "Do you have anything else for me to do today?"))
        assert all(says_done(t) for t in ("I finished the task you gave me, it was great", "Done! That was hard", "Sir, I did exactly what you asked", "The task is done, Sir. Thank you"))
        assert not any(says_done(t) for t in ("I'm done, I need a coffee", "I finished work, finally", "If I finished the task, what happens?", "I haven't done the task yet, sorry"))
        assert says_back("I'm locked again, thank you for the break") and not says_back("I'm home, making dinner for everybody")
        assert says_not_alone("I have visitors now") and says_not_alone("I can't do it right now, someone is at home")
        assert never_again("I'm not into that, please don't give it to me again") and not never_again("I don't want to wait for that again")

    @pytest.mark.parametrize("text, topic", [("Can I skip today's task?", "skip"), ("How long do I have for a task?", "time"), ("What can I say to you?", "help"),
                                             ("When will I be released, Sir?", "release"), ("Do I have to use exact words?", "help")])
    def test_more_questions(self, day, text, topic) -> None:
        assert rule_question(text) == topic and len(rule_answer(topic, day.rt.everyday.rules())) > 80

    def test_only_one_certain_label_counts(self) -> None:
        assert read_label("TASKS_ON") == "TASKS_ON" and read_label(" task_done.") == "TASK_DONE"
        assert read_label("NONE") is None and read_label("TASKS_ON or TASKS_OFF") is None and read_label("I think so") is None and read_label(None) is None
        assert may_be_a_request("Could something naughty start soon?") and not may_be_a_request("Good morning Sir, I slept well") and not may_be_a_request("Yes")

    def test_a_guess_is_asked_and_only_a_yes_does_it(self, day) -> None:
        TestAsking().ready(day)
        day.rt.everyday.photos = lambda: False
        day.rt.everyday.meaning = lambda text: "TASKS_ON"
        for text in ("hi", "english", "male", "1"):
            day.e.say(text)
        asked = day.e.say("I was hoping the naughty part could begin")
        assert "Do you want your erotic tasks to start?" in asked and "1 = Yes" not in asked and not day.rt.features.is_on(day.user, "erotic_tasks")
        assert "Good. Erotic tasks are on" in day.e.say("yeah") and day.rt.features.is_on(day.user, "erotic_tasks")      # any yes (D191)
        assert day.ask("I was hoping the naughty part could begin") is None                # already on: nothing to ask

    def test_a_no_a_doubt_and_a_failure(self, day) -> None:
        TestAsking().ready(day)
        day.rt.everyday.meaning = lambda text: "TASKS_ON"
        assert day.ask("I was hoping the naughty part could begin") and day.ask("No") == "Then I misread you. Tell me in other words."
        assert day.ask("I was hoping the naughty part could begin")
        day.rt.everyday.meaning = lambda text: None
        assert day.ask("By the way, what a start of the week") is None and day.ask("Yes") is None         # another message in between closes the question
        def broken(text):
            raise RuntimeError("no model")
        day.rt.everyday.meaning = broken
        assert day.ask("I was hoping the naughty part could begin") is None and not day.rt.features.is_on(day.user, "erotic_tasks")

    def test_a_question_in_between_keeps_the_card_open(self, day) -> None:
        """Live, 2026-12-20: "what other tasks are there" closed "Do you want your erotic tasks to start?" and "yes i am ready" went to the model."""
        TestAsking().ready(day)
        day.rt.everyday.meaning = lambda text: "TASKS_ON"
        assert day.ask("will you give me tasks")
        day.rt.everyday.meaning = lambda text: None
        day.ask("what other tasks are there")
        said = day.ask("yes i am ready")
        assert said is not None and ("Erotic tasks are on" in said or "one thing to agree to first" in said)

    def test_never_that_one_again(self, day) -> None:
        day.rt.kinks.command(day.user, "kinks love nudity", NOW)
        day.rt.everyday.obedience = SimpleNamespace(last_task_key=lambda: "kink:nudity:1", has_task_now=lambda: False, open_task=lambda: None)
        assert day.ask("Please don't give me that one again, Sir").startswith("Gone for good") and "kink:nudity:1" in day.rt.kinks.rejected()
        day.rt.everyday.obedience = SimpleNamespace(last_task_key=lambda: None, has_task_now=lambda: False, open_task=lambda: None)
        assert day.ask("Please don't give me that one again, Sir") is None


class TestMentioning:
    def test_the_hours_are_kept_and_said_once(self, day) -> None:
        morning = NOW.replace(hour=9, minute=0)
        line = day.svc.noticed(day.user, "Good morning. I work from 8 to 5 but I'm home alone until 3.", morning)
        assert line.startswith("(Saved: you're alone today until 15:00") and "work day ends at 17:00, Monday to Friday" in line
        assert day.svc.noticed(day.user, "Good morning. I work from 8 to 5 but I'm home alone until 3.", morning) is None
        assert day.rt.own_words.facts()["alone"] is None or "15:00" in day.rt.own_words.facts()["alone"]

    def test_what_was_missed_is_told_once_with_the_question(self, day) -> None:
        text = day.rt.everyday.recover([(NOW.replace(hour=8), "I'm home alone until 3 today"), (NOW, "I work from 8 to 5")], NOW.replace(hour=9))
        assert "I have now:\n- you're alone today until 15:00" in text and "- your work day ends at 17:00, Monday to Friday." in text and ASK_WHEN_ALONE in text
        assert day.rt.everyday.recover([(NOW, "Good morning")], NOW) is None and HOURS_FIXED_AT.tzinfo is not None


def test_the_training_questions_are_wired_to_their_own_list(day) -> None:
    """D170: asked once by itself, with the equipment on their list, to somebody who likes exercise."""
    gear = set()
    day.rt.obedience = SimpleNamespace(gear_name=lambda g: {"treadmill": "treadmill"}[g], owned_gear=lambda: frozenset(gear | {"collar"}))
    day.e.supervisor._factory._training_interview(day.rt, day.rt.core, day.rt.everyday)
    tick = dict(day.rt.extra_ticks)["training interview"]

    def asked():
        with day.rt.core.transaction() as tx:
            return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'training:interview'")]

    tick(NOW)
    assert asked() == []
    day.rt.kinks.command(day.user, "kinks like exercise", NOW)
    tick(NOW)
    assert asked() == []
    gear.add("treadmill")
    tick(NOW), tick(NOW)
    assert len(asked()) == 1 and "So far I know: treadmill." in asked()[0]
