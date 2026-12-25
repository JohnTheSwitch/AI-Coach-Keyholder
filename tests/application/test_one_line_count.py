"""D297 (live, 2026-12-25): many lines, one per message, get one count. No network."""

from types import SimpleNamespace

from application.models import OutgoingMessage, more_follows
from application.service import ApplicationService


def run(*texts, held_last=False):
    me, out = SimpleNamespace(), []
    for i, text in enumerate(texts):
        last = i == len(texts) - 1
        token = more_follows.set(not last)
        try:
            out.append(ApplicationService._one_count(me, "u", OutgoingMessage(text=text, held=held_last and last)))
        finally:
            more_follows.reset(token)
    return [r.text for r in out if not r.held]


def test_one_count_for_a_batch() -> None:
    assert run("1 counted, 19 to go.", "1 counted, 18 to go.", "1 counted, 17 to go.") == ["3 counted, 17 to go."]
    assert run("1 counted, 1 to go.", "1 counted. That's all of them. Good.") == ["2 counted. That's all of them. Good."]
    assert run("1 counted, 2 to go.") == ["1 counted, 2 to go."]


def test_other_replies_stay() -> None:
    assert run("1 counted, 9 to go.", "Good evening.") == ["Good evening.\n\n1 counted, 9 to go."]
    assert run("1 counted, 9 to go.", "", held_last=True) == ["1 counted, 9 to go."]
    note = "1 counted, 9 to go. 1 line didn't match exactly and didn't count."
    assert run(note, "Hello.") == [note, "Hello."]
