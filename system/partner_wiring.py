"""
system/partner_wiring.py

Owner, 2026-11-29 (D69): connects the exemptions module's partner release to the release engine's spend. In `system/` because nothing
user-facing (the bot included) may import the release engine (tests/release_engine/test_service.py::TestSecrecy).
"""

from __future__ import annotations

__all__ = ["wire_partner"]


def wire_partner(exemption_service) -> None:
    from release_engine.ledger import reverse_entry
    from release_engine.partner import spend_in_transaction
    exemption_service.partner_refund = (lambda tx, entry_id, now:
                                        reverse_entry(tx, original_entry_id=entry_id, reason_code="partner_release.not_opened", now=now))
    exemption_service.partner_spend = (lambda tx, user, cost, exemption_id, now:
                                       spend_in_transaction(tx, user_id=user, cost=cost, exemption_id=exemption_id, now=now))
