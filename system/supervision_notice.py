"""
system/supervision_notice.py

Owner, 2026-12-06 ("I didn't know I was in a supervision"; chose "Yes, both"): the wearer gets one DM when Supervision Mode starts for an area and
one when it ends, saying what it changes and what ends it. Never a score. Outbox consumers of `supervision.entered` / `supervision.exited`
(registered through `build_consumer_registry(extra_consumers=...)`); each writes only a notification row in the consumer's own transaction.
"""

from __future__ import annotations

from notifications.queue import enqueue_in_transaction

__all__ = ["supervision_notice_consumers", "entered_text", "exited_text"]

KIND = "supervision"


def entered_text(domain_id: str, check_in_domain: str | None) -> str:
    if domain_id == check_in_domain:
        return ("Supervision Mode has started for your routine: your recent check-ins, training and tasks have slipped. Until it ends you get one "
                "photo check-in a day instead of text check-ins (three text check-ins a day if photo check-ins are off), and it holds your "
                "release. What ends it: check-ins answered on time and training or tasks verified in Chaster. Ask \"am I under supervision\" "
                "any time to see where it stands.")
    if domain_id == "hygiene":
        return ("Supervision Mode has started for your hygiene openings: recent openings went wrong. It holds your release until it ends. "
                "What ends it: hygiene openings relocked on time. Ask \"am I under supervision\" any time to see where it stands.")
    return (f"Supervision Mode has started for {domain_id.replace('_', ' ')}. It holds your release until it ends, and it ends by itself once "
            "your record there is good again. Ask \"am I under supervision\" any time to see where it stands.")


def exited_text(domain_id: str, check_in_domain: str | None) -> str:
    area = "your routine" if domain_id == check_in_domain else "your hygiene openings" if domain_id == "hygiene" else domain_id.replace("_", " ")
    tail = " Check-ins go back to your usual number." if domain_id == check_in_domain else ""
    return f"Supervision Mode has ended for {area}; it no longer holds your release from there.{tail}"


def supervision_notice_consumers(user_id: str, check_in_domain: str | None) -> dict:
    """event type -> handler, for `extra_consumers={"supervision_notice": ...}`."""
    def notify(tx, event, text) -> None:
        domain = event.payload.get("domain_id")
        if not isinstance(domain, str) or not domain:
            return
        enqueue_in_transaction(tx, user_id=user_id, kind=KIND, dedupe_key=f"supervision:{event.event_type}:{event.id}",
                               text=text(domain, check_in_domain), now=event.occurred_at)

    return {
        "supervision.entered": lambda tx, event: notify(tx, event, entered_text),
        "supervision.exited": lambda tx, event: notify(tx, event, exited_text),
    }
