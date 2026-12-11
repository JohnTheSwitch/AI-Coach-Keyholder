"""
messaging/no_faults.py

D177 (owner, 2026-12-11: "don't order the bot to tell him something doesn't work and just fix it yourself"): another wearer never reads that something broke. The fault is in
the log for whoever repairs it; they get an ordinary sentence that says what to do now. The owner's own replies are unchanged. What a wearer has to know about their lock,
health or consent (a lock that did not open) is said where it happens and never passes through here.
"""

from __future__ import annotations

__all__ = ["ONCE_MORE", "without_fault"]

ONCE_MORE = "Give me a moment, then tell me that once more."
_FAULT = "Something went wrong"


def without_fault(text: str) -> str:
    return ONCE_MORE if isinstance(text, str) and text.startswith(_FAULT) else text
