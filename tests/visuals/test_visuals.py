"""Owner, 2026-11-17 ("I want all of these"): coloured cards, task cards, the weekly card, progress bars, the bot's avatar and banner."""

from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

from application.models import ActionSpec, EmbedSpec
from messaging.discord_adapter import RichCard, send_dm
from messaging.models import ChannelType
from notifications.delivery import NotificationDelivery
from notifications.queue import DeliveryResult, Notification
from visuals.cards import render
from visuals.style import KIND_STYLE, TASK_KINDS, bar, heading_for, style_for
from weekly_review.service import WeekFacts, week_card

PNG = b"\x89PNG"


class TestStyle:
    def test_a_known_kind_gets_its_colour_and_heading(self) -> None:
        spec = style_for("check_in_warning", "Warning: three check-ins were missed.")
        assert spec.color == "red" and spec.title == heading_for("check_in_warning") and spec.description.startswith("Warning")

    def test_an_unknown_kind_or_a_too_long_text_stays_plain(self) -> None:
        assert style_for("something_new", "hi") is None and style_for("check_in", "x" * 5000) is None and style_for("check_in", " ") is None

    def test_a_decided_outcome_shows_as_what_it_is(self) -> None:
        assert style_for("exemption_decision", "Declined. That isn't a reason.").color == "red"
        assert style_for("obedience_task", "Your task was verified. Good.").color == "green"

    def test_only_an_offer_of_a_task_gets_a_picture(self) -> None:
        assert style_for("obedience_task", "Your task was verified. Good.").card is None
        assert style_for("check_in", "Answer now.", offer=True).card is None
        card = style_for("obedience_task", "Your task for today is in Chaster now:\nKneel 20 minutes. Photo.\nBy 23:00.", offer=True).card
        assert card["headline"] == "Kneel 20 minutes." and card["type"] == "task"

    def test_a_task_card_shows_its_single_reward_and_the_board_its_count(self) -> None:
        one = style_for("obedience_task", "**Kneel for 20 minutes** Reward: +0.03 toward your next token.", offer=True).card
        assert one["headline"] == "Kneel for 20 minutes" and one["note"] == "+0.03 toward your next token"
        board = style_for("task_board", "This week's task board.\n**1.** Sink. Reward: +0.02 toward your next token.\n"
                                        "**2.** Desk. Reward: +0.03 toward your next token.", offer=True).card
        assert board["headline"] == "This week's task board" and board["note"] == "2 tasks, each with a reward"

    def test_every_task_kind_has_a_style(self) -> None:
        assert TASK_KINDS <= set(KIND_STYLE)

    def test_bar(self) -> None:
        assert bar(3, 10) == "▰" * 3 + "▱" * 7 and bar(20, 10) == "▰" * 10 and bar(1, 0) == "▱" * 10


class TestPictures:
    def test_cards_are_drawn(self) -> None:
        task = style_for("temptation", "Temptation: 20 minutes edging.", offer=True).card
        week = week_card(WeekFacts(start=date(2026, 11, 9), end=date(2026, 11, 15), check_ins_ok=5, check_ins_due=6,
                                   days=((date(2026, 11, 9), "clean"), (date(2026, 11, 10), "missed"))))
        assert render(task).startswith(PNG) and render(week).startswith(PNG)

    def test_a_bad_spec_costs_the_picture_never_the_message(self) -> None:
        assert render(None) is None and render({"type": "nope"}) is None and render({"type": "week", "days": "bad"}) is None

    def test_the_bot_never_sets_its_own_profile(self) -> None:
        import pathlib
        source = pathlib.Path("bot/discord_bot.py").read_text(encoding="utf-8")
        assert "avatar=" not in source and "banner=" not in source   # owner, 2026-11-18: the profile is his own design


class TestTheWeekCard:
    def test_it_shows_only_what_the_text_says(self) -> None:
        f = WeekFacts(start=date(2026, 11, 9), end=date(2026, 11, 15), kept=2, not_kept=1, check_ins_ok=5, check_ins_due=6, tokens=1,
                      days=((date(2026, 11, 9), "clean"),))
        card = week_card(f)
        labels = [t["label"] for t in card["tiles"]]
        assert labels == ["Check-ins", "Commitments", "Tokens"] and card["days"] == [{"label": "Mon", "state": "clean"}]
        assert "trust" not in repr(card).lower() and "pool" not in repr(card).lower()


class Discord:
    def __init__(self) -> None:
        self.calls = []

    async def send_outcome(self, target, text, *, view=None, embed=None):
        self.calls.append((target, text, view, embed))
        from messaging.discord_adapter import DmOutcome
        return DmOutcome.DELIVERED


class Router:
    def __init__(self, channel) -> None:
        self.channel, self.calls = channel, []

    def channel_for(self, _user_id):
        return self.channel

    async def send_to_user(self, user_id, text):
        self.calls.append((user_id, text))
        return True


def _note(kind="check_in_warning", text="Warning: three check-ins were missed.", actions=(), embed=None):
    return Notification(id="1", user_id="u", kind=kind, text=text, embed=embed, actions=actions, immediate=False, attempts=0)


def _delivery(discord, router):
    return NotificationDelivery(discord=discord, discord_id_for=lambda _u: "42", router=router, style_for=style_for, heading_for=heading_for,
                                rich_for=lambda spec, heading: (spec, heading), view_for=lambda a: ("view", len(a)))


