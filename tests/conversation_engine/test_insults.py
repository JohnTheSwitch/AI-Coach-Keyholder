"""D185: an insult aimed at the keyholder, the apology, and everything that is neither. Invented examples."""

from __future__ import annotations

import pytest

from conversation_engine.drafts import brief, respect_note
from conversation_engine.insults import apologises, insults_keyholder, still_owes_an_apology


@pytest.mark.parametrize("message", ["Sure, sweet dreams, bitch", "You stupid cow", "You're pathetic", "Fuck you", "Oh fuck off", "Shut up", "Are you stupid?", "you are such an idiot", "Good night bitch!",
                                     "Go to hell", "your a bitch", "you fucking idiot", "Bitch."])
def test_insults(message) -> None:
    assert insults_keyholder(message)


@pytest.mark.parametrize("message", [
    "Womp womp", "You're mean", "That's unfair", "I will nap when I want", "So predictable. Do you know how to say anything else?", "I hate this cage", "Please let me out", "I'm your bitch",
    "Make me your little bitch", "Call me a pathetic slut", "I'm such an idiot", "My boss is an idiot", "This exam was a bitch", "I want to fuck you", "You make me feel stupid", "Fuck, that was hard",
    "She told me to shut up", "I feel worthless today", "You're not stupid", "Would you fuck me?", "I ate a pig roast", "You two are dumb together in that film", "I saw a cow", "I beg you"])
def test_not_an_insult(message) -> None:
    assert not insults_keyholder(message)


def test_apologies() -> None:
    assert apologises("I'm sorry, Mistress") and apologises("I shouldn't have called you that") and apologises("Please forgive me")
    assert not apologises("Sorry not sorry") and not apologises("I'm not going to apologise") and not apologises("I'm not sorry") and not apologises("Sorry, bitch")


def test_until_the_apology() -> None:
    assert still_owes_an_apology(["Shut up", "What's up?"]) and not still_owes_an_apology(["Shut up", "I'm sorry"]) and not still_owes_an_apology(["Hi"]) and not still_owes_an_apology([])


def test_the_tone() -> None:
    rude = (("user", "Shut up"), ("assistant", "Nobody speaks to me like that."))
    assert "cold sentences" in brief({}, (), "Shut up") and "amused and quick" not in brief({}, (), "Shut up")
    assert "still waiting for an apology" in brief({}, rude, "What's for dinner?") and "it is over" in brief({}, rude, "I'm sorry")
    assert respect_note("Hi", (*rude, ("user", "I'm sorry"), ("assistant", "Good."))) is None and respect_note("Womp womp", ()) is None
    assert respect_note("I feel awful, you idiot", ()) is None                  # a bad day is never a question of respect
