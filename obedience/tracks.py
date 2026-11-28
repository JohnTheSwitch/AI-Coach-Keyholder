"""
obedience/tracks.py

Training tracks (owner, 2026-11-28: "I want to be trained in not only prostate. I want a prostate, riding and deepthroat to be too.").
About half of erotic days are a training session (his answer: "About half of erotic days"); the track trained least recently comes next.
Each track moves to its next stage after STAGE_AFTER verified sessions of it and stays at the top stage after that. Gear (his words): "the
big Lovetoy can be used both for riding and deepthroat. The small one is really just for stretching", so the purple RealRock is only the
warm-up stretch before riding. Proof: "only photo", never the face.

The stages (minutes, holds) are decided by Claude, 2026-11-28; the owner may change any of them. Deepthroat safety (Claude, same day):
hands always free, never with cuffs, a gag or a blindfold, an empty stomach, stop at once on pain or a gag that won't settle.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["TRACKS", "Track", "STAGE_AFTER", "TRACK_SHARE", "TRACK_REPLACES", "track_of", "track_uses"]

STAGE_AFTER = 3                 # verified sessions per stage
TRACK_SHARE = 0.5               # of erotic days (owner, 2026-11-28)
TRACK_REPLACES = frozenset({"prostate_training", "dildo_ride"})   # the old single tasks these tracks took over

PHOTO_BEHIND = "Photo from behind, waist down only."


@dataclass(frozen=True)
class Track:
    name: str                   # riding | deepthroat | prostate
    needs: frozenset
    uses: frozenset             # main gear for "never two days in a row"
    stages: tuple[str, ...]     # the Chaster text of each stage
    dm_note: str = ""
    warm_up_gear: str | None = None
    warm_up: str = ""


TRACKS: tuple[Track, ...] = (
    Track("prostate", frozenset({"deep_diver"}), frozenset({"plug"}), (
        "Prostate training, stage 1: the Deep Diver in, lying down, hands off the cage. Photo of the plug base only. 25 minutes.",
        "Prostate training, stage 2: the Deep Diver in, lying down, hands off the cage the whole time. Photo of the plug base only. 30 minutes.",
        "Prostate training, stage 3: the Deep Diver in, on your back, knees up, hands off the cage. Photo of the plug base only. 35 minutes.",
        "Prostate training, stage 4: the Deep Diver in, lying down, hands flat beside you the whole time. Photo of the plug base only. 40 minutes.",
        "Prostate training, stage 5: the Deep Diver in, lying down, hands flat beside you, no touching at all. Photo of the plug base only. "
        "45 minutes.",
    ), dm_note="Doing the session is what counts. A hands-free orgasm is allowed and is never counted as a release."),
    Track("riding", frozenset({"dildo_big"}), frozenset({"plug"}), (
        "Riding training, stage 1: the big Lovetoy stuck to the floor, water-based lube, riding it slowly, as deep as is comfortable. "
        + PHOTO_BEHIND + " 10 minutes.",
        "Riding training, stage 2: the big Lovetoy stuck to the floor, water-based lube, riding it, all the way down at least 5 times. "
        + PHOTO_BEHIND + " 15 minutes.",
        "Riding training, stage 3: the big Lovetoy stuck to the floor, water-based lube, riding it; 3 times sit all the way down and hold "
        "30 seconds. " + PHOTO_BEHIND + " 20 minutes.",
        "Riding training, stage 4: the big Lovetoy stuck to the floor, water-based lube, riding it at a steady pace; 5 holds of 60 seconds "
        "all the way down. " + PHOTO_BEHIND + " 25 minutes.",
        "Riding training, stage 5: the big Lovetoy stuck to the floor, water-based lube, riding it at a steady pace; 5 holds of 2 minutes "
        "all the way down. " + PHOTO_BEHIND + " 30 minutes.",
    ), warm_up_gear="dildo_purple", warm_up="Stretch on the purple RealRock for 5 minutes first."),
    Track("deepthroat", frozenset({"dildo_big"}), frozenset({"throat"}), (
        "Deepthroat training, stage 1: the big Lovetoy on a mirror or wall at mouth height; slow, as deep as is comfortable, breathing "
        "through your nose. Photo of the dildo only, no face. 5 minutes.",
        "Deepthroat training, stage 2: the big Lovetoy on a mirror or wall at mouth height; 5 times as deep as you can and hold 5 seconds. "
        "Photo of the dildo only, no face. 10 minutes.",
        "Deepthroat training, stage 3: the big Lovetoy on a mirror or wall at mouth height; 10 holds of 10 seconds at your deepest. "
        "Photo of the dildo only, no face. 10 minutes.",
        "Deepthroat training, stage 4: the big Lovetoy on a mirror or wall at mouth height; 10 holds of 15 seconds, a little deeper each "
        "time. Photo of the dildo only, no face. 15 minutes.",
        "Deepthroat training, stage 5: the big Lovetoy on a mirror or wall at mouth height; 10 holds of 20 seconds at your deepest, slow "
        "and controlled. Photo of the dildo only, no face. 15 minutes.",
    ), dm_note=("On an empty stomach (nothing to eat for 2 hours). Hands free, never with cuffs, a gag or a blindfold. Breathe through your "
                "nose between holds. Stop at once on pain or a gag that won't settle: doing the session counts, not the depth.")),
)
_BY_NAME = {t.name: t for t in TRACKS}


def track_of(key: str) -> Track | None:
    """`track:<name>:<stage>` -> its Track."""
    if not key.startswith("track:"):
        return None
    return _BY_NAME.get(key.split(":")[1] if key.count(":") >= 1 else "")


def track_uses(key: str) -> frozenset:
    track = track_of(key)
    return track.uses if track is not None else frozenset()
