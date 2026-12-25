"""
protocol/program.py

The one-year program (owner, 2026-12-25; D299): the words of its 25 steps, the evenings, the exams and the Sunday poses. Pure functions: nothing
here reads or writes a database. Everything is chosen from what a wearer owns and likes (`Can`); a step that does not fit is replaced by another.

Rules every text here keeps: private, no face in a photo, no strong pain, nothing that pulls on the neck, restraints 30 minutes at most and never
rope on a limb with a blindfold, nothing to write.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, timedelta

__all__ = ["Can", "TOP_STEP", "EXAMS", "EXAM_REWARD", "step_text", "evening", "evening_kind", "choices", "sunday_pose", "month_index", "CARE_TEXT",
           "KNEEL_PHOTO", "SUNDAY", "TRAINING_FIRST", "EVENING", "RELOCK", "DRAW", "HOLD", "HARDER", "CARE", "DRILL", "WEAR", "NO_PHONE", "FASTER",
           "SHORT_NOTICE", "RELEASE_KNEEL", "BLINDFOLD", "VIBRATOR", "CHOOSE", "HOUR"]

KNEEL_PHOTO, SUNDAY, TRAINING_FIRST, EVENING, RELOCK = 3, 4, 5, 6, 7
DRAW, HOLD, HARDER, CARE, DRILL = 9, 10, 11, 12, 13
WEAR, NO_PHONE, FASTER, SHORT_NOTICE, RELEASE_KNEEL = 15, 16, 17, 18, 19
BLINDFOLD, VIBRATOR, CHOOSE, HOUR = 21, 22, 23, 24
EXAMS = {8: 1, 14: 2, 20: 3, 25: 4}                      # step -> exam number
TOP_STEP = 25
EXAM_REWARD = {1: "0.25", 2: "0.25", 3: "0.25", 4: "1"}  # progress toward a token, once each
BEHIND = "Photo from behind, waist down only."


@dataclass(frozen=True)
class Can:
    """What fits this wearer: the words for a piece they own and like, or None / False."""
    photos: bool = True                 # photo check-ins are on
    photos_of_tasks: bool = True        # their tasks end with a photo (D162)
    workouts: bool = True               # they have a training plan
    plug: str | None = None             # "the clear Bijou"
    cuffs: str | None = None            # "the leather cuffs"
    wear: tuple[str, ...] = ()          # what she may pick to wear: "the bondage harness on", "a chest harness in the red rope", "naked"
    blindfold: bool = False
    vibrator: str | None = None         # the whole vibrator evening, as a sentence with its minutes
    toys: bool = True                   # they own something to wash


def step_text(step: int, can: Can) -> str:
    """What the wearer is told when the step is announced and when it starts."""
    if step in EXAMS:
        what = {1: "three poses, 10 minutes each", 2: "harder poses" + (", with your plug in" if can.plug else ""),
                3: "40 minutes, using what you've learned so far", 4: "an hour in two parts, using everything you've learned"}[EXAMS[step]]
        reward = "a full token" if step == TOP_STEP else f"+{EXAM_REWARD[EXAMS[step]]} toward your next token"
        return (f"{'The final exam' if step == TOP_STEP else 'An exam'}, in place of my evening: {what}. Passing earns {reward} and "
                f"{'completes your year' if step == TOP_STEP else 'opens the next part'}. If you don't pass, you try again two weeks later.")
    return {
        1: "Answer my check-ins.",
        2: "Ask properly: when you ask for a hygiene opening, an exemption or a release, say please and why.",
        3: ("Kneel for your photo check-ins: you take the photo on your knees." if can.photos else
            "Kneel when you tell me a task is done."),
        4: ("Sunday inspection: every Sunday one photo in a pose I pick. It replaces one of the week's photo check-ins." if can.photos else
            "Sunday inspection: every Sunday you hold a pose I pick, then tell me it's done."),
        5: ("Training first: on training days, temptations and extra tasks open once your workout is in." if can.workouts else
            "Tasks first: temptations and extra tasks open once the day's task is done."),
        6: "My evening: once a week I pick something for 20 to 30 minutes. If you have plans, it moves to another day, free.",
        7: "Kneel to relock: after every hygiene opening or release you close the lock on your knees.",
        9: "My draw: on the 1st of each month you pick one of three hidden cards. Two are good for you, one is a longer Sunday pose.",
        10: "Hold the pose: on Sundays you hold it for 3 minutes" + (" before the photo." if can.photos else "."),
        11: "Harder poses on Sundays.",
        12: ("Toy care: once a month you wash your toys" if can.toys else "Care: once a month you clean your cage without unlocking it")
            + (", with one photo of the result." if can.photos else "."),
        13: "Pose drill: one evening a month is three poses, 2 minutes each.",
        15: ("I pick what you wear on my evening." if can.wear else "Stillness: on my evening your hands stay where I put them, the whole time."),
        16: "No phone on my evening: no phone and no games" + (", except for the photo." if can.photos else "."),
        17: ("Faster photos: a photo check-in is due in 90 minutes instead of 2 hours." if can.photos else
             "Your evening starts on time: you're ready when I said."),
        18: "Shorter notice: I announce my evening 2 hours ahead, not in the morning.",
        19: "Kneel before a release: you kneel before you open the lock.",
        21: ("A blindfold on my evening" + (", off only for the photo." if can.photos else ".") if can.blindfold else
             "Eyes closed on my evening, the whole time."),
        22: ("A vibrator evening once a month, hands off the cage." if can.vibrator else
             "A still evening once a month: one pose, no moving."),
        23: "You choose: once a month you pick my evening from three options.",
        24: "The hour: once a month my evening is two parts of 30 minutes with a break.",
    }[step]


def _number(*parts) -> int:
    return int(hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:8], 16)


EASY = ("kneeling upright, hand on your thigh", "kneeling, sitting back on your heels", "standing straight, feet apart, one hand behind your back",
        "kneeling, knees wide apart")
HARD = ("on all fours", "kneeling upright, knees wide apart, one hand behind your back", "standing on your toes, legs apart, one hand behind your back",
        "lying on your side, top leg pulled up", "one knee on the floor, back straight, one hand behind your back")


def sunday_pose(day: date, step: int, *, long: bool = False) -> str:
    """The pose of that Sunday, in words that stand after "Sunday inspection:". One hand stays free for the phone."""
    poses = EASY + HARD if step >= HARDER else EASY
    pose = poses[_number("sunday", day.isocalendar()[:2]) % len(poses)]
    minutes = 5 if long else 3 if step >= HOLD else 0
    return f"{pose}." + (f" Hold it for {minutes} minutes first." if minutes else "")


def month_index(monday: date) -> int:
    """0 for the week whose Monday is the month's first, 1 for the next, ..."""
    return (monday.day - 1) // 7


