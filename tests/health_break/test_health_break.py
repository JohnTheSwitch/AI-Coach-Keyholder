"""D290 (owner, 2026-12-23): a health break stops the demanding parts, the days still count, and it ends on his word or after 7 days."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from claude_ops.service import CommandRefused
from health_break.service import ASK_BEFORE, LENGTH, HealthBreak, PausedOrResting, get_health_break, health_break_between_in_transaction
from infrastructure.database import Database as CoreDatabase
from infrastructure.time_format import iso
from system.claude_ops_wiring import build_claude_ops
from tests.migrated import apply_all_migrations

T0 = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)
ME = "u-owner"


@pytest.fixture
def hb(tmp_path):
    core = CoreDatabase(tmp_path / "h.db")
    apply_all_migrations(core)
    b = HealthBreak(core, user_id=ME)
    b.core = core
    return b


def notices(core) -> list:
    with core.transaction() as tx:
        return tx.fetch_all("SELECT dedupe_key, text, actions_json FROM notifications ORDER BY created_at, dedupe_key")


def test_it_runs_seven_days_and_only_once(hb) -> None:
    assert hb.start(" Knee ", reason="r", now=T0) and hb.start("knee", reason="r", now=T0) is None and hb.start(" ", reason="r", now=T0) is None
    assert hb.is_on(T0) and hb.is_on(T0 + LENGTH - timedelta(minutes=1)) and not hb.is_on(T0 + LENGTH)
    [told] = notices(hb.core)
    assert "your knee" in told["text"] and "healthbreak:over:" in told["actions_json"]


@pytest.mark.parametrize("words", ["My knee is better", "my knee\u2019s fine now", "Knee feels much better!", "end health break", "the health break is over"])
def test_his_plain_word_ends_it(hb, words) -> None:
    hb.start("knee", reason="r", now=T0)
    assert "over" in hb.command(ME, words, T0 + timedelta(days=2)).text
    assert not hb.is_on(T0 + timedelta(days=2))


@pytest.mark.parametrize("words", ["my knee isn't better", "my knee is not better", "my knee is a bit better", "I hope my knee gets better, it still hurts",
                                   "good morning", "I'm fine", "when my knee is better I'll run"])
def test_anything_else_leaves_it_alone(hb, words) -> None:
    hb.start("knee", reason="r", now=T0)
    assert hb.command(ME, words, T0 + timedelta(days=1)) is None
    assert hb.is_on(T0 + timedelta(days=1)) and len(notices(hb.core)) == 1


def test_better_inside_a_longer_message_is_asked_once_a_day(hb) -> None:
    hb.start("knee", reason="r", now=T0)
    for h in (20, 21):
        assert hb.command(ME, "Today I clean my room. My knee doesn't hurt anymore, so that's nice.", T0 + timedelta(hours=h)) is None
    asked = notices(hb.core)[1:]
    assert len(asked) == 1 and "healthbreak:keep:" in asked[0]["actions_json"] and hb.is_on(T0 + timedelta(hours=21))


def test_without_a_break_his_words_are_not_taken(hb) -> None:
    assert hb.command(ME, "my knee is better", T0) is None and hb.command("other", "end health break", T0) is None
    assert hb.morning_question(T0) is None and hb.tone(T0) is None


def test_it_asks_a_day_before_and_still_hurts_gives_seven_more(hb) -> None:
    bid = hb.start("knee", reason="r", now=T0)
    hb.tick(T0 + LENGTH - ASK_BEFORE - timedelta(minutes=1))
    assert len(notices(hb.core)) == 1
    at = T0 + LENGTH - ASK_BEFORE
    hb.tick(at)
    hb.tick(at + timedelta(minutes=1))
    assert len(notices(hb.core)) == 2
    assert "goes on" in hb.command(ME, "it still hurts", at + timedelta(minutes=2)).text
    assert hb.is_on(at + LENGTH) and hb.press(user_id=ME, row_id=bid, action="keep", now=at + timedelta(days=2)).startswith("Then it goes on")
    assert "over" in hb.press(user_id=ME, row_id=bid, action="over", now=at + timedelta(days=3))
    assert "already over" in hb.press(user_id=ME, row_id=bid, action="keep", now=at + timedelta(days=3))


def test_no_answer_ends_it_with_a_notice(hb) -> None:
    hb.start("knee", reason="r", now=T0)
    hb.tick(T0 + LENGTH)
    hb.tick(T0 + LENGTH + timedelta(minutes=1))
    assert sum("is over" in n["text"] for n in notices(hb.core)) == 1
    with hb.core.transaction() as tx:
        assert health_break_between_in_transaction(tx, ME, iso(T0 + timedelta(days=6)), iso(T0 + timedelta(days=8)))
        assert not health_break_between_in_transaction(tx, ME, iso(T0 + timedelta(days=8)), iso(T0 + timedelta(days=9)))
        assert not health_break_between_in_transaction(tx, ME, iso(T0 - timedelta(days=2)), iso(T0 - timedelta(days=1)))


def test_the_parts_that_stop_read_it_like_a_vacation(hb) -> None:
    class Never:
        def is_paused(self, _u, _at) -> bool:
            return False
    either = PausedOrResting(Never(), hb.core)
    assert not either.is_paused(ME, T0)
    hb.start("knee", reason="r", now=T0)
    assert either.is_paused(ME, T0) and not either.is_paused("other", T0)


def test_claude_starts_it_and_can_order_nothing_meanwhile(hb) -> None:
    class CheckIns:
        def order_photo_by_claude(self, now, *, reason):
            return "row"
    h = build_claude_ops(hb.core, owner_user_id=ME, check_ins=CheckIns(), health_break=hb)._handlers
    assert "ordered" in h["photo-check"]({}, "r", T0)
    assert "started" in h["health-break-start"]({"what": "knee"}, "r", T0)
    with pytest.raises(CommandRefused):
        h["photo-check"]({}, "r", T0)
    with pytest.raises(CommandRefused):
        h["health-break-start"]({"what": "knee"}, "r", T0)
    assert h["health-break-end"]({}, "r", T0) == "health break ended" and get_health_break(hb.core, ME, T0) is None
    with pytest.raises(CommandRefused):
        h["health-break-end"]({}, "r", T0)
