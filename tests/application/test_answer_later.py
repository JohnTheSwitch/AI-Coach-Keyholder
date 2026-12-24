"""D205 (live, 2026-12-14): a wearer's question met a model that was still loading and got "I can't generate a response right now". For another
wearer the model is asked once more, and if it still can't, nothing is sent and the message is answered on a later tick. Invented texts."""

from __future__ import annotations

from datetime import timedelta

from conversation_engine.model_types import LLMGenerationError
from tests.application.test_check_in_listener import build, core  # noqa: F401
from tests.application.test_chaster_llm_tool_integration import NOW, _incoming

UNAVAILABLE = "I can't generate a response right now. Please try again shortly."


class Down:
    def __init__(self, fails: int) -> None:
        self.fails = fails

    def __call__(self, real):
        def generate(*, request):
            if self.fails > 0:
                self.fails -= 1
                raise LLMGenerationError("model_unavailable")
            return real(request=request)
        return generate


def _service(core, tmp_path, fails):  # noqa: F811
    service = build(core, tmp_path, None)
    model = service._conversation_engine._model
    model.generate = Down(fails)(model.generate)
    return service, model


def test_a_second_try_answers_at_once(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 1)
    service.answer_later = True
    assert service.handle_message(_incoming("Are my tasks also in the app?", "m1")).text == "plain conversational reply"


def test_nothing_is_sent_and_it_is_answered_later(core, tmp_path) -> None:  # noqa: F811
    service, model = _service(core, tmp_path, 2)
    service.answer_later = True
    reply = service.handle_message(_incoming("Are my tasks also in the app?", "m1"))
    assert reply.held and not reply.text
    assert service.answer_later_now(NOW + timedelta(minutes=5)) == 1
    with core.transaction() as tx:
        [row] = tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key LIKE 'conversation:later:%'")
    assert row["text"] == "plain conversational reply"
    assert service.answer_later_now(NOW + timedelta(minutes=10)) == 0


def test_still_down_it_waits_for_the_next_try(core, tmp_path) -> None:  # noqa: F811
    service, model = _service(core, tmp_path, 4)
    service.answer_later = True
    assert service.handle_message(_incoming("Are my tasks also in the app?", "m1")).held
    assert service.answer_later_now(NOW + timedelta(minutes=5)) == 0
    assert service.answer_later_now(NOW + timedelta(minutes=6)) == 0                 # not before LATER_EVERY
    assert service.answer_later_now(NOW + timedelta(minutes=8)) == 1


def test_the_owner_still_hears_it(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 2)
    assert service.handle_message(_incoming("Are my tasks also in the app?", "m1")).text == UNAVAILABLE


def test_a_restart_does_not_lose_what_waits(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 2)
    service.answer_later = True
    assert service.handle_message(_incoming("Are my tasks also in the app?", "m1")).held
    again, _model = _service(core, tmp_path, 0)                                    # a new process: nothing left in memory
    again.answer_later = True
    assert again.answer_later_now(NOW + timedelta(minutes=5)) == 1
    assert again.answer_later_now(NOW + timedelta(minutes=10)) == 0


def test_what_waited_too_long_is_dropped(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 2)
    service.answer_later = True
    assert service.handle_message(_incoming("Are my tasks also in the app?", "m1")).held
    assert service.answer_later_now(NOW + timedelta(hours=13)) == 0
    with core.transaction() as tx:
        assert tx.fetch_all("SELECT 1 FROM waiting_messages") == []


def test_nothing_that_waited_is_answered_once_forgotten(core, tmp_path) -> None:  # noqa: F811
    service, _model = _service(core, tmp_path, 2)
    service.answer_later = True
    message = _incoming("Are my tasks also in the app?", "m1")
    assert service.handle_message(message).held
    with core.transaction() as tx:
        [row] = tx.fetch_all("SELECT user_id FROM waiting_messages")
    service._forget_waiting(row["user_id"])
    assert service.answer_later_now(NOW + timedelta(minutes=5)) == 0
