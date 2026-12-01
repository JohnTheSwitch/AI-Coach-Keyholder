"""
notifications/combine.py

Owner, 2026-12-01 ("so many notifications from discord at the same time. Can the bot make the messages more intertwined?"): notices due for one
user in the same pass go out as one message. Each part keeps its own text under its own heading, the buttons of all parts are kept, and a text
that repeats word for word is said once. A notice with its own embed (a drawn card the queue stored) is never merged: it goes alone.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Callable

from notifications.queue import MAX_TEXT, Notification

__all__ = ["combine", "MAX_ACTIONS", "DIGEST"]

DIGEST = "digest"          # visuals/style.py gives it its own heading
MAX_ACTIONS = 10            # Discord takes 25 buttons; ten keeps a merged card readable


# Live, 2026-12-01: a finding's card is headed "What happened?", which reads wrong over a verdict ("It now counts as an incident.") in a
# merged message. A part that asks nothing gets a neutral heading.
STATEMENT_LABELS = {"infraction_wearer": "⚖️ Your finding"}


def _part(n: Notification, label_for: Callable[[str], str | None] | None, labelled: bool) -> str:
    label = label_for(n.kind) if (labelled and label_for is not None) else None
    if label and label.rstrip().endswith("?") and "?" not in n.text:
        label = STATEMENT_LABELS.get(n.kind, label.rstrip(" ?"))
    return f"**{label}**\n{n.text}" if label else n.text


def combine(notifications: list[Notification], *, label_for: Callable[[str], str | None] | None = None) -> list[tuple[Notification, list[Notification]]]:
    """Groups in order: (what is sent, the queued rows it stands for). One user's plain notices share a group while it stays under the text and
    button limits; a single notice keeps its own text exactly."""
    groups: list[list[Notification]] = []
    open_for: dict[str, list[Notification]] = {}
    for n in notifications:
        if n.embed is not None:
            groups.append([n])
            continue
        group = open_for.get(n.user_id)
        if group is not None:
            texts = {g.text for g in group}
            size = sum(len(g.text) + 40 for g in group) + len(n.text) + 40
            buttons = sum(len(g.actions) for g in group) + len(n.actions)
            if n.text in texts and not n.actions:
                group.append(n)                  # said once (e.g. two sheets verified in the same pass)
                continue
            if size <= MAX_TEXT and buttons <= MAX_ACTIONS:
                group.append(n)
                continue
        group = [n]
        groups.append(group)
        open_for[n.user_id] = group
    out = []
    for group in groups:
        if len(group) == 1:
            out.append((group[0], group))
            continue
        seen, parts, actions = set(), [], []
        kinds = {g.kind for g in group}
        for g in group:
            if g.text in seen:
                continue
            seen.add(g.text)
            parts.append(g)
            actions.extend(g.actions)
        if len(parts) == 1:
            sent = replace(parts[0], actions=tuple(actions))
        else:
            text = "\n\n".join(_part(p, label_for, len(kinds) > 1) for p in parts)
            lead = next((p for p in parts if p.actions), parts[0])
            sent = replace(lead, kind=DIGEST if len(kinds) > 1 else lead.kind, text=text[:MAX_TEXT], actions=tuple(actions),
                           immediate=any(p.immediate for p in parts))
        out.append((sent, group))
    return out
