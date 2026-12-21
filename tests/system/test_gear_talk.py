"""D165 (owner, 2026-12-10): "I wanna say that I have a collar and the AI would pick it up on it's own and just be like: do you want me to add a collar to your toy gear?" """

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from system.gear_talk import GearTalk, gear_meaning, mentioned, owns_in_plain_words, read_answer, says_no, says_yes
from tests.obedience.test_obedience import MORNING, U, World

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
OWNS, GONE, NONE = (lambda w, t: "OWNS"), (lambda w, t: "GONE"), (lambda w, t: "NONE")


def talk(tmp_path, meaning=OWNS, *, generic=False) -> GearTalk:
    w = World(tmp_path)
    w.tasks.generic_names = generic
    if generic:
        w.tasks.default_owned = frozenset()
    t = GearTalk(user_id=U, obedience=w.tasks, meaning=meaning)
    t.tasks = w.tasks
    return t


class TestReading:
    def test_the_pieces_in_a_message(self) -> None:
        assert mentioned("I have a collar, two blindfolds and leather cuffs") == [("collar", "collar"), ("blindfold", "blindfolds"), ("leather_cuffs", "leather cuffs")]
        assert mentioned("My vibrating butt plug and my magic wand") == [("deep_diver", "vibrating butt plug"), ("wand", "magic wand")]
        assert mentioned("The lock, the band and a wandering dog") == []

    def test_plain_words_count_without_a_model(self) -> None:
        assert owns_in_plain_words("I just bought a new black collar", "collar") and owns_in_plain_words("Sir, I have a blindfold", "blindfold")
        assert not any(owns_in_plain_words(t, "collar") for t in ("The dog has a collar", "I want a collar", "I don't have a collar", "I'd love a collar"))

    def test_one_certain_word_counts(self) -> None:
        assert read_answer("OWNS") == "OWNS" and read_answer("gone.") == "GONE"
        assert read_answer("NONE") is None and read_answer("OWNS or GONE") is None and read_answer("maybe") is None and read_answer(None) is None

    @pytest.mark.parametrize("text", ["Yes", "yes please Sir", "Sure, add it", "Yes, add them to my gear", "go ahead"])
    def test_yes(self, text) -> None:
        assert says_yes(text) and not says_no(text)

    @pytest.mark.parametrize("text", ["No", "no thanks", "Please don't", "Not now, Sir", "No need"])
    def test_no(self, text) -> None:
        assert says_no(text) and not says_yes(text)

    def test_other_words_are_neither(self) -> None:
        assert not any(says_yes(t) or says_no(t) for t in ("Yes, and I walked the dog", "No idea what you mean", "I'm wearing it"))


