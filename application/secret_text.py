"""
application/secret_text.py

Live, 2026-12-05 10:02: while setting up the Apple Health export the owner pasted the receiver's bearer token into the DM. It was stored in
`conversation_messages` and logs/conversation.log, went to the model in the prompt, and stayed in the history the model reads later.

A DM that looks like a password, token or API key is now answered by code and never reaches the model; the stored copy and the
conversation log keep only `KEPT_INSTEAD`. The match is deliberately narrow (a bearer header, a known key prefix, a password label, or one
long mixed-case token with digits), so lock ids, UUIDs and links are not caught.
"""

from __future__ import annotations

import re

__all__ = ["looks_like_secret", "KEPT_INSTEAD", "SECRET_REPLY"]

KEPT_INSTEAD = "[a message that looked like a password or token; not kept]"
SECRET_REPLY = ("That looks like a password or a token, so I didn't keep it and it never reached the model. Paste it into the app it "
                "belongs to, not here. If it's a real one, it's safest to change it.")

_PATTERNS = (
    re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})"),
    re.compile(r"\b(?:password|passwd|heslo|api[ _-]?key|secret|token)\s*[:=]\s*\S{6,}", re.IGNORECASE),
    re.compile(r"[MN][A-Za-z0-9]{23,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}"),                 # a Discord bot token
    # One long token mixing upper case, lower case and digits (lock ids and UUIDs are lower-case hex; links have no such run).
    re.compile(r"(?<![A-Za-z0-9_/-])(?=[A-Za-z0-9_-]*[A-Z])(?=[A-Za-z0-9_-]*[a-z])(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])"),
)


def looks_like_secret(text: str | None) -> bool:
    return bool(text) and any(p.search(text) for p in _PATTERNS)
