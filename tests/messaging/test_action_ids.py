"""D173 (live, 2026-12-11): every option the bot offers can be chosen, typed over Chaster and as a Discord button. A yes to a training plan was refused because its id ended in a number."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from application.models import ActionSpec, OutgoingMessage
from bot.action_buttons import REGISTERED_TEMPLATES, remaining_actions
from messaging.typed_actions import _ACTION, ActionDispatcher

ROOT = Path(__file__).resolve().parents[2]
UUID = "1b2c3d4e-0000-4000-8000-123456789abc"
FOUND = re.compile(r'action_id=f?"([^"]+)"')


def ids() -> set[str]:
    out = set()
    for path in ROOT.rglob("*.py"):
        if {"tests", "hive_mind_receiver"} & set(path.relative_to(ROOT).parts):
            continue
        for raw in FOUND.findall(path.read_text(encoding="utf-8")):
            scope, _, rest = raw.partition(":")
            action, _, ident = rest.rpartition(":")
            action = re.sub(r"\{[^}]*\}", "3", action)                     # "p{h}" -> "p3"
            out.add(f"{scope}:{action}:{re.sub(r'{[^}]*}', UUID, ident)}")
    return out


def test_the_source_is_really_scanned() -> None:
    assert {"exemption:p3:new", f"wearer:plan_yes:{UUID}", "wearer:training_no:interview"} <= ids() and len(ids()) > 60


@pytest.mark.parametrize("action_id", sorted(ids()) + ["wearer:plan_yes:1", "wearer:plan_change:12"])
def test_both_doors_know_it(action_id) -> None:
    if action_id.startswith("coach:3:"):                                   # "coach:{key}:...": its actions are a closed list, tested in the coach
        return
    assert _ACTION.match(action_id) is not None, "typed over Chaster it would be refused"
    assert any(pattern.fullmatch(action_id) for pattern, _ in REGISTERED_TEMPLATES), "as a Discord button it would be dropped"


@pytest.mark.parametrize("action_id, want", [("exemption:p3:new", ("p3", "new")), ("wearer:plan_yes:1", ("plan_yes", "1")), ("wearer:training_no:interview", ("training_no", "interview"))])
def test_a_typed_choice_reaches_its_flow(action_id, want) -> None:
    pressed = []
    facade = SimpleNamespace(press=lambda *, discord_user_id, action, ident: pressed.append((action, ident)) or OutgoingMessage(text="ok"))
    assert ActionDispatcher(lambda: {"exemption": facade, "wearer": facade}).press("u", action_id).text == "ok" and pressed == [want]


def test_a_short_id_takes_only_its_own_buttons_away() -> None:
    style = SimpleNamespace(name="primary")
    buttons = [SimpleNamespace(custom_id=i, label=i, style=style) for i in ("wearer:plan_yes:1", "wearer:plan_no:1", f"obedience:done:{UUID[:-1]}1")]
    left = remaining_actions(SimpleNamespace(components=[SimpleNamespace(children=buttons)]), "1")
    assert left == (ActionSpec(action_id=f"obedience:done:{UUID[:-1]}1", label=f"obedience:done:{UUID[:-1]}1", style="primary"),)