def evening_kind(monday: date, step: int, *, exam: bool) -> str:
    """What this week's evening is: the exam while one is open, else the month's special evenings, else an ordinary one."""
    if exam and step in EXAMS:
        return f"exam:{EXAMS[step]}"
    special = {0: ("drill", DRILL), 1: ("vibrator", VIBRATOR), 2: ("choose", CHOOSE), 3: ("hour", HOUR)}.get(month_index(monday))
    return special[0] if special is not None and step >= special[1] else "evening"


POSES = ("kneeling upright, hands on your thighs", "on all fours", "kneeling, sitting back on your heels, palms up", "kneeling, hands behind your back")


def _start(text: str) -> str:
    return text[:1].upper() + text[1:]


def _ordinary(seed, step: int, can: Can, extra: str | None) -> tuple[str, int]:
    """(the words without the photo, minutes): what she wears, a blindfold or closed eyes, the pose, and one extra."""
    n = _number("evening", *seed)
    pose = POSES[n % 2 if extra == "cuffs" else n % len(POSES)]
    if extra == "cuffs":
        pose = f"kneeling, wrists in {can.cuffs} in front, the key or release in reach"
    parts, minutes = [], (20, 25, 30)[(n >> 4) % 3]
    if step >= WEAR and can.wear:
        parts.append(can.wear[(n >> 8) % len(can.wear)])
    if step >= BLINDFOLD:
        parts.append("blindfolded" if can.blindfold else "eyes closed")
        minutes = min(minutes, 20) if extra == "cuffs" else minutes
    parts.append(pose)
    if extra == "plug":
        parts.append(f"{can.plug} in")
    return _start(", ".join(parts)), minutes


