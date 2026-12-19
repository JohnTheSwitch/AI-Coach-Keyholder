"""D243 (live, 2026-12-19): the model said "I don't keep a count of your lines here" while 140 were owed."""

from __future__ import annotations

from conversation_engine.context_providers.lines_owed_provider import LinesOwedContextProvider
from conversation_engine.prompt_builder import _render_lines_owed
from lines.service import LineService, get_lines_owed
from tests.lines.test_lines import NOW, U, assign, core


def test_owed_sets_reach_the_model_and_it_is_told_never_to_deny_them(tmp_path) -> None:
    db = core(tmp_path)
    s = LineService(db, user_id=U)
    assign(s, db, "penalty_warning.recorded")
    fragment = LinesOwedContextProvider(read=lambda u: get_lines_owed(db, u)).provide_context(subject_key=U, now=NOW)
    text = _render_lines_owed(fragment.data)
    assert "he owes 20 lines" in text and "My keyholder trusts me" in text and "never say he owes none" in text


def test_none_owed_says_so_and_a_failed_read_leaves_it_out(tmp_path) -> None:
    db = core(tmp_path)
    assert _render_lines_owed(get_lines_owed(db, U)).startswith("Lines (from the records): he owes none right now.")

    def broken(_u):
        raise RuntimeError("db gone")
    assert LinesOwedContextProvider(read=broken).provide_context(subject_key=U, now=NOW) is None
