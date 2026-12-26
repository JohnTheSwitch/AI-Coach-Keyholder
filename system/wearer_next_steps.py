"""
system/wearer_next_steps.py

D157 (live, 2026-12-10): the first invited wearer finished onboarding and asked what comes next. The model may not name a command, so it told
them to take a deep breath. The steps still open are facts, so code says them: at the end of onboarding, and whenever a wearer asks what is next while one is open. With none open the conversation answers as before.
Read-only.

D305 (live, 2026-12-26): asked for the password to lock themselves, the model claimed to keep it. While no lock is connected, code answers
that question and tells the person with the keyholder account that the wearer is waiting. D306: not when that person has written to them by
hand within a day; then the answer points to that message, and only asking once more tells them.
"""

from __future__ import annotations

from datetime import timedelta

from system.wearer_locale import WearerLocaleStore
from system.wearer_settings_text import asks_how_to_lock, asks_what_next

__all__ = ["WearerNextSteps"]

BY_HAND_COUNTS = timedelta(days=1)


class WearerNextSteps:
    def __init__(self, runtime, registry, *, tell_keyholder=None) -> None:
        self._runtime = runtime
        self._registry = registry
        self._tell = tell_keyholder
        self.now = self.written_by_hand = None       # D306: the clock, and when the keyholder last wrote to them by hand
        self._pointed_to = None

    def __call__(self, text: str | None = None) -> str | None:
        """`text` None: onboarding just ended. Otherwise only an answer when the message asks for the next step."""
        if text is not None and asks_how_to_lock(text) and (answer := self._how_to_lock()) is not None:
            return answer
        if text is not None and not asks_what_next(text):
            return None
        steps = self.open_steps()
        if not steps:
            return None
        return ("Next, in this order (you can send several in one message):\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
                + "\nCheck-ins come by themselves: answer each one when it arrives.")

    def _how_to_lock(self) -> str | None:
        tenant = self._registry.get(self._runtime.tenant_id)
        if tenant is None or tenant.lock_id:
            return None
        written = self.written_by_hand() if self.written_by_hand is not None else None
        if written is not None and written != self._pointed_to and self.now() - written <= BY_HAND_COUNTS:
            self._pointed_to = written
            return ("I don't hold any lock password, and I can't lock you from here: that happens in Chaster. The person who invited you has "
                    "written to you in this chat: look there first. If what you need isn't in it, ask me again and I'll tell them.")
        told = self._tell is not None
        if told:
            self._tell("lock_how" + (f":{self.now().date()}" if self.now is not None else ""), "They ask how to get into your lock (a password?) and no lock of theirs is connected yet. "
                                   "I don't hold any lock password, so please send them what they need.")
        then = ("Once you are locked in, I connect it by myself within ten minutes." if tenant.joined_over_chaster else
                "Once you are locked in, your keyholder pairs the lock with me and you confirm it here.")
        return ("I don't hold any lock password, and I can't lock you from here: that happens in Chaster. If Chaster asks for a password "
                "to join the lock, it comes from the person who invited you." + (" I've told them you're waiting." if told else " Ask them for it.")
                + " " + then)

    def open_steps(self) -> list[str]:
        rt, steps = self._runtime, []
        locale = WearerLocaleStore(rt.core).get()
        if locale.timezone is None:
            steps.append("Your time zone, so nothing arrives at night: `timezone eastern USA` or `timezone Europe/Berlin`.")
        if locale.holiday_country is None:
            steps.append("Your public holidays: `holidays US`, or `holidays none`.")
        if rt.custom_tasks is not None and not rt.custom_tasks.limits()["hard"]:
            steps.append("Your hard limits, in your own words: `limits hard ...`.")
        if rt.kinks is not None and not rt.kinks.levels():
            steps.append("What you love, like and never want: `kinks` shows how.")
        if rt.obedience is not None and not rt.obedience.owned_gear():
            steps.append("The gear you own, if any: just tell me what you have.")
        tenant = self._registry.get(rt.tenant_id)
        if tenant is not None and not tenant.lock_id:
            steps.append("Your lock: nothing to do. Once you are locked in this account's lock, I connect it by myself within ten minutes."
                         if tenant.joined_over_chaster else
                         "Your lock: your keyholder pairs it with you, then you confirm it here. Until then nothing acts on it.")
        elif tenant is not None and tenant.pairing_confirmed_at is None:
            steps.append("Confirm your lock: `confirm lock`.")
        return steps