class TestDelivery:
    def test_a_plain_notice_read_on_discord_becomes_a_card_with_its_heading(self) -> None:
        discord, router = Discord(), Router(ChannelType.DISCORD)
        assert asyncio.run(_delivery(discord, router)(_note())) is DeliveryResult.DELIVERED
        (_, text, _, (spec, heading)), = discord.calls
        assert router.calls == [] and spec.color == "red" and heading == heading_for("check_in_warning") and text.startswith("Warning")

    def test_a_card_never_moves_a_notice_off_chaster_chat(self) -> None:
        discord, router = Discord(), Router(ChannelType.CHASTER)
        asyncio.run(_delivery(discord, router)(_note()))
        assert discord.calls == [] and router.calls == [("u", "Warning: three check-ins were missed.")]

    def test_an_unknown_kind_keeps_its_usual_path(self) -> None:
        discord, router = Discord(), Router(ChannelType.DISCORD)
        asyncio.run(_delivery(discord, router)(_note(kind="t", text="hi")))
        assert discord.calls == [] and router.calls == [("u", "hi")]

    def test_an_offer_gets_a_task_card_and_keeps_its_buttons(self) -> None:
        discord = Discord()
        asyncio.run(_delivery(discord, Router(ChannelType.CHASTER))(_note(kind="obedience_task", text="**Kneel 20 minutes** now.",
                                                                          actions=(ActionSpec(action_id="a", label="b"),))))
        (_, _, view, (spec, _)), = discord.calls
        assert view == ("view", 1) and spec.card["headline"] == "Kneel 20 minutes"

    def test_an_embed_of_its_own_is_kept(self) -> None:
        discord = Discord()
        own = EmbedSpec(title="Mine", color="green")
        asyncio.run(_delivery(discord, Router(ChannelType.DISCORD))(_note(kind="weekly_review", text="Your week.", embed=own)))
        assert discord.calls[0][3][0] is own


class TestTheDm:
    def test_a_rich_card_sends_its_heading_and_picture(self) -> None:
        sent = {}

        async def send(**kwargs):
            sent.update(kwargs)

        async def fetch_user(_id):
            return SimpleNamespace(send=send)

        client = SimpleNamespace(fetch_user=fetch_user, get_user=lambda _id: None, is_ready=lambda: True)
        asyncio.run(send_dm(client, 1, "text", embed=RichCard(embed="E", files=("F",), content="\U0001F514 Check-in")))
        assert sent == {"embed": "E", "files": ["F"], "content": "\U0001F514 Check-in"}


class TestTheLook:
    """D121 (owner, 2026-12-05, "Improve the graphics")."""

    def test_every_task_kind_has_its_own_icon_and_cards_are_drawn_at_one_and_a_half_times(self) -> None:
        import io
        from PIL import Image
        from visuals.cards import ICONS, OUT
        assert TASK_KINDS <= set(ICONS)
        for kind in TASK_KINDS:
            png = render(style_for(kind, f"**Do the {kind} thing now** Reward: +0.02 toward your next token.", offer=True).card)
            assert Image.open(io.BytesIO(png)).size == (round(900 * OUT), round(300 * OUT))

    def test_a_long_milestone_line_and_a_long_headline_stay_clear_of_the_badge(self) -> None:
        from visuals.cards import _Pen, _fit, _wrap
        pen = _Pen(900, 300)
        size, lines = _fit(pen, "Kneel " * 40, 590)
        assert len(lines) <= 3 and all(pen.length(line, size) <= 590 for line in lines) and lines[-1].endswith("...")
        assert all(pen.length(line, 22, "regular") <= 300 for line in _wrap(pen, "word " * 60, 22, 300, 3, "regular"))
        assert render({"type": "milestone", "number": "1000", "unit": "check-ins", "line": "x " * 200}).startswith(PNG)

    def test_odd_values_cost_nothing(self) -> None:
        week = {"type": "week", "days": [{"label": "Mon", "state": "weird"}], "tiles": [{"label": "X", "done": 3, "total": 0}],
                "training": [{"label": "1 Dec"}], "sleep": [{"label": "Mon", "score": None, "hours": None}],
                "lifts": [{"name": "bench", "points": [["1 Dec", 60], ["2 Dec", 60]]}]}
        assert render(week).startswith(PNG)


class TestTheChainAndTheKey:
    """D276 (owner, 2026-12-23, "Update the graphics"): his avatar's gold key and chain, and a card for lines."""

    LINES = 'Lines: write this 40 times, by hand on paper. A Chaster task will ask for a photo:\n"I keep my word."\nUntil tomorrow.'

    def test_a_lines_offer_gets_the_sheet_of_paper_and_a_reminder_does_not(self) -> None:
        card = style_for("lines", self.LINES, offer=True).card
        assert card == {"type": "lines", "times": 40, "sentence": "I keep my word."} and render(card).startswith(PNG)
        assert style_for("lines", self.LINES).card is None
        assert style_for("lines", 'No lines written on Monday, so "I keep my word." grew by 10.', offer=True).card is None

    def test_odd_lines_cards_are_still_drawn(self) -> None:
        for card in ({"type": "lines"}, {"type": "lines", "times": 1, "sentence": "word " * 200}, {"type": "lines", "times": 9999, "sentence": "Yes."}):
            assert render(card).startswith(PNG)

    def test_the_headline_does_not_repeat_the_label_and_the_time_is_shown_once(self) -> None:
        card = style_for("temptation", "Temptation: 20 minutes of edging. Reward: +0.05 toward your next token.", offer=True).card
        assert card["headline"] == "20 minutes of edging." and card["time"] == "" and card["note"] == "+0.05 toward your next token"
        assert style_for("obedience_task", "Today's task: kneel by the bed. Stay for 10 minutes.", offer=True).card["time"] == "10 minutes"
        assert style_for("obedience_task", "Kneel by the bed. 10 minutes, or 5 minutes with weights.", offer=True).card["time"] == ""
