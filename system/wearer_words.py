"""
system/wearer_words.py

D160 (live, 2026-12-10): in their first hour another wearer listed their gear ("Gear: ...") and described their kinks in full sentences. Neither
was a command, so the model answered, said "Got it", and nothing was kept. These are the readers: pure text, no database, no model.

- `gear_from_words`: the pieces in a gear list, in the wearer's own words, and what was not recognised;
- `kinks_from_prose`: what they love, like, only sometimes like and never want, sentence by sentence; a limit that is no kink area and a
  preference that fits no area are kept in their own words;
- `asks_who_sets_tasks`: whether they or the system set the tasks.

Careful by design: a preference is only read from a sentence that says one, gear words never rate a kink, and the caller shows what was saved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from infrastructure.text import plain_text
from kinks.catalogue import AREAS
from obedience.service import GEAR, GEAR_ALIASES, ROLE

__all__ = ["gear_from_words", "kinks_from_prose", "asks_who_sets_tasks", "gym_from_words", "new_gear_from_words", "KinkWords"]

# ---------------------------------------------------------------- gear

_GEAR_LIST = re.compile(r"^\W*(?:my\s+|the\s+)?(?:gear|toys|equipment)\s*(?:list\b|add\b|is\b|are\b|i (?:have|own)\b)?\s*[:=–-]?\s*(?P<list>.+)$", re.IGNORECASE | re.DOTALL)
_GEAR_OWN = re.compile(r"\b(?:gear|toys|equipment)\b[^.:\n]{0,40}:\s*(?P<list>.+)$", re.IGNORECASE | re.DOTALL)
_ITEMS = re.compile(r"[,;\n/+&]|\band\b", re.IGNORECASE)
_FILLER = re.compile(r"^(?:(?:i (?:also )?(?:have|own)|also|a|an|the|my|some|one|two|three|four|few|pair of|set of|pairs of|\d+)\s+)+", re.IGNORECASE)
_THE_DEVICE = re.compile(r"\b(chastity|cage|belt|lock ?box)\b")
_TOYS = frozenset({"wand", "butt_plug", "dildo", "sleeve", "deep_diver", "bijou_small", "bijou_large", "gildo_27", "plug_joy_medium", "rimfire_s",
                   "dildo_purple", "dildo_big"})                # only toys carry the wearer's own name; restraints keep theirs (safety notes)


def _piece(words: list[str]) -> str | None:
    """The gear key for a phrase: the longest run of its words that names a piece ("dog collar" -> collar), later words first."""
    for length in range(len(words), 0, -1):
        for start in range(len(words) - length, -1, -1):
            run = words[start:start + length]
            for name in {"_".join(run), "_".join([*run[:-1], run[-1].removesuffix("s")])}:
                key = name if name in GEAR else GEAR_ALIASES.get(name)
                if key is not None:
                    return key
    return None


def gear_from_words(text: str) -> tuple[list[tuple[str, str | None]], list[str]] | None:
    """([(piece, their own name for it or None)], [what is no known piece]); None when the message is no gear list."""
    if not isinstance(text, str) or len(text) > 1000:
        return None
    m = _GEAR_LIST.match(text) or _GEAR_OWN.search(text)
    if m is None:
        return None
    low = " ".join(text.lower().split())
    if low.startswith(("gear add ", "gear remove ")) and _ITEMS.search(low) is None:
        return None                                              # one piece: the gear command itself
    if low.startswith("gear remove"):
        return None
    found: list[tuple[str, str | None]] = []
    unknown: list[str] = []
    for item in _ITEMS.split(m.group("list")):
        said = _FILLER.sub("", " ".join(item.split()).strip(" .!?:`'\"()*-"))
        words = re.sub(r"[^a-z0-9' ]+", " ", plain_text(said)).split()
        if not words or _THE_DEVICE.search(" ".join(words)) is not None:
            continue
        piece = _piece(words) if len(words) <= 8 else None
        if piece is None:
            unknown.append(said)
        elif piece not in {g for g, _label in found}:
            same = "".join(words).removesuffix("s") == ROLE[piece].replace(" ", "").removesuffix("s")
            found.append((piece, said[:60] if piece in _TOYS and not same else None))
    if not found or (":" not in text and len(found) < 2):
        return None                                              # "gear is great" is talk
    return found, unknown


# D164: "I bought clothespins today". Only these pieces: their names mean nothing else in a conversation ("I have a band" is music).
_PIECES = {"clothespins": "clothespins", "clothes pins": "clothespins", "nipple clamps": "clamps", "blindfold": "blindfold", "butt plug": "butt_plug", "buttplug": "butt_plug",
           "vibrating plug": "deep_diver", "vibrating butt plug": "deep_diver", "dildo": "dildo", "wand vibrator": "wand", "magic wand": "wand", "handcuffs": "handcuffs",
           "leather cuffs": "leather_cuffs", "ball gag": "gag", "pup hood": "pup_hood", "puppy hood": "pup_hood", "bondage straps": "straps", "leash": "leash", "treadmill": "treadmill",
           "rowing machine": "rower", "dumbbells": "weights", "resistance bands": "bands", "exercise bike": "exercise_bike", "collar": "collar"}
_GOT = re.compile(r"\bi(?:'ve| have)?(?: just| now| also| recently| finally)* (?:bought|got|own|received|picked up|have)(?: (?:myself|me|some|a|an|one|two|few|new|my|own|pair of|set of|couple of|"
                  r"first|pretty|cheap|nice))* (?P<piece>" + "|".join(sorted((re.escape(w) for w in _PIECES), key=len, reverse=True)) + r")\b")


def new_gear_from_words(text: str) -> list[str]:
    """The pieces they say they own or have just got; [] for anything else ("the dog has a collar", "I want a blindfold")."""
    if not isinstance(text, str) or len(text) > 600 or gear_from_words(text) is not None:
        return []
    return list(dict.fromkeys(_PIECES[m.group("piece")] for m in _GOT.finditer(plain_text(text))))


# ---------------------------------------------------------------- kinks in sentences

# Only words that mean the area itself. Gear words ("a dildo") never rate a kink, and an everyday word does not either.
_AREA_WORDS = {**{words: area for area, (words, _about) in AREAS.items()}, "collars": "collar", "petplay": "pet_play", "pup play": "pet_play", "puppy play": "pet_play",
               "spanking": "impact", "denial": "edging", "role play": "roleplay", "degradation": "humiliation", "teasing": "humiliation",
               "bullying": "humiliation", "chores": "service", "writing lines": "writing", "ballbusting": "cbt", "cock and ball torture": "cbt",
               "naked": "nudity", "nude": "nudity", "exhibitionism": "nudity", "deep throat": "oral", "deepthroat": "oral", "deepthroating": "oral",   # D163
               "deep throating": "oral", "blowjobs": "oral"}
_AREA = re.compile(r"\b(" + "|".join(sorted((re.escape(w) for w in _AREA_WORDS), key=len, reverse=True)) + r")\b")
_NEVER = re.compile(r"\b(off[- ]limits?|hard limits?|absolutely not|hard no|is a no|are a no|never (want|do|touch|ask)|don't (ever )?want|do not want|hate)\b")
_NO_OPINION = re.compile(r"\bno (real |strong |particular )?(thoughts?|opinions?|preferences?|feelings?|idea|experience)\b|\b(neutral|indifferent|not sure|don't know|haven't tried|never tried)\b")
_NOT_MUCH = re.compile(r"\b(don't|do not|doesn't|not) (really |particularly |especially |much |that |so )*(enjoy|like|love|into|care|a fan)\b|\bdislike\b|\bnot (my|a) thing\b")
_TOO_MUCH = re.compile(r"\btoo much\b|\bturn[- ]?off\b|\bin moderation\b|\bnot too (much|often|hard)\b")
_POSITIVE = re.compile(r"\b(enjoy\w*|love\w*|like|likes|into|favou?rites?|fan of|turns? me on|crave|adore)\b")
_STRONG = re.compile(r"\b(really|love\w*|very|a lot|especially|favou?rites?|big fan|crave|adore|most)\b")
_SOMEWHAT = re.compile(r"\b(somewhat|sometimes|a little|a bit|kind of|kinda|sort of|mildly|occasionally)\b")
_CAN = re.compile(r"\bcan (also )?(enjoy|like)\b")
_LEAD = re.compile(r"^(?:(?:however|but|also|and|though|although|for kinks|kinks|as for kinks|well|so)\b[\s,:]*)+", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+|\n+")
_BUT = re.compile(r",?\s+\b(?:but|however|although|though)\b\s+", re.IGNORECASE)
_ORDER = {"limit": 0, "maybe": 1, "like": 2, "love": 3}


@dataclass
class KinkWords:
    levels: dict[str, str] = field(default_factory=dict)          # area -> love | like | maybe | limit
    hard: list[str] = field(default_factory=list)                 # limits that are no area, in their own words
    notes: list[str] = field(default_factory=list)                # preferences in their own words, for who writes their tasks


def kinks_from_prose(text: str) -> KinkWords | None:
    """What a message in full sentences says about their kinks; None when it says nothing certain."""
    if not isinstance(text, str) or not 20 <= len(text) <= 2500:
        return None
    found, rated = KinkWords(), 0
    for sentence in _SENTENCE.split(text.replace("’", "'").replace("‘", "'")):
        sentence = sentence.strip()
        if not sentence or sentence.endswith("?"):
            continue
        previous: list[str] = []
        for clause in _BUT.split(sentence):
            low = plain_text(clause)
            areas = list(dict.fromkeys(_AREA_WORDS[m.group(1)] for m in _AREA.finditer(low)))
            own = _LEAD.sub("", clause).strip(" .!,;")
            if _NEVER.search(low) is not None:
                for area in areas:
                    found.levels[area] = "limit"
                if not areas and own:
                    found.hard.append(own)
                rated += len(areas)
            elif _NO_OPINION.search(low) is not None:
                continue
            elif _TOO_MUCH.search(low) is not None and _POSITIVE.search(low) is None:
                for area in (areas or previous):                  # "..., but not too often": only with care
                    if found.levels.get(area) in ("like", "love"):
                        found.levels[area] = "maybe"
                if found.notes and previous:
                    found.notes[-1] = f"{found.notes[-1]}, but {own}"
            elif _NOT_MUCH.search(low) is not None:
                for area in areas:
                    if found.levels.get(area) != "limit":
                        found.levels[area] = "maybe"
                rated += len(areas)
            elif _CAN.search(low) is not None:
                found.notes.append(own)
                for area in areas:                                # D163: "can enjoy being made to ...": sometimes, so a like
                    if area not in found.levels:
                        found.levels[area] = "like"
            elif _POSITIVE.search(low) is not None:
                level = "like" if _SOMEWHAT.search(low) is not None or _STRONG.search(low) is None else "love"
                for area in areas:
                    if _ORDER.get(found.levels.get(area), -1) < _ORDER[level] and found.levels.get(area) != "limit":
                        found.levels[area] = level
                rated += len(areas)
                previous = areas
                listed = _AREA.sub(" ", _POSITIVE.sub(" ", _STRONG.sub(" ", _SOMEWHAT.sub(" ", low))))
                if len([w for w in re.findall(r"[a-z']+", listed) if w not in ("i", "also", "and", "my", "for", "the", "a", "tasks", "to", "with")]) >= 4:
                    found.notes.append(own)                       # it says more than the names of areas: kept as written
            previous = areas or previous
    about_kinks = re.search(r"\bkinks?\b", plain_text(text)) is not None
    return found if rated >= (1 if about_kinks else 3) else None


# ---------------------------------------------------------------- what they train with at home (D163)

_GYM = re.compile(r"\b(?:my|a|the|our|i have|i've got|i own|i've) (?:small |little |own )?(?:home |garage |basement )?(?:gym|weights room)\b|\bhome gym\b|\bat home i(?:'ve| have)\b")
_GYM_PIECES = (("treadmill", r"\btreadmills?\b"), ("rower", r"\brow(?:ing machine|er)s?\b"), ("exercise_bike", r"\b(?:exercise|stationary|spin|air) bikes?\b"),
               ("weights", r"\b(?:free ?weights?|dumb ?bells?|kettle ?bells?)\b"), ("bands", r"\b(?:exercise|resistance|elastic|fitness) bands?\b"))


def gym_from_words(text: str) -> list[str]:
    """The pieces of their home gym named in the same message ("in my home gym (treadmill, dumbbells)"); [] for anything else."""
    low = plain_text(text) if isinstance(text, str) and len(text) <= 2500 else ""
    if _GYM.search(low) is None or re.search(r"\b(?:don't|do not|no longer|never|wish|want to buy|sold)\b[^.!?]{0,40}\b(?:gym|treadmill|weights)\b", low):
        return []
    return [piece for piece, pattern in _GYM_PIECES if re.search(pattern, low)]


# ---------------------------------------------------------------- who sets the tasks

_WHO_SETS = re.compile(
    r"\b((should|shall|do|can|must|may|am|could) i|whether i (should|can|must|need to)|if i (should|can|must|need to)|i (should|need to|have to|must))\b"
    r"[^?.!\n]{0,40}\b(add|set|create|make|write|assign|give|put|pick|choose)\w*\b[^?.!\n]{0,40}\btasks?\b"
    r"|\bwho\b[^?.!\n]{0,30}\b(add|set|create|make|write|assign|give|pick|choose)\w*\b[^?.!\n]{0,30}\btasks?\b"
    r"|\btasks?\b[^?.!\n]{0,60}\bcom(e|es|ing) from (you|me)\b"
    r"|\bi(?:'ve| have| just)? added\b[^?.!\n]{0,20}\btasks?\b")


def asks_who_sets_tasks(text: str) -> bool:
    return isinstance(text, str) and len(text) <= 600 and _WHO_SETS.search(plain_text(text)) is not None