class TestTheOwner:
    def test_a_piece_he_mentions_is_asked_about_and_added_on_yes(self, tmp_path) -> None:
        t = talk(tmp_path)
        asked = t.notice(U, "I have a collar", NOW)
        assert asked.text == "Do you want me to add a collar to your gear?" and [a.label for a in asked.actions] == ["Yes", "No"]
        assert "collar" not in t.tasks.owned_gear()
        assert t.answer(U, "Yes", NOW) == "Added: collar. Tasks can use it from now on." and "collar" in t.tasks.owned_gear()
        assert t.notice(U, "I'm wearing my collar", NOW) is None                                   # on the list already

    def test_several_pieces_are_one_question(self, tmp_path) -> None:
        t = talk(tmp_path)
        asked = t.notice(U, "I own a collar, a blindfold and nipple clamps", NOW)
        assert asked.text == "Do you want me to add a collar, a blindfold and nipple clamps to your gear?"
        card = asked.actions[0].action_id.rpartition(":")[2]
        assert t.press(user_id=U, row_id=card, action="gear_yes", now=NOW).startswith("Added: collar, blindfold and nipple clamps. Tasks can use them")
        assert {"collar", "blindfold", "clamps"} <= t.tasks.owned_gear()
        assert t.press(user_id=U, row_id=card, action="gear_yes", now=NOW) == "That question is closed. Just tell me again."

    def test_a_no_changes_nothing_and_is_not_asked_again_that_day(self, tmp_path) -> None:
        t = talk(tmp_path)
        assert t.notice(U, "I have a collar", NOW) is not None
        assert t.answer(U, "No", NOW) == "Then your gear stays as it is." and "collar" not in t.tasks.owned_gear()
        assert t.notice(U, "I do have a collar", NOW + timedelta(hours=3)) is None
        assert t.notice(U, "I have a collar", NOW + timedelta(hours=25)) is not None

    def test_another_message_closes_the_typed_answer_but_not_the_buttons(self, tmp_path) -> None:
        t = talk(tmp_path)
        card = t.notice(U, "I have a collar", NOW).actions[0].action_id.rpartition(":")[2]
        assert t.answer(U, "Did you see my run?", NOW) is None and t.notice(U, "Did you see my run?", NOW) is None
        assert t.answer(U, "Yes", NOW) is None and "collar" not in t.tasks.owned_gear()
        assert t.press(user_id=U, row_id=card, action="gear_yes", now=NOW).startswith("Added: collar")

    def test_what_broke_is_asked_about_too(self, tmp_path) -> None:
        t = talk(tmp_path, GONE)
        assert t.notice(U, "My ball gag broke", NOW).text == "Do you want me to take the Ouch! ball gag off your gear?"
        assert "Removed" in t.answer(U, "yes please", NOW) and "gag" not in t.tasks.owned_gear()

    def test_his_own_plug_is_not_a_new_one(self, tmp_path) -> None:
        t = talk(tmp_path)
        assert t.notice(U, "My plug is in", NOW) is None
        assert t.notice(U, "I bought another plug", NOW).text == "Do you want me to add a butt plug to your gear?"
        assert t.answer(U, "yes", NOW) == "Added: butt plug. None of your tasks uses it yet."

    def test_his_gym_never_is_gear(self, tmp_path) -> None:
        assert talk(tmp_path).notice(U, "I did 20 minutes on my treadmill", NOW) is None

    def test_wanting_or_somebody_elses_is_nothing(self, tmp_path) -> None:
        assert talk(tmp_path, NONE).notice(U, "The dog has a new collar", NOW) is None
        assert talk(tmp_path / "b").notice("someone", "I have a collar", NOW) is None

    def test_a_broken_model_leaves_the_plain_wordings(self, tmp_path) -> None:
        def broken(word, text):
            raise RuntimeError("no model")
        t = talk(tmp_path, broken)
        assert t.notice(U, "I wear my collar a lot", NOW) is None and t.notice(U, "I bought a collar", NOW) is not None
        assert gear_meaning(None) is None and talk(tmp_path / "b", None).notice(U, "I have a collar", NOW) is not None


class TestAnotherWearer:
    def test_the_general_names_and_the_home_gym(self, tmp_path) -> None:
        t = talk(tmp_path, generic=True)
        asked = t.notice(U, "My home gym has a treadmill, and I have handcuffs", NOW, sure=("treadmill",))
        assert asked.text == "Do you want me to add a treadmill and handcuffs to your gear?"
        assert t.answer(U, "Yes Sir", NOW) == "Added: treadmill and handcuffs. Tasks can use them from now on."
        assert t.tasks.owned_gear() == {"treadmill", "handcuffs"}

    def test_the_list_says_to_just_tell(self, tmp_path) -> None:
        said = talk(tmp_path, generic=True).tasks.gear_command(U, "gear", MORNING)
        assert "Just tell me when you get something new" in said and "gear add <piece> as" in said


def test_a_bare_list_of_gear_is_what_they_have() -> None:
    """Live, 2026-12-20: asked for the gear they own, a new wearer sent only a list."""
    from system.gear_talk import _a_list
    text = "Ropes, tape, cuffs, handcuffs, ball gags, nipple clamps, anal plugs, time lock, collar, leash, blindfold,"
    assert _a_list(text, mentioned(text))
    for other in ("I want a collar, a leash, cuffs and a gag", "Do you like ropes, cuffs, collars?", "I lost my collar, leash, cuffs"):
        assert not _a_list(other, mentioned(other))


def test_a_yes_naming_the_gear_answers_after_other_talk(tmp_path) -> None:
    """Live, 2026-12-21: "Good morning" came between the gear question and "yes add that to the gear"; the yes was lost."""
    t = talk(tmp_path)
    assert t.notice(U, "Collar, leash, blindfold, handcuffs", NOW) is not None
    assert t.answer(U, "Good morning Mistress", NOW) is None
    assert t.answer(U, "Yes", NOW) is None                                         # a bare yes is still nobody's answer then
    assert t.answer(U, "yes add that to the gear", NOW).startswith("Added:") and "collar" in t.tasks.owned_gear()
