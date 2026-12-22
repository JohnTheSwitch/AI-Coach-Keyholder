"""
system/wearer_next_steps.py

D157 (live, 2026-12-10): the first invited wearer finished onboarding and asked what comes next. The model may not name a command, so it told
them to take a deep breath. The steps still open are facts, so code says them: at the end of onboarding, and whenever a wearer asks what is next while one is open. With none open the conversation answers as before.
Read-only.
"""

from __future__ import annotations

from system.wearer_locale import WearerLocaleStore
from system.wearer_settings_text import asks_what_next

__all__ = ["WearerNextSteps"]


class WearerNextSteps:
    def __init__(self, runtime, registry) -> None:
        self._runtime = runtime
        self._registry = registry

    def __call__(self, text: str | None = None) -> str | None:
        """`text` None: onboarding just ended. Otherwise only an answer when the message asks for the next step."""
        if text is not None and not asks_what_next(text):
            return None
        steps = self.open_steps()
        if not steps:
            return None
        return ("Next, in this order (you can send several in one message):\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(steps, 1))
                + "\nCheck-ins come by themselves: answer each one when it arrives.")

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
