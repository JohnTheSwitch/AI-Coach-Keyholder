"""D291 (live, 2026-12-24): someone who relocked while the bot was off is not told to relock. Invented data, no network."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from chaster_execution.temporary_opening import OpeningStatus
from conversation_engine.prompt_builder import _render_held_lock
from exemptions.service import ExemptionService
from infrastructure.time_format import parse_iso
from system import composition
from system.self_report_wiring import opening_reader
from tests.lines.test_lines import NOW, core as make_core

USER = "u"
LATER = NOW + timedelta(hours=9)


@pytest.fixture
def reader(tmp_path, monkeypatch):
    core = make_core(tmp_path)
    with core.raw_connection() as conn:
        conn.execute("INSERT INTO wear_exemptions (id, user_id, status, created_at, kind, hours, decided_by, decided_at, expires_at, opened_at) "
                     "VALUES ('x', ?, 'approved', ?, 'exemption', 2, 'release', ?, ?, ?)",
                     (USER, NOW.isoformat(), NOW.isoformat(), (NOW + timedelta(hours=2)).isoformat(), NOW.isoformat()))
        conn.commit()
    monkeypatch.setattr(composition, "window_config_from", lambda cfg: SimpleNamespace(local=lambda at: at))
    asked = []

    def make(answer):
        class Opening:
            def status(self, *, opened_at):
                asked.append(opened_at)
                if isinstance(answer, Exception):
                    raise answer
                return answer
        read = opening_reader(None, core)
        read.chaster = ExemptionService(core=core, owner_user_id=None, penalties=None, opening=Opening()).read_overdue_opening
        return read
    make.asked = asked
    return make


def _text(opening) -> str:
    return _render_held_lock({"status": "locked", "opening": opening})


def test_relocked_while_the_bot_was_off_reads_as_locked(reader) -> None:
    at = NOW + timedelta(hours=5)
    text = _text(reader(OpeningStatus(is_open=False, relocked_at=at))(USER, LATER))
    assert "IS locked again" in text and f"at {at.strftime('%H:%M')}" in text and "never tell him to relock" in text
    assert "has not relocked" not in text and reader.asked == [parse_iso(NOW.isoformat())]


def test_closed_without_a_time_is_still_locked(reader) -> None:
    text = _text(reader(OpeningStatus(is_open=False, relocked_at=None))(USER, LATER))
    assert "IS locked again" in text and "relocked," in text


@pytest.mark.parametrize("answer", [OpeningStatus(is_open=True, relocked_at=None), None, RuntimeError("no network")])
def test_open_or_unreadable_stays_as_it_was(reader, answer) -> None:
    assert "has not relocked it yet" in _text(reader(answer)(USER, LATER))


def test_chaster_is_not_asked_while_the_time_still_runs(reader) -> None:
    assert "OFF right now" in _text(reader(OpeningStatus(is_open=True, relocked_at=None))(USER, NOW + timedelta(hours=1)))
    assert reader.asked == []
