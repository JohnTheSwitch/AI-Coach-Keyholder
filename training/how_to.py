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
    (r"front squat", "Rest the bar on the front of your shoulders, elbows high and pointing forward. Sit straight down with your chest up and your heels on the floor, then drive up with your elbows "
                     "still high. If the bar rolls, the weight is too much."),
    (r"back squat|^squat", "Set the bar on your upper back, not your neck, feet a bit wider than your hips. Breathe in, sit down between your heels with your chest up until your hips are about level with "
                           "your knees, then push the floor away. Set the safety bars just below your lowest point."),
    (r"bench press", "Lie with your eyes under the bar, shoulder blades pulled together, feet flat. Lower the bar to the lower part of your chest with your elbows at about 45 degrees, then press up and "
                     "slightly back. Alone, set the safety bars at chest height."),
    (r"incline dumbbell press", "Set the bench to about 30 degrees, shoulder blades pulled together. Lower the weights beside your upper chest with your elbows at about 45 degrees, then press them up and "
                                "slightly together."),
    (r"hip thrust", "Upper back against the bench, the bar with a pad across your hips, shins upright at the top. Push through your heels until your hips are level with your shoulders, chin down, hold for a "
                    "second and lower slowly. The push comes from your bottom, not your lower back."),
    (r"glute ham raise|nordic(?! walk)", "Knees on the pad, feet held firmly, body straight from knees to head. Lower yourself as slowly as you can, catch yourself with your hands at the bottom, and push off just "
                                "enough to come back up."),
    (r"leg extension", "Set the pad just above your feet and your knees in line with the machine's hinge. Straighten your legs, hold for a second at the top, and lower slowly without letting the weight rest."),
    (r"leg curl", "Set the pad just above your heel and your knee in line with the machine's hinge. Pull your heel towards your bottom without lifting your hips, then let it back slowly."),
    (r"seated calf", "Balls of your feet on the edge, the weight on your knees. Let your heels sink until you feel the stretch, wait a second, then push up as high as you can."),
    (r"calf raise", "Balls of your feet on an edge, legs straight, the bar on your back. Let your heels sink and stay in the stretch, then push up as high as you can without bouncing."),
    (r"pull.?ups?", "Hang with your hands a bit wider than your shoulders. Pull your shoulder blades down first, then your elbows to your ribs until your chin is over the bar, and lower all the way without "
                    "swinging."),
    (r"cable row", "Sit tall, knees slightly bent. Pull the handle to your belly with your elbows close, squeeze your shoulder blades together, and let it forward slowly without rounding your back."),
    (r"pushdown", "Elbows at your sides and still. Push the handle down until your arms are straight, then let it up slowly to about chest height."),
    (r"pec deck", "Set the seat so the handles are at chest height, elbows slightly bent. Bring your arms together in a wide arc, squeeze for a second, and open slowly only as far as your shoulders feel good."),
    (r"lateral raise", "A weight in each hand, elbows slightly bent. Lift your arms out to the sides up to shoulder height, leading with your elbows and without swinging, then lower slowly."),
    (r"decline crunch", "Hook your feet in, hands at your chest. Curl up rib by rib and stop before you sit upright, then lower slowly without dropping back."),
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
    (r"brisk walk", "Walk as fast as you can without running, tall, with your arms swinging. You should breathe harder but still be able to talk. Don't hold on to the rails."),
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
