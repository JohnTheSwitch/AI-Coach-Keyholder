"""
system/wearer_settings_text.py

D157 (live, 2026-12-10): the first invited wearer answered the welcome message in ONE message, in plain words:

    Time zone US pacific.  Public holidays Canada (Christmas, ...)       (an invented example of the same shape)
    Kinks love bondage protocol plugs ...
    Kinks limit needles cbt

Onboarding took it for the answer to its first question and everything was dropped, limits included, without a word. `split_settings` finds
the settings in a message and gives back the rest of it, which goes on to be handled as usual (it may hold a health need). Pure text, no
database, no model: what is not recognised for certain stays in the rest.

A time zone in plain words is only taken for a zone that keeps daylight saving (`America/New_York`, never an offset), and the reply names the
zone, so a wrong guess is visible.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from system.wearer_locale import normalize_country, valid_timezone

__all__ = ["Setting", "split_settings", "timezone_from_words", "country_from_words", "asks_what_next", "asks_how_to_lock", "bare_timezone"]

# A country's zone, for "europe" with the holiday country known (live, 2026-12-20). Only countries with one zone.
_COUNTRY_ZONE = {"DE": "Europe/Berlin", "AT": "Europe/Vienna", "CH": "Europe/Zurich", "CZ": "Europe/Prague", "SK": "Europe/Bratislava",
                 "PL": "Europe/Warsaw", "NL": "Europe/Amsterdam", "BE": "Europe/Brussels", "LU": "Europe/Luxembourg", "FR": "Europe/Paris",
                 "IT": "Europe/Rome", "GB": "Europe/London", "IE": "Europe/Dublin", "DK": "Europe/Copenhagen", "SE": "Europe/Stockholm",
                 "NO": "Europe/Oslo", "FI": "Europe/Helsinki", "HU": "Europe/Budapest", "GR": "Europe/Athens", "RO": "Europe/Bucharest"}
_NOT_PLACES = frozenset({"victoria", "sophia", "luna", "iris", "scarlett"})
_CONTINENT = re.compile(r"^(?:in\s+)?(?:europe|eu|central\s+europe|european\s+time)$", re.IGNORECASE)

_KIND = r"(?:my\s+)?time\s*zone|(?:my\s+)?(?:public\s+|bank\s+)?holidays?|kinks?\s+(?:loves?|likes?|maybe|limits?|no)\b|limit(?:s|is|z|ts)?\s+(?:hard|soft|likes?)\b"
_START = re.compile(rf"(?im)(?:^|(?<=[.!?])[ \t]+)[ \t`'\"*-]*(?:\d{{1,2}}[.)][ \t]*)?(?P<kind>{_KIND})[ \t]*(?:is\b|are\b|:|=)?[ \t]*")
# Live, 2026-12-20: a wearer answered the numbered next steps as "1. Limits hard <a place>\n2. <their gear>". A new numbered line ends a limit.
_NUMBERED_LINE = re.compile(r"\n[ \t]*\d{1,2}[.)][ \t]")
_VALUE_END = re.compile(r"[.!?]*(?:\n|$)|[.!?]+(?=[ \t])")

# Plain words for a zone, checked in this order; only names that keep daylight saving (or places that have none).
_ZONE_WORDS = (
    (r"\beastern\s+(?:usa?|us|united states|america|time|standard|daylight)\b|\b(?:us|usa|america)\s+eastern\b|^eastern$|^e[sd]?t$", "America/New_York"),
    (r"\bcentral\s+europe(?:an)?\b", "Europe/Berlin"),
    (r"\bcentral\s+(?:usa?|us|united states|america|time|standard|daylight)\b|\b(?:us|usa|america)\s+central\b", "America/Chicago"),
    (r"\barizona\b", "America/Phoenix"),
    (r"\bmountain\s+(?:usa?|us|united states|america|time|standard|daylight)\b|\b(?:us|usa|america)\s+mountain\b", "America/Denver"),
    (r"\bpacific\s+(?:usa?|us|united states|america|time|standard|daylight)\b|\b(?:us|usa|america)\s+pacific\b", "America/Los_Angeles"),
    (r"\balaska\b", "America/Anchorage"),
    (r"\bhawaii\b", "Pacific/Honolulu"),
    (r"^(?:the\s+)?(?:uk|united kingdom|england|great britain|british time)$", "Europe/London"),
    (r"^germany$|^german time$", "Europe/Berlin"),
    (r"^czech(?:ia| republic)?$", "Europe/Prague"),
)
_COUNTRY_WORDS = (
    (r"\b(?:us|usa|u\.s\.|united states|american?)\b", "US"), (r"\b(?:uk|united kingdom|british|england)\b", "GB"), (r"\bcanad(?:a|ian)\b", "CA"),
    (r"\bgerman(?:y)?\b", "DE"), (r"\bczech(?:ia)?\b", "CZ"), (r"\baustralian?\b", "AU"), (r"\bfrench|france\b", "FR"),
)
_NEXT = re.compile(r"\bwhat(?:'s|’s)?\b[^?.!\n]{0,40}\bnext\b(?!\s+(?:door|week|month|year|time|day|to)\b)|\bwhat now\b|\bwhere do (?:i|we) start\b|\bhow (?:does|do) (?:this|it|i) (?:work|start)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Setting:
    kind: str            # timezone | holidays | kinks | limits
    value: str           # the IANA name, the country code ('' = none), or the command line for kinks / limits


def timezone_from_words(text: str) -> str | None:
    """The zone for an IANA name, plain words ("eastern USA") or a city that names exactly one zone ("New York"); None when unsure."""
    said = " ".join((text or "").strip(" \t`'\".,;!()").split())
    if not said or len(said) > 80:
        return None
    exact = valid_timezone(said)
    if exact is not None:
        return exact
    low = said.lower()
    if "austral" not in low:
        for pattern, zone in _ZONE_WORDS:
            if re.search(pattern, low):
                return zone
    from zoneinfo import available_timezones
    city = low.replace(" ", "_")
    found = {z for z in available_timezones() if z.count("/") >= 1 and z.rsplit("/", 1)[1].lower() == city}
    return valid_timezone(next(iter(found))) if len(found) == 1 else None


def country_from_words(text: str) -> str | None:
    """'' for none, a supported country code, or None when unsure. In a longer phrase only a country's name counts: "in" and "is" are codes too."""
    said = " ".join((text or "").strip(" \t`'\".,;!()").split())
    if not said:
        return None
    if " " not in said:
        code = normalize_country(said)
        if code is not None:
            return code
    for pattern, code in _COUNTRY_WORDS:
        if re.search(pattern, said.lower()):
            return code
    return None


