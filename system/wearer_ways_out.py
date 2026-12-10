"""
system/wearer_ways_out.py

D159 (owner, 2026-12-10): another wearer is told once, when their lock is connected, how their lock opens, and gets the same list when they ask
to be let out without saying what for. Written by code from their own settings (allowance, partner weekend, the release relock switch), never by
the model. Nothing here opens anything.
"""

from __future__ import annotations

from exemptions.service import RELEASE_HOURS

__all__ = ["ways_out"]


def ways_out(*, allowance: tuple[int, int] | None, partner: bool, free_weekend: bool, relock_rule: bool) -> str:
    lines = ["How your lock opens. Each time I open Chaster's hygiene opening: the combination appears in Chaster, your lock isn't ended, and you "
             "relock there when you're done."]
    if allowance is not None:
        breaks, minutes = allowance
        lines.append(f"- To clean: say `hygiene opening`. {breaks} a week, {minutes} minutes each.")
    lines.append("- For your health, an event, work or travel: say `wear exemption` and tell me why.")
    if partner:
        lines.append("- For time with your partner: say `partner release`. " +
                     ("Once a weekend, on Saturday or Sunday, it's free and lasts 3 hours. If I don't answer, you can open it yourself then with the hygiene opening in Chaster. Another one, or one on a weekday, costs a release token." if free_weekend else "It costs a release token."))
    lines.append("- An earned release comes by itself: I tell you and open your lock" +
                 (f" for {RELEASE_HOURS} hours." if relock_rule else ". You relock when you like."))
    lines.append("Your own words work too. In an emergency don't wait for me: Chaster's emergency unlock is always yours, and a health or safety need "
                 "never counts against you.")
    return "\n".join(lines)
