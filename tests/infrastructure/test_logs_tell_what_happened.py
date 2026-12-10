"""D155 (owner, 2026-12-10: "Make sure that everything has sufficient logs for you to know what happened"). Each test is something the logs could
not answer that morning: what he sent, what a screenshot was read as, what a day counted for, whose line it is, what an owner command decided,
whether an invitation went out. No network, no live Discord."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from infrastructure import decision_log
from infrastructure.decision_log import about_wearer, decision, install_cli_files
from tests.infrastructure.test_decision_log import _read, files  # noqa: F401
from tests.system.test_tenant_gateway import NOW, OWNER_DISCORD, TestBotWiring, g, run  # noqa: F401

PICTURE = SimpleNamespace(content_type="image/png", size=10, read=AsyncMock(return_value=b"png"))


class TestWhoseLineItIs:
    def test_a_line_about_an_additional_wearer_names_them_and_the_owners_has_no_tag(self, files) -> None:  # noqa: F811
        decision("x", "owner line")
        with about_wearer("tenant_bear"):
            decision("x", "bear line")
            asyncio.run(asyncio.to_thread(decision, "x", "bear thread line"))
        decision("x", "owner again")
        lines = {line.split("] ", 1)[-1]: line for line in _read(files / "decisions.log").splitlines()}
        text = _read(files / "decisions.log")
        assert "[tenant_bear] [x] bear line" in text and "[tenant_bear] [x] bear thread line" in text
        assert text.count("[tenant_bear]") == 2 and len(lines) == 4

    def test_bot_log_has_the_tag_too(self) -> None:
        from pathlib import Path
        bot = Path("bot/discord_bot.py").read_text(encoding="utf-8")
        assert "%(wearer)s%(name)s" in bot and "handler.addFilter(WearerTag())" in bot


class TestMessagesWithMultiWearerOn:
    def test_the_owners_dm_the_reply_and_the_pictures_are_in_conversation_log(self, g, files) -> None:  # noqa: F811
        bot, message = TestBotWiring()._bot(g)
        m = message(OWNER_DISCORD, "owner text")
        m.attachments = [PICTURE, SimpleNamespace(content_type="application/pdf", size=10)]
        run(bot.on_message(m))
        text = _read(files / "conversation.log")
        assert "owner text" in text and "owner reply" in text and '"files_sent": 2, "pictures_read": 1' in text and "[tenant_" not in text

    def test_a_wearers_dm_names_them_and_a_strangers_text_is_not_kept(self, g, files) -> None:  # noqa: F811
        tenant = g.member()
        bot, message = TestBotWiring()._bot(g)
        run(bot.on_message(message("2000002", "wearer text", mid=5)))
        run(bot.on_message(message("9999999", "my secret text", mid=6)))
        text = _read(files / "conversation.log")
        assert f"[{tenant.id}] [dm] In." in text and f"[{tenant.id}] [dm] Reply." in text and "wearer text" in text
        assert "not a wearer" in text and "my secret text" not in text

    def test_the_catch_up_says_so_also_when_there_was_nothing(self, g, caplog) -> None:  # noqa: F811
        bot, _message = TestBotWiring()._bot(g)
        bot.platform = SimpleNamespace(registry=g.registry, tenant_dir=None)
        with caplog.at_level(logging.INFO, logger="ai_coach_keyholder.bot"):
            run(bot._replay_missed_dms())
        assert any("Caught up on 0 message(s)" in r.getMessage() and "gateway" in r.getMessage() for r in caplog.records)


class TestButtons:
    def test_a_press_that_did_nothing_is_logged(self, files) -> None:  # noqa: F811
        from bot.action_buttons import DmActionButton
        button = DmActionButton("exemption", "cat_health", "a" * 36, label="Health")
        interaction = Mock(user=Mock(id=42), client=SimpleNamespace(dm_actions={}))
        interaction.response.send_message = AsyncMock()
        asyncio.run(button.callback(interaction))
        text = _read(files / "conversation.log")
        assert "Button refused." in text and '"discord_user": "42"' in text and '"Health"' in text


class TestChaster:
    def test_both_sides_of_an_exchange_are_written_and_a_secret_is_not(self, files) -> None:  # noqa: F811
        from messaging.chaster_log import log_chaster_exchange
        log_chaster_exchange(Mock(), now=NOW, text="may I?", reply="You may.", conversation_id="c1", message_id="m1")
        log_chaster_exchange(Mock(), now=NOW, text="hello", reply=None, conversation_id="c1", message_id="m2")
        text = _read(files / "conversation.log")
        assert "may I?" in text and "You may." in text and "No reply (Chaster)." in text

    def test_a_message_of_theirs_that_is_not_handled_says_why_without_its_content(self, caplog) -> None:
        from messaging.chaster_poller import ChasterConversationPoller as Poller, _shape
        armed = NOW - timedelta(hours=1)
        message = {"_id": "1", "type": "message", "user": "w", "message": "", "createdAt": NOW.isoformat(), "attachments": [{"url": "https://secret", "kind": 1}]}
        assert Poller._refused(message, "w", armed, NOW) is None                                   # D168: a picture alone is handed on
        assert "no text" in Poller._refused({**message, "attachments": []}, "w", armed, NOW)
        assert Poller._refused({**message, "message": "hi"}, "w", armed, NOW) is None
        assert Poller._refused({**message, "message": "hi"}, "w", NOW + timedelta(minutes=1), NOW) == "sent before this conversation was read"
        assert "attachments(kind, url)" in _shape(message) and "secret" not in _shape(message)

    def test_an_approved_invitation_says_whether_it_went_out(self, tmp_path, files) -> None:  # noqa: F811
        from messaging.join_requests import JoinRequests
        from tests.lines.test_lines import core
        for sent, expected in ((True, "the invitation was sent over Chaster"), (False, "could not be sent over Chaster")):
            folder = tmp_path / str(sent)
            folder.mkdir()
            join = JoinRequests(core(folder), owner_user_id="o", resolve_user=lambda _d: "o", invite=lambda *a: None, send=lambda c, t, s=sent: s,
                                invitation=lambda name: "hi", now=lambda: NOW)
            ident, _buttons = join.record(account="a", username="Bear", conversation_id="c", now=NOW)
            join.press(discord_user_id="1", action="approve", ident=ident)
            assert expected in _read(files / "decisions.log")


class TestPictures:
    @pytest.mark.parametrize("raw, said", [('{"is_duolingo": false, "streak": null, "flame_lit": null}', "was not read as a Duolingo streak"),
                                           ('{"is_duolingo": true, "streak": null, "flame_lit": true}', "was read as a Duolingo streak"),
                                           ("no json", "was not read as a Duolingo streak")])
    def test_every_reading_is_logged_also_when_it_does_not_count(self, tmp_path, files, raw, said) -> None:  # noqa: F811
        from learning.duolingo import DuolingoStreak
        from tests.lines.test_lines import core
        streak = DuolingoStreak(core(tmp_path), user_id="u", read=lambda _i: raw, today=lambda n: n.date(), local=lambda n: n)
        streak.handle("u", (b"x",), NOW)
        assert said in _read(files / "decisions.log")


def test_the_daily_evaluation_says_what_the_day_counted_for_and_no_trust_or_pool(files) -> None:  # noqa: F811
    from datetime import date
    from decimal import Decimal
    from system.daily_evaluation import DailyEvaluationTask, DayFacts
    facts = DayFacts(goals_assigned=0, goals_met=0, check_ins_due=1, check_ins_ok=1, violations=0, learning=Decimal("0.05"), caged=Decimal(0))
    DailyEvaluationTask._log_facts(date(2026, 12, 9), facts, "clean")
    text = _read(files / "decisions.log")
    assert "The day was evaluated: clean." in text and '"learning": "0.05"' in text and '"caged": "0"' in text
    assert not any(word in text.lower() for word in ("trust", "pool", "token"))


class TestOwnerCommands:
    @pytest.fixture
    def cli_files(self, tmp_path):
        names = ("ai_coach_keyholder", *(logger.name for logger, _n in decision_log._FILES))
        before = {n: (list(logging.getLogger(n).handlers), logging.getLogger(n).level) for n in names}
        install_cli_files(tmp_path / "logs")
        install_cli_files(tmp_path / "logs")                                        # twice: each line once
        yield tmp_path / "logs"
        for n, (handlers, level) in before.items():
            logging.getLogger(n).handlers[:] = handlers
            logging.getLogger(n).setLevel(level)

    def test_what_a_command_decided_reaches_the_same_files_and_holds_none_open(self, cli_files) -> None:
        decision("infractions", "Claude's review: it counts.", signal_id="s1")
        logging.getLogger("ai_coach_keyholder.lines").warning("something odd")
        text = _read(cli_files / "decisions.log")
        assert text.count("Claude's review: it counts.") == 1 and "(cli)" in text
        assert "something odd" in _read(cli_files / "cli.log") and "it counts" in _read(cli_files / "cli.log")
        (cli_files / "decisions.log").rename(cli_files / "decisions.log.1")           # the bot can rotate it at any moment
        decision("x", "after the rotation")
        assert "after the rotation" in _read(cli_files / "decisions.log")

    def test_the_entry_point_logs_the_command_without_secrets(self) -> None:
        from pathlib import Path
        from audit_log.service import clean_argv
        assert clean_argv(["x", "--api-key", "abc", "--yes"]) == ["x", "--api-key", "***", "--yes"]
        entry = Path("cli/__main__.py").read_text(encoding="utf-8")
        assert "install_cli_files(" in entry and "clean_argv(argv)" in entry