def _extras(can: Can) -> list[str | None]:
    return [None] + (["plug"] if can.plug else []) + (["cuffs"] if can.cuffs else [])


def choices(monday: date, step: int, can: Can) -> list[str]:
    """The three options of the evening the wearer picks."""
    extras = _extras(can)
    out: list[str] = []
    n = 0
    while len(out) < 3:
        words, minutes = _ordinary((monday, "choice", n), step, can, extras[n % len(extras)])
        text = f"{words}. {BEHIND} {minutes} minutes."
        if text not in out:
            out.append(text)
        n += 1
    return out


def evening(kind: str, monday: date, step: int, can: Can) -> str:
    """The task of an evening: what to do, what the photo shows, how long."""
    wear = f"{can.wear[_number('exam', monday) % len(can.wear)]}, " if can.wear and step >= WEAR else ""
    plug = f"{can.plug} in, " if can.plug else ""
    if kind == "exam:1":
        return f"Exam: 10 minutes kneeling upright, 10 minutes on all fours, 10 minutes kneeling with your hands behind your back. {BEHIND}"
    if kind == "exam:2":
        return (f"Exam: {plug}10 minutes kneeling with your knees wide apart, 10 minutes on all fours, 10 minutes kneeling on your heels, "
                f"palms up. {BEHIND}")
    if kind == "exam:3":
        return (f"Exam: {wear}{plug}20 minutes kneeling, hands behind your back, then 20 minutes on all fours. No phone. {BEHIND}")
    if kind == "exam:4":
        blind = "blindfolded" if can.blindfold else "eyes closed"
        return (f"Final exam: {wear}{blind}, 30 minutes kneeling. {BEHIND} A break as long as you need. Then "
                + (f"part two: {can.vibrator}" if can.vibrator else f"part two: {plug}30 minutes on all fours, no moving."))
    if kind == "drill":
        return f"Three poses, 2 minutes each, 6 minutes in all: kneeling upright, on all fours, kneeling with your hands behind your back. {BEHIND}"
    if kind == "vibrator":
        return _start(can.vibrator) if can.vibrator else f"Kneeling upright, hands on your thighs, no moving at all. {BEHIND} 20 minutes."
    if kind == "choose":
        return choices(monday, step, can)[0]                     # hers, until the wearer picks one
    extras = _extras(can)
    if kind == "hour":
        extras = [e for e in extras if e != "cuffs"]                 # no restraint for a whole part
        first, _m = _ordinary((monday, "one"), step, can, extras[_number("hour", monday) % len(extras)])
        second = POSES[_number("two", monday) % 2]
        return f"Two parts. {first}, 30 minutes. {BEHIND} A break as long as you need, everything off. Then {second}, 30 minutes."
    words, minutes = _ordinary((monday,), step, can, extras[_number("extra", monday) % len(extras)])
    return f"{words}. {BEHIND} {minutes} minutes."


def CARE_TEXT(can: Can) -> str:
    return ("Wash your toys with warm water and soap and dry them. Photo of the clean toys only." if can.toys else
            "Clean your cage carefully without unlocking it, then dry it. Photo of the clean cage only.")


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def pick(options, *seed):
    return options[_number(*seed) % len(options)]
