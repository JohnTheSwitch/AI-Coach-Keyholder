"""D166 (owner, 2026-12-10): time with a partner comes with little warning, so plain words for it show the card at once. It opens nothing by itself."""

from __future__ import annotations

import pytest

from exemptions.let_out import EXEMPTION, HYGIENE, PARTNER, WAYS, let_out_request


@pytest.mark.parametrize("text", ["open me for my partner", "Open for my wife please", "It's time for my weekend release", "Can I have my free release now?", "My girlfriend is in the mood",
                                  "My partner wants sex, may I be unlocked?", "We're going to have sex in an hour, please unlock me then", "Sir, my boyfriend wants me unlocked tonight"])
def test_time_with_a_partner_in_plain_words(text) -> None:
    assert let_out_request(text) == PARTNER


@pytest.mark.parametrize("text", ["My partner is watching TV", "We had sex yesterday, it was great", "My partner might want sex on Saturday", "How does my weekend release work?",
                                  "My partner doesn't want sex today"])
def test_talk_about_a_partner_is_no_request(text) -> None:
    assert let_out_request(text) != PARTNER


def test_the_other_ways_stay() -> None:
    assert let_out_request("Can you unlock me to clean myself?") == HYGIENE and let_out_request("It hurts, I need to take it off") == EXEMPTION
    assert let_out_request("Can you let me out?") == WAYS and let_out_request("I walked the dog") is None