def split_settings(text: str) -> tuple[list[Setting], str]:
    """(the settings in the message, the rest of it). Kinks and limits count only at the start of a line; a time zone or holidays only when the
    value is understood, so "my holidays were great" stays a message."""
    text = (text or "").replace("\r\n", "\n")
    found: list[Setting] = []
    cut: list[tuple[int, int]] = []
    starts = list(_START.finditer(text))
    for i, m in enumerate(starts):
        if cut and m.start() < cut[-1][1]:
            continue
        word = " ".join(m.group("kind").lower().split())
        limit = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        stop = _VALUE_END.search(text, m.end())
        end = min(stop.end() if stop else len(text), limit)
        value = text[m.end():end].strip()
        at_line_start = not text[:m.start()].split("\n")[-1].strip()
        if word.startswith(("kink", "limit")):
            if not at_line_start or not value:
                continue
            if word.startswith("limit"):                          # free text: everything up to the next setting, as `limits hard` always did
                item = _NUMBERED_LINE.search(text, m.end(), limit)
                end = item.start() if item is not None else limit
                value = text[m.end():end].strip()
            if word.startswith("limit"):                          # live, 2026-12-20: "Limitis hard are Public"
                word = "limits " + word.split(" ", 1)[1]
            found.append(Setting("kinks" if word.startswith("kink") else "limits", f"{word} {value}".strip("`")))
        elif word.replace(" ", "").endswith("timezone"):
            zone = timezone_from_words(value)
            if zone is None:
                continue
            found.append(Setting("timezone", zone))
        else:
            country = country_from_words(value)
            if country is None:
                continue
            found.append(Setting("holidays", country))
        cut.append((m.start(), end))
    rest, at = [], 0
    for a, b in cut:
        rest.append(text[at:a])
        at = b
    rest.append(text[at:])
    left = "\n".join(re.sub(r"^\d{1,2}[.)][ \t]+", "", line) for line in (p.strip(" \t`\n") for p in rest) if re.search(r"\w", line))
    return found, left


def asks_what_next(text: str) -> bool:
    """ "What can or should we do next?", "what now", "how does this work": a new wearer asking for the next step."""
    return isinstance(text, str) and len(text) <= 300 and _NEXT.search(text) is not None


_LOCK_PASSWORD = re.compile(r"\bpassword\b[^?.!\n]{0,60}\block(?!\s*(?:box|screen))\w*|\block(?!\s*(?:box|screen))\w*[^?.!\n]{0,60}\bpassword\b"
                            r"|\bhow (?:do|can|should) i (?:lock (?:up|myself|in)\b|join (?:the|your|this) lock\b)", re.IGNORECASE)


def asks_how_to_lock(text: str) -> bool:
    """D305: "I need the password to be able to lock myself", "how do I join your lock?": a new wearer who can't get into the lock."""
    return isinstance(text, str) and len(text) <= 300 and _LOCK_PASSWORD.search(text) is not None


def bare_timezone(text: str, holiday_country: str | None) -> str | None:
    """Live, 2026-12-20: asked for their time zone, a new wearer answered only "europe". A short message that is nothing but a place, while
    their time zone is unset: the zone it names, or for "europe" the zone of their holiday country. None when unsure."""
    said = " ".join((text or "").strip(" \t`'\".,;!()").split())
    if not said or len(said.split()) > 3:
        return None
    if _CONTINENT.match(said):
        return _COUNTRY_ZONE.get((holiday_country or "").upper())
    if "/" not in said and said.lower() in _NOT_PLACES:
        return None                                   # "Victoria" picks a personality at onboarding, not Australia/Victoria
    return timezone_from_words(said)
