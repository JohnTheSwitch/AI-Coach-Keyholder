"""D179, D180 (live, 2026-12-11): a wearer asked when their release comes and got one sentence four times; a question was taken for a request; a plan asked for an incline the
treadmill doesn't have. Invented examples; no model, no network."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as N

import pytest

from conversation_engine.refusals import MISSED_LINES, another_line, misses_the_point, same_reply
from protocol.service import is_request
from system.release_status import NOT_YOURSELF, ReleaseStatus, asks_to_open_it_himself, is_release_question
from training.adjust import flat_walk, without_incline
from training.how_to import how_to

NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
FIRST = "I can't unlock you early. Focus on your goals and keep working toward them."
NEARLY = "I can't unlock you early. Keep working toward your goals and focus on them."


class TestTheSameAnswer:
    def test_nearly_the_same_words_are_a_repeat(self) -> None:
        assert same_reply(FIRST, NEARLY) and misses_the_point(NEARLY, "please let me out", (("user", "when am I released?"), ("assistant", FIRST)))
        assert not same_reply(FIRST, "I can't unlock you early. Tell me how your day at the lake went, and what you had for dinner.")
        assert not same_reply("Good. Go on.", "Good.")

    @pytest.mark.parametrize("reply", ["Be patient. You'll know when the time is right.", "You’ll know when it's time."])
    def test_the_wearer_never_decides_when(self, reply) -> None:
        assert misses_the_point(reply, "when am I released?", ())

    def test_a_line_that_was_not_just_said(self) -> None:
        assert another_line(()) == MISSED_LINES[0] and another_line((("assistant", MISSED_LINES[0]),)) == MISSED_LINES[1]
        assert another_line(tuple(("assistant", line) for line in MISSED_LINES)) == MISSED_LINES[0]
        assert not any(misses_the_point(line, "what?", ()) for line in MISSED_LINES)


class TestAQuestionIsNoRequest:
    @pytest.mark.parametrize("text", ["Does that mean I can unlock myself whenever I want to?", "When can I get a release?", "Why can’t I unlock it?", "What happens if I release myself?"])
    def test_questions(self, text) -> None:
        assert not is_request(text)

    @pytest.mark.parametrize("text", ["Can I get a hygiene opening?", "I need an exemption", "Let me cum", "I want to be released, can you unlock me"])
    def test_requests_still_need_a_please(self, text) -> None:
        assert is_request(text)


class TestReleaseAnswers:
    def status(self, **kw) -> ReleaseStatus:
        return ReleaseStatus(user_id="u", holds=lambda: ([], 0), supervision_domains=lambda: [], supervision_end=lambda *a, **k: None, window_config=None, **kw)

    @pytest.mark.parametrize("text", ["When will I get to cum", "When am I allowed to cum again?", "when can I finally orgasm?", "When do I get a release?"])
    def test_when(self, text) -> None:
        assert is_release_question(text) and self.status().answer("u", text, NOW).text.startswith("Nothing holds your release right now. You don't have a token yet")

    @pytest.mark.parametrize("text", ["When will I get to come home", "I came home late", "When will dinner come"])
    def test_other_talk(self, text) -> None:
        assert not is_release_question(text) and self.status().answer("u", text, NOW) is None

    @pytest.mark.parametrize("text", ["I will know when the time is right? Does that mean I can unlock myself whenever I want to?", "Can I unlock myself?", "So I can let myself out any time I want?"])
    def test_himself(self, text) -> None:
        assert asks_to_open_it_himself(text) and self.status().answer("u", text, NOW).text == NOT_YOURSELF
        assert "weekend" in self.status(opens_weekend=lambda: True).answer("u", text, NOW).text

    @pytest.mark.parametrize("text", ["It hurts. Can I unlock myself?", "I'm bleeding! Can I unlock myself?", "Can I unlock myself in an emergency?"])
    def test_health_is_never_told_no(self, text) -> None:
        assert not asks_to_open_it_himself(text) and self.status().answer("u", text, NOW) is None


class TestTheTreadmill:
    PLAN = {"exercises": [{"key": "hill", "name": "Treadmill, uphill walk", "note": "some incline", "unit": "min"}, {"key": "squat", "name": "Squat", "note": ""}], "sessions": {}}

    @pytest.mark.parametrize("text", ["I'll do that, though my treadmill doesn’t have the option to raise the incline.", "My treadmill has no incline", "There is no incline on my treadmill"])
    def test_it_is_read(self, text) -> None:
        assert without_incline(text)

    @pytest.mark.parametrize("text", ["The treadmill was great, the incline killed me", "I don't like the treadmill", "My treadmill is broken", "I raised the incline"])
    def test_other_talk(self, text) -> None:
        assert not without_incline(text)

    def test_only_the_wording_changes(self) -> None:
        new = flat_walk(self.PLAN)
        assert new["exercises"][0] == {"key": "hill", "name": "Treadmill, brisk walk", "note": "flat and fast, so you breathe harder but can still talk", "unit": "min"}
        assert new["exercises"][1] == self.PLAN["exercises"][1] and self.PLAN["exercises"][0]["name"] == "Treadmill, uphill walk" and flat_walk(new) is None
        assert how_to("Treadmill, brisk walk").startswith("Walk as fast as you can without running")
