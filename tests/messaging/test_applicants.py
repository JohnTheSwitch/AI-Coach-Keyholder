"""D287 (owner, 2026-12-23): a new person's public statistics decide who gets the owner's saved message; only his Approve invites. Invented people, no network."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from messaging.applicants import DAY, Applicants, asks_to_join, judge, saved_message
from messaging.join_requests import JoinRequests
from tests.lines.test_lines import core
from tests.messaging.test_join_requests import STRANGER, Client, conversation, watch

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
ASKS = "Hi, are you still looking for testers?"


def profile(longest=30, total=100, locks=20, joined="2024-01", shown=True, activity=None, **user):
    return ({"user": {"joinedAt": joined, **user}, "showPublicStatistics": shown,
             "headline": {"longestLockSeconds": longest * DAY, "timeLockedSeconds": total * DAY, "locksCompleted": locks}},
            {"wearer": {"activity": activity or {"averageLockDuration": 5 * DAY, "emergencyUnlocks": 3, "desertedLocks": 0}}})


@pytest.mark.parametrize("found, kind, word", [
    (profile(), "good", "longest lock 30 days"), (profile(14, 60, 10, "2026-06"), "good", "6 months"), (profile(longest=13), "unsure", "the longest lock"),
    (profile(total=59), "unsure", "the total time"), (profile(locks=9), "unsure", "the number of locks"), (profile(joined="2026-07"), "unsure", "the time on Chaster"),
    (profile(joined=None), "unsure", "the time on Chaster"), (profile(shown=False), "unsure", "hidden"), (({"user": {}}, None), "unsure", "hidden"), (None, "unsure", "couldn't read"),
    (profile(isSuspendedOrDisabled=True), "no", "suspended"), (profile(age=17), "no", "under 18"), (profile(age=30), "good", "fit your limits"),
])
def test_the_limits(found, kind, word) -> None:
    fit = judge(found, ASKS, NOW)
    assert fit.kind == kind and word in fit.words and "mergency" not in fit.words


def test_a_minor_is_refused_from_their_own_words() -> None:
    assert judge(profile(), "Can I join? I'm 16", NOW).kind == "no"
    assert judge(profile(), "Can I join? I'm 17 days in", NOW).kind == "good" and judge(profile(), "Can I join, I'm 45", NOW).kind == "good"


@pytest.mark.parametrize("text, asks", [(ASKS, True), ("I'd love to help testing it", True), ("I want to help you test this", True), ("Can I be a tester?", True), ("beta-test spot free?", True),
                                        ("Can I join?", False), ("I like the concept", False), ("hey", False), ("I don't want to be a tester", False), ("I'm not interested in testing", False),
                                        ("I have a test lock", False), ("My latest lock is long", False), ("This is a test", False), ("I need help, I joined the test by mistake", False), ("Please release me, I joined by mistake", False),
                                        ("I need help with your lock", False), ("", False)])
def test_who_asks_to_join(text, asks) -> None:
    assert asks_to_join(text) is asks


class World:
    def __init__(self, tmp_path, found=None, *, taken=0, known=False, message="The saved message.", fails=False):
        self.db, self.client, self.told, self.sent, self.invited = core(tmp_path), Client(), [], [], []
        self.w = watch(self.db, self.client, self.told)
        self.w.run(NOW)
        self.w.tenant_status = lambda account: None
        self.w.join = JoinRequests(self.db, owner_user_id="owner", resolve_user=lambda d: d, invite=lambda *a: self.invited.append(a), send=lambda *a: True,
                                   invitation=lambda name: "", now=lambda: NOW)

        def read(name, now):
            if found == "down":
                raise RuntimeError("down")
            return found or profile()

        def send(cid, text):
            self.sent.append((cid, text))
            if fails:
                raise RuntimeError("lost")
            return True

        self.w.applicants = Applicants(profile=read, places_taken=lambda: taken, known=lambda account: known, message=lambda: message, send=send,
                                       only_theirs=lambda cid, account, now: all(m["user"] == account for m in self.client.list_messages(access_token="t", conversation_id=cid)))

    def write(self, text=ASKS, mid="m1"):
        self.client.conversations = [conversation("c1", STRANGER, text, mid)]
        self.told.clear()
        self.w.run(NOW)
        return " | ".join(t for t, _ in self.told)


def test_a_good_fit_gets_the_saved_message_once_and_is_not_invited(tmp_path) -> None:
    w = World(tmp_path)
    said = w.write()
    assert w.sent == [("c1", "The saved message.")] and w.invited == [] and "fit your limits" in said and "I sent them your saved message" in said and w.told[0][1]
    w.w.run(NOW)
    answer = w.write("I usually stay locked for two weeks.", "m2")
    assert len(w.sent) == 1 and "two weeks" in answer and "Their numbers" in answer and w.told[0][1][0][0].label.startswith("Approve")      # his answer, the numbers, the button


@pytest.mark.parametrize("more, why", [({"taken": 5}, "5 testers"), ({"known": True}, "in touch before"), ({"message": None}, "missing"),
                                       ({"found": profile(longest=2)}, "Nothing was sent"), ({"found": "down"}, "couldn't read")])
def test_when_nothing_is_sent(tmp_path, more, why) -> None:
    w = World(tmp_path, **more)
    assert why in w.write() and w.sent == [] and w.told[0][1]                                    # he can still approve


def test_something_else_gets_no_message(tmp_path) -> None:
    w = World(tmp_path)
    assert "didn't write about testing" in w.write("hey there") and w.sent == []


def test_a_suspended_account_has_nothing_to_approve(tmp_path) -> None:
    w = World(tmp_path, profile(isSuspendedOrDisabled=True))
    assert "nothing to approve" in w.write() and w.sent == [] and all(not actions for _, actions in w.told)
    w.told.clear()
    w.w.run(NOW)
    assert w.told == []


def test_somebody_ignored_before_gets_no_message(tmp_path) -> None:
    w = World(tmp_path, profile(longest=1))
    w.write()
    w.w.join.press(discord_user_id="owner", action="ignore", ident=w.told[0][1][0][0].action_id.split(":")[2])
    w.w.applicants._profile = lambda name, now: profile()
    assert "decided about them before" in w.write(mid="m2") and w.sent == []


def test_a_failed_send_is_told_and_never_repeated(tmp_path) -> None:
    w = World(tmp_path, fails=True)
    assert "it failed" in w.write()
    w.w.run(NOW)
    assert len(w.sent) == 1


def test_the_saved_message_is_a_file(tmp_path) -> None:
    assert saved_message(tmp_path / "none.txt") is None
    (tmp_path / "m.txt").write_text("Hi \U0001F642\n", encoding="utf-8")
    assert saved_message(tmp_path / "m.txt") == "Hi \U0001F642"
