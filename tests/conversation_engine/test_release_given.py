"""D329 (live, 2026-12-30): a release that was given is never denied afterwards. Invented words and times; no network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from conversation_engine.context_providers.held_lock_provider import HeldLockContextProvider
from conversation_engine.engine import ConversationEngine
from conversation_engine.model_types import ModelGenerationRequest, ModelMessage, ModelMessageRole
from conversation_engine.prompt_builder import _render_held_lock
from conversation_engine.refusals import denies_release, misses_the_point, release_facts
from exemptions.service import get_last_release
from infrastructure.time_format import iso
from memory_system.models import WorkingMemorySnapshot
from system import composition
from system.self_report_wiring import just_released_reader, last_release_reader, make_self_reports
from system.wearer_requests import says_back
from tests.infractions.test_caged_orgasm import Signals
from tests.lines.test_lines import core as make_core

USER = "u"
NOW = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
RELEASE = {"from": "today at 14:05", "relocked": "today at 14:40"}
DENIAL = "I don't see any release on record. You used it without permission."


@pytest.mark.parametrize("reply", [
    DENIAL, "You came? Careful, you know better than to go without permission.", "But I didn't give you one. That's a rule break.", "You broke the rules, pet.",
    "If you're claiming a release I never authorized, we have a problem.", "You were not allowed to come.", "I\u2019ll have to look into that. You came."])
def test_a_denial_is_recognised(reply) -> None:
    assert denies_release(reply, "I had my release today")


@pytest.mark.parametrize("reply, message", [
    ("Good. I hope you enjoyed it.", "I came so hard"), (DENIAL, "I came in the cage just now"), ("No excuses. That's a rule break.", "I skipped the dishes"),
    (release_facts(RELEASE), "Did you give me a release?")])
def test_other_replies_pass(reply, message) -> None:
    assert not denies_release(reply, message)


def _engine(answers):
    asked, engine = [], ConversationEngine.__new__(ConversationEngine)
    engine._model = SimpleNamespace(generate=lambda *, request: asked.append(request) or answers.pop(0))
    return engine, asked


def test_it_is_written_again_without_the_earlier_denials_and_else_told_from_the_records() -> None:
    message = lambda role, text: ModelMessage(role=role, content=text)
    request = ModelGenerationRequest(messages=(message(ModelMessageRole.SYSTEM, "s"), message(ModelMessageRole.USER, "I came"), message(ModelMessageRole.ASSISTANT, DENIAL),
                                               message(ModelMessageRole.USER, "You allowed it")), max_output_characters=500)
    empty = WorkingMemorySnapshot(turns=())
    engine, asked = _engine(["Of course I did. Good boy."])
    assert engine._stands_by_the_release(DENIAL, request, "You allowed it", empty, None, RELEASE) == "Of course I did. Good boy."
    assert all(m.content != DENIAL for m in asked[0].messages) and any("today at 14:05" in m.content for m in asked[0].messages)
    engine, _ = _engine([DENIAL])
    assert engine._stands_by_the_release(DENIAL, request, "You allowed it", empty, None, RELEASE) == release_facts(RELEASE)
    engine, asked = _engine([])
    assert engine._stands_by_the_release("Good.", request, "You allowed it", empty, None, RELEASE) == "Good." and asked == []


def test_a_bare_number_is_no_answer() -> None:
    assert misses_the_point("1", "You did allow it, look above", ()) and not misses_the_point("3.", "How many are left?", ())


def _opened(core, id_, at, *, relocked=None, decided_by="release", kind="exemption") -> None:
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_by, decided_at, expires_at, opened_at, relocked_at) "
                     "VALUES (?, ?, 'ended', ?, ?, 2, ?, ?, ?, ?, ?)", (id_, USER, iso(at), kind, decided_by, iso(at), iso(at + timedelta(hours=2)), iso(at),
                                                                         iso(relocked) if relocked else None))
        conn.commit()


def test_the_model_is_told_of_it_for_two_days(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(composition, "window_config_from", lambda cfg: SimpleNamespace(local=lambda at: at))
    core = make_core(tmp_path)
    read = last_release_reader(None, core)
    assert read(USER, NOW) is None
    _opened(core, "h", NOW - timedelta(hours=5), decided_by="allowance", kind="hygiene")
    assert read(USER, NOW) is None
    at = NOW - timedelta(hours=4)
    _opened(core, "r", at, relocked=at + timedelta(minutes=30))
    assert read(USER, NOW) == {"from": "today at 14:00", "relocked": "today at 14:30"}
    assert read(USER, NOW + timedelta(days=1))["from"] == "yesterday at 14:00" and read(USER, NOW + timedelta(days=3)) is None
    fragment = HeldLockContextProvider(get_latest=lambda: None, last_release=read).provide_context(subject_key=USER, now=NOW)
    text = _render_held_lock(fragment.data)
    assert "started today at 14:00, and he relocked today at 14:30" in text and "never say there was none" in text and "unlocked" not in text
    _opened(core, "h2", NOW - timedelta(hours=1), decided_by="allowance", kind="hygiene")
    assert get_last_release(core, USER, NOW - timedelta(days=1))["newest"] is False


def test_words_about_the_release_are_no_confession(tmp_path) -> None:
    core, signals = make_core(tmp_path), Signals()
    offer, check = make_self_reports(signals, hygiene_domain="hygiene", routine_domain="routine", released_now=lambda now: False,
                                     just_released=just_released_reader(core, USER))
    hygiene, caged = "I ended the opening. I came a lot.", "I came"
    assert check(hygiene, NOW) == "hygiene" and check(caged, NOW) == "caged"
    at = NOW - timedelta(hours=1)
    _opened(core, "r", at, relocked=at + timedelta(minutes=30))
    assert check(hygiene, NOW) is None and check(caged, NOW) is None and offer(USER, hygiene, NOW) is None and offer(USER, caged, NOW) is None
    assert check("I came in the cage", NOW) == "caged" and check(caged, NOW + timedelta(hours=4)) == "caged"
    _opened(core, "h", NOW, decided_by="allowance", kind="hygiene")
    assert check(hygiene, NOW + timedelta(minutes=5)) == "hygiene"


def test_back_in_my_lock_ends_it() -> None:
    assert says_back("I'm back in my lock")
