"""
obedience/naming.py

D191 (live, 2026-12-11: a wearer asked for a task and was told "Today's task is already out", and did not know that the workout was it). A
task in a few plain words, for the replies that mention it: "your Lower body A workout", or the first sentence of the task itself. Pure.
"""

from __future__ import annotations

import re

__all__ = ["task_name"]

_WORKOUT = re.compile(r"^Workout done:\s*(?P<name>[^.\n]+)", re.IGNORECASE)


def task_name(row: dict | None, limit: int = 90) -> str | None:
    """None when there is nothing to name."""
    if not row:
        return None
    text = str(row.get("text") or "").strip()
    found = _WORKOUT.match(text)
    if found is not None or str(row.get("catalog_key") or "").startswith("training:"):
        name = found.group("name").strip() if found is not None else "today's"
        return f"your {name} workout"
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].strip()
    if not first:
        return None
    if len(first) > limit:
        first = first[:limit].rsplit(" ", 1)[0] + "…"
    return f"your task ({first[0].lower()}{first[1:]})"
