"""D280: a program that fills the graphics card hands the replies to the smaller model before anything times out. Nothing real is read."""

from __future__ import annotations

import pytest

from application.reply_guard import finish_reply
from conversation_engine import ollama_adapter
from conversation_engine.ollama_adapter import OllamaConversationModel
from system.graphics_load import FRESH_SECONDS, GraphicsLoad, heaviest_of


def test_the_desktop_and_the_model_do_not_count() -> None:
    assert heaviest_of("3234|dwm\n6218|SomeEditor\n7471|llama-server\n1100|Browser\n") == ("SomeEditor", 6218)
    assert heaviest_of("3234|dwm\n7471|llama-server\n9000|\nnonsense") is None


def test_it_is_read_again_only_when_old_and_a_failure_changes_nothing() -> None:
    at, answers, reads = [0.0], [("Editor", 6000), ("Editor", 900), OSError("no counters")], []

    def read():
        reads.append(1)
        found = answers[len(reads) - 1]
        if isinstance(found, Exception):
            raise found
        return found

    load = GraphicsLoad(read, clock=lambda: at[0], background=False)
    assert load.busy() and load.busy() and len(reads) == 1
    at[0] += FRESH_SECONDS
    assert not load.busy() and len(reads) == 2
    at[0] += FRESH_SECONDS
    assert not load.busy() and len(reads) == 3


def test_the_smaller_model_answers_while_the_card_is_full() -> None:
    adapter = OllamaConversationModel.__new__(OllamaConversationModel)
    adapter._model_name, adapter._fallback = "big", "small"
    try:
        ollama_adapter.set_card_busy(lambda: True)
        assert adapter._current() == "small"
        adapter._fallback = None
        assert adapter._current() == "big"
        ollama_adapter.set_card_busy(lambda: 1 / 0)
        assert adapter._current() == "big"
    finally:
        ollama_adapter.set_card_busy(None)


@pytest.mark.parametrize("said, better", [
    ("Mm, darling, I heard you're starting your holidays today.", "Mm, darling, you're starting your holidays today."),
    ("Good. I hear that you have a day off.", "Good. You have a day off."),
    ("I heard you\u2019re home early.", "You\u2019re home early."),
    ("I heard you. Now get to work.", "I heard you. Now get to work."),
])
def test_what_they_just_said_is_not_hearsay(said, better) -> None:
    assert finish_reply(said, "I am home") == better
