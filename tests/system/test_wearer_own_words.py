"""D160 (live, 2026-12-10): another wearer lists their gear, describes their kinks in sentences and asks who sets the tasks. Every example here is
invented. No network, no model."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from conversation_engine.prompt_builder import _render_wearer_profile
from system.wearer_own_words import FIXED_AT, OwnWords
from system.wearer_words import asks_who_sets_tasks, gear_from_words, kinks_from_prose
from tests.system.test_tenant_factory import NOW, World

GEAR = "Gear: leather collar, two pairs of handcuffs, a magic wand, buttplug, purple trampoline"
PROSE = ("I really enjoy bondage, impact and edging.  I somewhat enjoy writing tasks.  I don't really like service.  "
         "I love being told what to wear at home on Sundays.  Anything my neighbours could see is off limits.  Clips are a hard limit.")


class TestReading:
    def test_a_gear_list_in_their_words(self) -> None:
        found, unknown = gear_from_words(GEAR)
        assert [g for g, _l in found] == ["collar", "handcuffs", "wand", "butt_plug"] and unknown == ["purple trampoline"]
        assert gear_from_words("My toys are: black silicone dildo and my cage")[0] == [("dildo", "black silicone dildo")]

    @pytest.mark.parametrize("text", ["gear", "gear add collar", "gear remove collar, leash", "gear is great", "My gear at work is a laptop", "I cleaned my gear"])
    def test_talk_about_gear_is_no_list(self, text) -> None:
        assert gear_from_words(text) is None

    def test_sentences_about_kinks(self) -> None:
        read = kinks_from_prose(PROSE)
        assert read.levels == {"bondage": "love", "impact": "love", "edging": "love", "writing": "like", "service": "maybe", "clips": "limit"}
        assert read.hard == ["Anything my neighbours could see is off limits"]
        assert read.notes == ["I love being told what to wear at home on Sundays"]

    def test_too_much_of_it_lowers_the_wish(self) -> None:
        assert kinks_from_prose("About my kinks: I enjoy chores, but not too often.").levels == {"service": "maybe"}

    @pytest.mark.parametrize("text", ["I like my job and love my wife", "Exercise was great today and I love it", "Do you like bondage, anal and edging?",
                                      "I have no opinion on roleplay or impact or chores", "ok"])
    def test_ordinary_talk_rates_nothing(self, text) -> None:
        assert kinks_from_prose(text) is None

    @pytest.mark.parametrize("text", ["Should I add tasks to my lock?", "I'm not sure whether I should set my own tasks, Sir", "Who gives me the tasks?",
                                      "I just added 3 tasks", "Do the tasks come from you?"])
    def test_who_sets_the_tasks(self, text) -> None:
        assert asks_who_sets_tasks(text)

    @pytest.mark.parametrize("text", ["I finished the task", "What is my task today?", "The task was hard", "I added milk to my tea"])
    def test_a_task_itself_is_not_that_question(self, text) -> None:
        assert not asks_who_sets_tasks(text)


@pytest.fixture
def w(tmp_path):
    world = World(tmp_path)
    tenant = world.wearer("Rowan", "2000002")
    rt = world.factory.build(tenant.id)
    from obedience.service import ObedienceTasks
    ob = ObedienceTasks.__new__(ObedienceTasks)
    ob._core, ob.user_id, ob.default_owned, ob.generic_names = rt.core, rt.wearer_user_id, frozenset(), True
    rt.own_words.attach(ob)
    return SimpleNamespace(world=world, tenant=tenant, rt=rt, ob=ob, own=rt.own_words, user=rt.wearer_user_id)


class TestSaving:
    def test_gear_is_saved_under_their_own_names_and_shown(self, w) -> None:
        said = w.own.command(w.user, GEAR, NOW)
        assert w.ob.owned_gear() == {"collar", "handcuffs", "wand", "butt_plug"}
        assert "Your gear is saved: collar, handcuffs, magic wand, butt plug." in said and "purple trampoline" in said

    def test_kinks_are_saved_and_the_reply_shows_what_is_stored(self, w) -> None:
        w.rt.kinks.command(w.user, "kinks limit impact", NOW)
        w.rt.kinks.command(w.user, "kinks love writing", NOW)
        said = w.own.command(w.user, PROSE, NOW)
        levels = w.rt.kinks.levels()
        assert levels["bondage"] == "love" and levels["service"] == "maybe" and levels["clips"] == "limit"
        assert levels["impact"] == "limit" and "Still a limit, because you set it as one: impact" in said        # a sentence never lifts a limit
        assert levels["writing"] == "love" and "- Love: " in said and "writing" in said.split("- Love: ")[1].split("\n")[0]
        limits = w.rt.custom_tasks.limits()
        assert "neighbours" in limits["hard"] and "Sundays" in limits["likes"]

    def test_it_works_from_their_message_and_only_for_them(self, w) -> None:
        assert w.rt.application_service.everyday(w.user, PROSE, NOW).startswith("Saved, from your own words:")
        assert w.own.command("somebody-else", PROSE, NOW) is None and w.own.command(w.user, "Good morning, all fine here", NOW) is None

    def test_tasks_come_from_the_system(self, w) -> None:
        said = w.own.command(w.user, "Should I add tasks to my lock?", NOW)
        assert said.startswith("Tasks come from me. You never have to add any") and "Rate the kink areas first" in said
        w.own.command(w.user, PROSE, NOW)
        assert "say `erotic tasks on`" in w.own.about_tasks()
        w.rt.features.set(w.user, "erotic_tasks", True, NOW)
        assert "one a day in your free time" in w.own.about_tasks()

    def test_the_model_knows_it_and_who_gives_the_tasks(self, w) -> None:
        w.own.command(w.user, PROSE, NOW)
        text = _render_wearer_profile(w.own.facts())
        assert '"bondage"' in text and "HARD LIMITS, never suggest" in text and "neighbours" in text
        assert "only the system gives them" in text and "Never claim that you saved" in text


class TestWhatWasMissedBefore:
    def build(self, tmp_path, monkeypatch, texts, at=None):
        world = World(tmp_path)
        tenant = world.wearer("Rowan", "2000002")
        from database.database import Database
        monkeypatch.setattr(Database, "get_user_messages_between", lambda self, a, b: [(NOW, t) for t in texts])
        if at is not None:
            world.clock.set(at)
        rt = world.factory.build(tenant.id)
        world.factory.build(tenant.id)                                                     # a second start never tells it twice
        with rt.core.transaction() as tx:
            return rt, [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'settings:own_words'")]

    def test_it_is_saved_and_told_once(self, tmp_path, monkeypatch) -> None:
        rt, [text] = self.build(tmp_path, monkeypatch, [PROSE, "Should I add tasks to my lock?"])
        assert rt.kinks.levels()["bondage"] == "love" and "I went through everything you told me" in text and "mistake" not in text and "Tasks come from me" in text

    def test_nothing_missed_tells_nothing_and_later_it_never_runs(self, tmp_path, monkeypatch) -> None:
        assert self.build(tmp_path, monkeypatch, ["Good morning"])[1] == []
        (tmp_path / "b").mkdir()
        assert self.build(tmp_path / "b", monkeypatch, [PROSE], at=FIXED_AT + timedelta(days=8))[1] == []
