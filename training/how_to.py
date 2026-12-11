"""
training/how_to.py

D173 (2026-12-11): how an exercise is done, in three short sentences, for a wearer who meets it for the first time or asks ("how do I do a dead bug?").
Fixed text, no model: wrong form advice could hurt somebody. An exercise that isn't known here gets no instructions, never a guess.
"""

from __future__ import annotations

import re

__all__ = ["how_to", "asks_how", "says_unfamiliar"]

# (pattern on the exercise's name, instructions). The first match counts, so the special ones come before the general ones.
_HOW = tuple((re.compile(p), text) for p, text in (
    (r"goblet", "Hold one weight upright against your chest with both hands, feet a bit wider than your hips. Sit down between your knees with your heels on the floor and your chest up, "
                "as deep as feels good, then stand up."),
    (r"romanian deadlift|\brdl\b", "Stand with the weights in front of your thighs, knees slightly bent. Push your hips back and let the weights slide down your legs to just below the knee, back flat. "
                                   "You feel it behind your thighs; then push your hips forward and stand up."),
    (r"reverse lunge", "Stand tall and take a long step back. Lower until your back knee almost touches the floor, with your weight on the front heel, then push back up to standing. "
                       "Hold on to the bench or a wall if you wobble."),
    (r"split squat", "Stand in a long stride and stay there. Lower straight down until your back knee almost touches the floor, then push up through the front heel."),
    (r"step.?up", "Put your whole foot on a bench that can't move. Push through that heel until you stand on top, then step down slowly with the other foot first."),
    (r"(?:glute|hip) bridge", "Lie on your back, knees bent, feet flat near your bottom, the weight across your hips. Push your hips up until your body is a straight line from shoulders to knees, "
                              "squeeze for a second, and lower slowly."),
    (r"dead bug", "Lie on your back, arms straight up, knees bent above your hips. Lower one arm behind you and the opposite leg towards the floor while your lower back stays pressed down, come back, "
                  "then the other side. Too hard? Move only the legs."),
    (r"plank", "Rest on your forearms and toes, or on your knees, in one straight line from head to heels. Tighten your stomach and your bottom and keep breathing. Stop when your hips sag."),
    (r"sit.?up|crunch", "Lie on your back, knees bent, feet flat. Curl up slowly with your hands at your chest, not pulling your neck, and lower just as slowly."),
    (r"floor press", "Lie on your back on the floor, knees bent, one weight in each hand, palms facing each other. Press up until your arms are straight, then lower until your upper arms touch the floor, "
                     "elbows close to your body. The floor stops you before your shoulders have to stretch."),
    (r"one.?arm row|dumbbell row", "Put one hand and the same knee on the bench, back flat like a table. Pull the weight with the other hand towards your hip, elbow close to your body, and lower it slowly. "
                                   "Do all of one side, then the other."),
    (r"push.?up on the bench|(?:incline|bench) push.?up", "Put your hands on the edge of the bench, which must not slide, and walk your feet back until your body is one straight line. "
                                                          "Lower your chest to the bench with your elbows close, then push back up."),
    (r"push.?up", "Hands a bit wider than your shoulders, body in one straight line. Lower your chest with your elbows close, then push up. On your knees is fine."),
    (r"curl", "Stand tall, a weight in each hand, elbows at your sides. Bend your arms without swinging, then lower slowly."),
    (r"pull.?apart", "Hold a light band in front of you at chest height, arms almost straight. Pull it apart until it touches your chest, squeeze your shoulder blades together, and go back slowly."),
    (r"rotation|rotator", "Fix a light band to something solid at elbow height and stand side-on to it. Keep your elbow bent and pressed against your side, turn your forearm outwards, and come back slowly. "
                          "It should feel easy; never push into pain."),
    (r"row(?:ing|er)\b", "Push with your legs first, then lean back a little, then pull the handle to your ribs. Go back in the opposite order: arms, body, legs. Long and calm beats fast."),
    (r"uphill|incline walk", "Walk at your usual pace and raise the incline a little until you breathe harder but can still talk. Don't hold on to the rails."),
))


def how_to(name: str) -> str | None:
    """The instructions for an exercise by its name, or None when it isn't known here."""
    folded = " ".join((name or "").lower().split())
    return next((text for pattern, text in _HOW if pattern.search(folded)), None)


_ASKS = re.compile(r"\b(?:how (?:do|should|can|to|does|is|are)\b.{0,40}|(?:what(?:'s| is| are| does)|explain|describe|show me)\b.{0,30})")
_UNFAMILIAR = re.compile(r"\b(?:unfamiliar with|not familiar with|never (?:heard of|done)|don't know (?:how to do |what )?|do not know (?:how to do |what )?|new to)\b.{0,40}\b(?:exercises?|movements?|them|these)\b|"
                         r"\b(?:exercises?|movements?|of them|of these)\b.{0,25}\b(?:new|unknown|unfamiliar) to me\b")
_LOADS = re.compile(r"\bhow (?:many|much|long|often|heavy|did|was|were|am|about)\b")


def asks_how(text: str) -> bool:
    """The message asks how something is done or what it is; how many or how heavy is another question."""
    folded = " ".join((text or "").lower().replace("\u2019", "'").split())
    return len(folded) <= 300 and _LOADS.search(folded) is None and _ASKS.search(folded) is not None


def says_unfamiliar(text: str) -> bool:
    """"Some of these exercises are new to me", "I've never done these"."""
    return isinstance(text, str) and len(text) <= 500 and _UNFAMILIAR.search(" ".join(text.lower().replace("\u2019", "'").split())) is not None
