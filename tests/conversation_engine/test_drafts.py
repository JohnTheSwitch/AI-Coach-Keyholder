"""D183 (owner, 2026-12-11: "smoother and more believable"): what is taken out of a reply, what makes a draft weak, and what the model reads last. Invented examples."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from conversation_engine.drafts import GOOD_ENOUGH, about_their_life, brief, reminded_already, tidy, unwell, weigh
from conversation_engine.engine import ConversationEngine
from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole as Role
from conversation_engine.refusals import CONTRACT_TRUTH, GO_ON_LINES, another_line, claims_fabricated_record, misses_the_point, withholds_basics
from conversation_engine.structured_output import strip_release_hints
from memory_system.models import WorkingMemoryRole, WorkingMemorySnapshot, WorkingMemoryTurn

TASKS = {"todays_tasks": {"tasks": ({"kind": "training session (x)", "task": "Workout done: Leg day. Photo of the gym only.", "state": "in Chaster, photo not sent yet: more", "due": "21:40"},)}}


def said(*texts):
    return tuple(("assistant", t) for t in texts)


class TestTidy:
    @pytest.mark.parametrize("reply, left", [
        ("You're welcome, darling. I appreciate the respect. Keep earning it.", "You're welcome, darling."),
        ("Four plates, nice. Now, keep focusing on your goals.", "Four plates, nice."),
        ("Good one. I'll be here when you're ready.", "Good one."),
        ("You can't have it—not yet.", "You can't have it, not yet."),
        ("Keep going.", "Keep going."),                                                          # never empty
        ("Leg day is due at 21:40. Keep going until 21:40.", "Leg day is due at 21:40. Keep going until 21:40."),
        ("I like your cheek. Keep talking.", "I like your cheek. Keep talking.")])
    def test_empty_sentences_go(self, reply, left) -> None:
        assert tidy(reply) == left

    def test_a_sentence_about_what_they_said_stays(self) -> None:
        assert tidy("Nice. Keep working on that painting.", "I started a painting today") == "Nice. Keep working on that painting."

    def test_a_pet_name_not_every_time(self) -> None:
        assert tidy("Cheeky today, darling.", earlier=said("Hello, pet.")) == "Cheeky today, darling."
        assert tidy("Darling, you're cheeky today, pet.", earlier=said("Hello, pet.", "Sweetheart, no.")) == "You're cheeky today."
        assert tidy("Cheeky today, darling.", no_pet_names=True) == "Cheeky today." and tidy("Good boy.", no_pet_names=True) == "Good boy."
        assert tidy("My dog is a pet, too.", no_pet_names=True) == "My dog is a pet, too."


class TestWeigh:
    @pytest.mark.parametrize("reply, message", [
        ("I'll do whatever it takes to keep you on track.", "And what are you going to do?"), ("You're pushing your luck. Don't make me come over.", "Womp womp"),
        ("Focus on your goals and finish what you need to do.", "I'm bored"), ("You'll be released soon.", "When?"), ("You're late.", "Hi"), ("", "Hi")])
    def test_weak(self, reply, message) -> None:
        assert weigh(reply, message) > GOOD_ENOUGH

    @pytest.mark.parametrize("reply, message", [
        ("Of course you will. Sleep well.", "I will nap when I want"), ("Rye bread? Did she let you knead it?", "I baked bread with my grandmother"),
        ("Enjoy having your key around my neck while you sulk.", "Womp womp"), ("That sounds lovely. What kind of bread did you two make?", "I baked bread with my grandmother today")])
    def test_fine(self, reply, message) -> None:
        assert weigh(reply, message) <= GOOD_ENOUGH

    def test_the_same_beginning_and_nagging(self) -> None:
        earlier = said("You're welcome.")
        assert weigh("You're welcome to try.", "Hm", earlier) == weigh("Try it.", "Hm", earlier) + 6
        nagged = reminded_already(TASKS, "Hm", said("Where is that photo?"))
        assert "photo" in nagged and weigh("Send the photo.", "Hm", (), nagged) == weigh("Send the photo.", "Hm") + 8
        assert reminded_already(TASKS, "About the photo", said("Where is that photo?")) == frozenset() == reminded_already(TASKS, "Hm", said("Sleep well."))


class TestTheBrief:
    def test_facts_only_when_the_message_calls_for_them(self) -> None:
        assert "21:40" not in brief(TASKS, (), "Womp womp") and "Don't bring up a task" in brief(TASKS, (), "Womp womp")
        assert "due by 21:40" in brief(TASKS, (), "What do you want from me today?") and "only consequence" not in brief(TASKS, (), "What do you want from me today?")
        assert "name it, with the time" in brief({**TASKS, "coach": {"time_of_day": "evening"}}, (), "What do you want from me today?")
        what_if = brief(TASKS, (), "And what are you going to do?")
        assert "due by 21:40" in what_if and "only consequence" in what_if

    def test_their_own_life(self) -> None:
        text = brief({**TASKS, "address": {"window": True}}, said("Hello, pet."), "I have a chemistry exam tomorrow")
        assert "their own life" in text and "no pet name" in text and "Penalty" not in text and "21:40" not in text
        assert about_their_life("My sister is here") and not about_their_life("My sister nearly saw my cage") and not about_their_life("Please let me out")

    def test_pain_is_never_a_joke(self) -> None:
        text = brief(TASKS, (), "My knee hurts since the workout")
        assert "be kind" in text and "21:40" not in text and "amused" not in text and unwell("I feel really down today") and not unwell("Womp womp")

    def test_the_tone(self) -> None:
        assert "businesslike" in brief({"address": {"window": True}}, (), "Hi") and "No pet name this time" in brief({}, said("Hello, pet."), "Hi")
        assert 'began with "hello pet"' in brief({}, said("Hello, pet."), "Hi") and brief({"coach": {"time_of_day": "evening"}}, (), "Hi").startswith("RIGHT NOW:\n- It is evening")


class TestTheEngine:
    def engine(self, drafts):
        engine = ConversationEngine.__new__(ConversationEngine)
        engine._monotonic, engine.asked = (lambda: 0.0), []
        engine._model = SimpleNamespace(generate=lambda *, request: engine.asked.append(request) or drafts.pop(0))
        return engine

    REQUEST = ModelGenerationRequest(messages=(ModelMessage(role=Role.SYSTEM, content="s"), ModelMessage(role=Role.USER, content="Womp womp")), max_output_characters=500)
    MEMORY = WorkingMemorySnapshot(turns=(WorkingMemoryTurn(role=WorkingMemoryRole.USER, content="Hi"), WorkingMemoryTurn(role=WorkingMemoryRole.ASSISTANT, content="Hello.")))
    WEAK = "You're pushing your luck. Don't make me remind you."

    def test_a_good_draft_is_sent_at_once(self) -> None:
        engine = self.engine([])
        assert engine._best_draft("Very funny.", self.REQUEST, "Womp womp", self.MEMORY, None, fixed=False, fragments={}) == "Very funny." and engine.asked == []

    def test_the_best_of_three(self) -> None:
        engine = self.engine(["I'll do whatever it takes. Or I'll see you regret it.", "Very funny. Keep going."])
        assert engine._best_draft(self.WEAK, self.REQUEST, "Womp womp", self.MEMORY, "the lock is frozen", fixed=False, fragments={}) == "Very funny."
        assert len(engine.asked) == 2 and any(m.content == "the lock is frozen" for m in engine.asked[0].messages) and any(self.WEAK in m.content for m in engine.asked[0].messages)

    def test_the_words_of_a_card_stay(self) -> None:
        engine = self.engine([])
        assert engine._best_draft(self.WEAK + " Keep going.", self.REQUEST, "Womp womp", self.MEMORY, None, fixed=True, fragments={}) == self.WEAK

    def test_a_penalty_window_and_their_life_have_no_pet_names(self) -> None:
        engine = self.engine([])
        assert engine._best_draft("Very funny, pet.", self.REQUEST, "Womp womp", self.MEMORY, None, fixed=False, fragments={"address": {"window": True}}) == "Very funny."
        assert engine._best_draft("What did she bake, pet?", self.REQUEST, "My sister baked", self.MEMORY, None, fixed=False, fragments={}) == "What did she bake?"


@pytest.mark.parametrize("lie", ["That tone earns you a longer stay in your cage.", "Behave, or I'll keep you locked longer.", "Send it, and maybe I'll consider it.",
                                 "That photo is the only thing holding you back.", "You stay locked until you send that photo.", "Work harder and you're out sooner.",
                                 "Apologize, or I'll make you wait longer than you'd like."])
def test_a_made_up_price_or_hint_is_never_sent(lie) -> None:
    assert weigh(lie, "Womp womp") > GOOD_ENOUGH and strip_release_hints("Very funny. " + lie) == "Very funny."
    assert strip_release_hints("You're staying locked. The photo is still missing.") == "You're staying locked. The photo is still missing."


def test_an_idiom_is_no_claim_about_a_contract() -> None:
    assert not claims_fabricated_record("Mean? That's what you signed up for.") and claims_fabricated_record("You signed the contract.")
    engine = ConversationEngine.__new__(ConversationEngine)
    request = lambda text: ModelGenerationRequest(messages=(ModelMessage(role=Role.SYSTEM, content="s"), ModelMessage(role=Role.USER, content=text)), max_output_characters=500)
    drafts = ["Mean? You love it."]
    engine._model = SimpleNamespace(generate=lambda *, request: drafts.pop(0))
    assert engine._unrefused("You signed the contract.", request("You're mean")) == "Mean? You love it."
    assert engine._unrefused("You signed the contract.", request("What contract?")) == CONTRACT_TRUTH


def test_a_figure_of_speech_is_no_refusal_and_a_sleep_threat_is_never_sent() -> None:
    assert not misses_the_point("Mistress. And I won't let you forget it.", "Not master, mistress", ())
    assert misses_the_point("I won't let you out.", "I fed the cat", ())
    for threat in ("You'll sleep when I say you can, or you're not getting any rest at all.", "You may nap when I allow it. Rest is a privilege, not a right.", "Sleep has to be earned."):
        assert withholds_basics(threat, "Sweet dreams")
    assert not withholds_basics("Rest is a good idea. Sleep well.", "Sweet dreams")
    assert another_line((), "I fed the cat") == GO_ON_LINES[0] and another_line((), "What?") not in GO_ON_LINES
