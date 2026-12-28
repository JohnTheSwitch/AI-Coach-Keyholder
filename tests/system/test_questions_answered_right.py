"""D198 (live, 2026-12-12/13): a wearer's questions and answers that got the wrong reply. Every example here is invented. No network, no model."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from conversation_engine.prompt_builder import _RELEASE_GENERAL_RULE
from exemptions.service import is_hygiene_request
from system.wearer_requests import says_done
from system.wearer_rules import RuleFacts, answers_again, hygiene_answer, rule_answer, rule_question
from tests.system.test_tenant_factory import NOW
from tests.system.test_wearer_everyday import Day, TestAsking

FACTS = RuleFacts(quiet="22:00 and 07:00", answer_minutes=60, release_hours=2, tasks="Tasks come from me.", hygiene=(4, 20), partner_weekend=True)


@pytest.fixture
def day(tmp_path, monkeypatch):
    return Day(tmp_path, monkeypatch)


class TestDoneForTheDay:
    @pytest.mark.parametrize("text", ["All right, my training for the day is finished", "Done with my training for today", "my exercises for tonight are done"])
    def test_the_day_may_follow_the_workout(self, text) -> None:
        assert says_done(text, workout=True)

    @pytest.mark.parametrize("text", ["My run from yesterday is done and dusted", "If my workout for the day is done, can I rest?", "I'm done for the day, off to bed"])
    def test_still_not_done(self, text) -> None:
        assert not says_done(text, workout=True)


class TestRuleQuestions:
    @pytest.mark.parametrize("text", [
        "Hello Sir, I'm doing fine and keeping busy, and I wanted to ask, could I earn tokens toward a release one day? Not now, just in general. "
        "I like it when the answer is up to you, and I will accept whatever you decide about it.",
        "Thanks Miss. Do you have any idea how often I'll be let out if I behave?  E.g., once a week?", "How often will I get a release?",
        "Is there a token system?", "Can I earn tokens somehow?"])
    def test_tokens(self, text) -> None:
        assert rule_question(text) == "release"

    @pytest.mark.parametrize("text", [
        "Morning! How does the weekend opening work again? Do I have to wait for your approval before the hygiene opening on Saturday? What should I do if "
        "you're offline?",
        "How does the weekend opening work?", "Do I need to ask you before I use the hygiene opening?", "Can I open it myself?"])
    def test_hygiene(self, text) -> None:
        assert rule_question(text) == "hygiene"

    @pytest.mark.parametrize("text", ["I need a hygiene break", "I had a lovely walk. My knee is fine.", "How often do you write to me?", "Are there any other rules?"])
    def test_not_these(self, text) -> None:
        assert rule_question(text) is None

    def test_the_hygiene_answer_names_the_free_weekend_only_when_it_is_on(self) -> None:
        said = hygiene_answer(FACTS)
        assert "20 minutes" in said and "4 a week" in said and "you don't ask me" in said and "3 hours" in said and "emergency unlock" in said
        plain = hygiene_answer(RuleFacts(quiet="22:00 and 07:00", answer_minutes=60, release_hours=2, tasks="x"))
        assert "Saturday" not in plain and "minutes" not in plain and "emergency unlock" in plain

    def test_the_chat_model_never_denies_the_tokens(self) -> None:
        assert "Never say there are no tokens" in _RELEASE_GENERAL_RULE and "never give a number" in _RELEASE_GENERAL_RULE


class TestHygieneRequests:
    @pytest.mark.parametrize("text", ["Can you please remind me how the hygiene break goes?", "Do I need to ask for a hygiene opening on the weekend?",
                                      "How does the hygiene opening work?"])
    def test_a_question_about_it_opens_nothing(self, text) -> None:
        assert not is_hygiene_request(text)

    @pytest.mark.parametrize("text", ["hygiene break", "Can I have a hygiene opening please?", "I need a hygiene break, how does it work today?",
                                      "Sir, may I please have a hygiene break? I need to clean the cage."])
    def test_a_request_still_does(self, text) -> None:
        assert is_hygiene_request(text)


class TestAnsweredAgain:
    def test_a_question_with_a_wrong_reply_is_answered_once(self) -> None:
        rows = [("2026-12-01T10:00:00Z", "user", "Quick one, Sir, can I earn tokens?"), ("2026-12-01T10:00:00Z", "assistant", "No tokens here, sorry."),
                ("2026-12-01T11:00:00Z", "user", "How does the hygiene opening work?"), ("2026-12-01T11:00:00Z", "assistant", "You can have a 20-minute opening now."),
                ("2026-12-01T12:00:00Z", "user", "Lovely day"), ("2026-12-01T12:00:00Z", "assistant", "It is.")]
        said = answers_again(rows, FACTS)
        assert said.startswith("About your questions earlier:") and rule_answer("release", FACTS) in said and hygiene_answer(FACTS) in said

    def test_a_right_reply_is_left_alone(self) -> None:
        rows = [("2026-12-01T10:00:00Z", "user", "How do I earn a release?"), ("2026-12-01T10:00:00Z", "assistant", rule_answer("release", FACTS))]
        assert answers_again(rows, FACTS) is None


class TestTheQuestionAfterARestart:
    def _asking(self, day, label="TASKS_ON"):
        TestAsking().ready(day)
        day.rt.everyday.photos = lambda: False
        day.rt.everyday.meaning = lambda text: label
        return day.rt.everyday

    def test_a_yes_after_a_restart_still_counts(self, day) -> None:
        everyday = self._asking(day)
        assert day.ask("I was hoping the naughty part could begin")
        card = everyday._meant[0]
        everyday._open_meant = None                                     # the process started again; the card's buttons are still there
        said = everyday.press(user_id=day.user, row_id=card, action="meant_yes", now=NOW)
        assert "Erotic tasks are on" in said and day.rt.features.is_on(day.user, "erotic_tasks")

    def test_a_question_closed_meanwhile_stays_closed(self, day) -> None:
        everyday = self._asking(day)
        assert day.ask("I was hoping the naughty part could begin")
        card = everyday._meant[0]
        everyday.meaning = lambda text: None
        assert day.ask("By the way, what a start of the week") is None
        assert everyday.press(user_id=day.user, row_id=card, action="meant_yes", now=NOW) == "That question is closed. Just tell me again."
        assert not day.rt.features.is_on(day.user, "erotic_tasks")

    def test_its_typed_options_go_when_it_closes(self, day) -> None:
        everyday = self._asking(day)
        for text in ("hi", "english", "male", "1"):
            day.e.say(text)
        assert "Do you want your erotic tasks to start?" in day.e.say("I was hoping the naughty part could begin")
        everyday.meaning = lambda text: None
        day.e.say("By the way, what a start of the week")
        assert "That question is closed" not in day.e.say("yes") and not day.rt.features.is_on(day.user, "erotic_tasks")

    def test_a_done_task_must_still_be_the_same_task(self, day) -> None:
        everyday = self._asking(day, "TASK_DONE")
        task = {"id": "aaaabbbb-0000-4000-8000-000000000001", "catalog_key": "training:upper"}
        pressed = []
        everyday.obedience = SimpleNamespace(open_task=lambda: task, has_task_now=lambda: True,
                                             press=lambda **kw: pressed.append(kw["row_id"]) or "Good. Your task counts as done.")
        assert "is it done?" in day.ask("Workout's in the bag")
        card = everyday._meant[0]
        everyday._open_meant = None
        task = {"id": "ccccdddd-0000-4000-8000-000000000002", "catalog_key": "training:legs_a"}           # the next day's task is out now
        assert everyday.press(user_id=day.user, row_id=card, action="meant_yes", now=NOW + timedelta(hours=12)).startswith("That question is closed")
        assert pressed == []

    def test_another_day_is_not_asked_about(self, day) -> None:
        everyday = self._asking(day, "TASK_DONE")
        everyday.obedience = SimpleNamespace(open_task=lambda: {"id": "aaaabbbb-0000-4000-8000-000000000001", "catalog_key": "training:upper"}, has_task_now=lambda: True)
        assert day.ask("Got yesterday's leg session finished, Sir") is None


class TestAYesAfterTheDeadline:
    """D203: "is it done?" asked from a message sent before the deadline; the yes came after the task failed."""

    def test_the_yes_counts_from_when_it_was_said(self, day) -> None:
        everyday = TestTheQuestionAfterARestart()._asking(day, "TASK_DONE")
        task, late = {"id": "aaaabbbb-0000-4000-8000-000000000001", "catalog_key": "training:upper"}, []
        everyday.obedience = SimpleNamespace(open_task=lambda: task, has_task_now=lambda: True,
                                             done_in_time=lambda prefix, said, now: late.append((prefix, said)) or "Counted: your workout is done.")
        assert "is it done?" in day.ask("Workout's in the bag")
        task = None                                                     # it failed as missed meanwhile
        assert day.ask("Yes Sir, my upper body workout is done") == "Counted: your workout is done."
        assert late and late[0][0] == "aaaabbbb" and abs((late[0][1] - NOW).total_seconds()) < 2

    def test_not_for_another_task(self, day) -> None:
        everyday = TestTheQuestionAfterARestart()._asking(day, "TASK_DONE")
        everyday.obedience = SimpleNamespace(open_task=lambda: {"id": "aaaabbbb-0000-4000-8000-000000000001", "catalog_key": "training:upper"},
                                             has_task_now=lambda: True, done_in_time=lambda *a: None, press=lambda **kw: "pressed")
        assert "is it done?" in day.ask("Workout's in the bag")
        card = everyday._meant[0]
        everyday._open_meant = None
        everyday.obedience.open_task = lambda: {"id": "ccccdddd-0000-4000-8000-000000000002", "catalog_key": "training:legs_a"}
        assert everyday.press(user_id=day.user, row_id=card, action="meant_yes", now=NOW).startswith("That question is closed")


class TestTasksInChaster:
    """D204 (live, 2026-12-14): "are my tasks in Chaster's tasks section too?" met a model that was not loaded. Invented wording."""

    @pytest.mark.parametrize("text", ["Sir, for a workout of the day, are you also placing it in the 'tasks' section of Chaster? I only said here it was done.",
                                      "Do I have to mark my workouts as done in Chaster?", "Are my tasks also in Chaster?"])
    def test_it_is_a_rule_question(self, text) -> None:
        assert rule_question(text) == "chaster_tasks"

    def test_not_other_chaster_talk(self) -> None:
        assert rule_question("Is Chaster down?") is None and rule_question("I like the Chaster app") is None

    def test_the_answer_fits_their_photos(self) -> None:
        assert "one of them is enough" in rule_answer("chaster_tasks", FACTS.__class__(**{**FACTS.__dict__, "photos": False}))
        assert "Send its photo there" in rule_answer("chaster_tasks", FACTS)

    def test_a_reply_that_failed_is_answered_once(self) -> None:
        said = answers_again([("a", "user", "Are my tasks also in Chaster?"), ("b", "assistant", "I can't generate a response right now.")], FACTS, ("chaster_tasks",))
        assert said.startswith("About your question earlier:") and "every task I give you" in said
        assert answers_again([("a", "user", "Are my tasks also in Chaster?"), ("b", "assistant", "I can't generate a response right now.")], FACTS) is None


@pytest.mark.parametrize("text, wanted", [("Thank you Sir. Are you able to give a task now?", True), ("Would you be willing to give me a task?", True),
                                          ("Can you give a task to my friend?", False), ("I gave a task to him", False)])
def test_asking_whether_a_task_can_come(text, wanted) -> None:
    """D206 (live, 2026-12-14): "are you able to give a task now?" went to the model, which was not there."""
    from system.wearer_requests import wants_a_task
    assert wants_a_task(text) is wanted


class TestAnOfferOfTime:
    """D311 (live, 2026-12-28): a wearer offered time for a task in a check-in answer and nothing came. Invented wording."""

    HERE = NOW.replace(hour=10, minute=0, second=0, microsecond=0)
    OFFER = "I'm off today. You can send me chore tasks and you can send me a kinky task, as long as it's done before 4pm. Then I bake bread."

    @pytest.mark.parametrize("text, end", [(OFFER, 16), ("I have time for an erotic task until 15:00", 15), ("You could give me a task today, before 2pm", 14)])
    def test_it_is_read_with_its_time(self, text, end) -> None:
        from system.wearer_requests import offers_time_for_a_task
        hours = offers_time_for_a_task(text, self.HERE)
        assert hours is not None and hours[0].hour == 10 and hours[1].hour == end

    @pytest.mark.parametrize("text", ["You can give me a task tomorrow before 4pm", "You can't give me a task before 4pm", "Can you give me a task before 4pm?",
                                      "You can give me exercise tasks until 4pm", "If you can give me a task before 4pm I'd be happy", "You can give me a task", "You can give me advice until 4pm",
                                      "You can give me a task before 9am"])
    def test_other_talk_is_no_offer(self, text) -> None:
        from system.wearer_requests import offers_time_for_a_task
        assert offers_time_for_a_task(text, self.HERE) is None

    def _ready(self, day, free=True, planned=True):
        everyday, plans = day.rt.everyday, []
        everyday._on = lambda feature: True
        everyday.obedience = SimpleNamespace(day_is_free=lambda now: free, plan_today=lambda now: plans.append(now) or planned, has_task_now=lambda: False)
        everyday.gear = None
        return everyday, plans

    def test_the_hours_are_kept_and_the_task_is_planned(self, day) -> None:
        everyday, plans = self._ready(day)
        said = everyday.notice(day.user, self.OFFER, self.HERE)
        said = getattr(said, "text", said)
        here = everyday._local(self.HERE)
        assert "a task comes today" in said and "whether you're alone" in said and len(plans) == 1 and everyday._alone.hours.covers(here)
        assert everyday.offered(self.OFFER, self.HERE) is None and len(plans) == 1              # once

    def test_not_when_today_had_its_task_or_for_yesterdays_words(self, day) -> None:
        everyday, plans = self._ready(day, free=False)
        assert everyday.offered(self.OFFER, self.HERE) is None
        everyday, plans = self._ready(day)
        assert everyday.offered(self.OFFER, self.HERE, at=self.HERE - timedelta(days=1)) is None and plans == []

    def test_a_missed_offer_is_taken_up_at_the_next_start(self, day) -> None:
        from system.tenant_factory import TenantFactory
        everyday, plans = self._ready(day)
        core = day.rt.features._core
        db = SimpleNamespace(get_user_messages_between=lambda a, b: [(self.HERE - timedelta(hours=1), self.OFFER)])
        for _ in range(2):
            TenantFactory._offered_today(day.rt, core, db, self.HERE)
        with core.transaction() as tx:
            rows = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE 'settings:offered:%'")]
        assert len(rows) == 1 and rows[0].startswith("You offered") and len(plans) == 1


def test_an_offered_day_really_gets_its_task(tmp_path) -> None:
    from tests.obedience.test_obedience import MORNING, World
    w = World(tmp_path)
    assert w.tasks.day_is_free(MORNING) and w.tasks.plan_today(MORNING)
    assert not w.tasks.day_is_free(MORNING) and w.row()["status"] == "planned"
