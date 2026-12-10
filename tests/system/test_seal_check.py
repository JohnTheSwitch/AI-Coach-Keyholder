"""D168 (owner, 2026-12-10): the numbered seal on a wearer's backup key, checked from a photo they send when they want. Numbers and words are invented. No network, no model."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from chaster.conversation_client import MAX_INCOMING_BYTES, ChasterConversationClient
from chaster.lock_client import ChasterLockApiError
from database.database import Database
from infrastructure.database import Database as Core
from messaging.chaster_adapter import picture_urls
from system.seal_check import NOT_MINE, UNREADABLE_FILE, WORDS, WORDS_LAST, SealCheck, wants_seal_check, words_on
from tests.system.test_chaster_wearer_e2e import ACCOUNT, CONV, E2E, run
from tests.system.test_tenant_factory import NOW

U = "wearer"
PNG = b"\x89PNG\r\n\x1a\n-photo"


class World:
    def __init__(self, tmp_path) -> None:
        path = tmp_path / "seal.db"
        Database(path).migrate(now=NOW)
        self.told: list[str] = []
        self.seen: dict = {}
        self.reads = 0
        pick = iter(("tiger", "lemon", "queen", "bridge", "eagle", "butter"))
        self.core = Core(path)
        self.seal = SealCheck(self.core, user_id=U, read=self.read, tell_keyholder=lambda key, text: self.told.append(text), choose=lambda words: next(pick))

    def read(self, _image) -> str:
        self.reads += 1
        return json.dumps(self.seen)

    def photo(self, number="No. 482913", words="TIGER LEMON", there=True, loop="closed", at=NOW):
        self.seen = {"seal_visible": there, "number": number, "loop": loop, "paper_words": words}
        return self.seal.handle((PNG,), at)

    def press(self, out, label) -> str:
        action = next(a for a in out.actions if a.label == label).action_id
        _wearer, verb, card = action.split(":")
        return self.seal.press(row_id=card, action=verb, now=NOW)

    def known(self) -> World:
        self.seal.start(NOW)
        self.press(self.photo(), "Yes")
        self.seal.start(NOW)
        return self


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


class TestReading:
    @pytest.mark.parametrize("text", ["Check my seal", "Can you see from a photo whether the seal is intact?", "My backup key is in a box closed with a numbered seal",
                                      "Would you verify the seal, Sir?", "I have put a new seal on"])
    def test_they_ask_for_it(self, text) -> None:
        assert wants_seal_check(text)

    @pytest.mark.parametrize("text", ["I saw a seal at the zoo", "That sealed the deal", "Check my lock", "My key is at home", "I checked the photo"])
    def test_other_talk(self, text) -> None:
        assert not wants_seal_check(text)

    def test_the_words_on_the_paper(self) -> None:
        assert words_on("TIGER LEMON", "tiger lemon") and words_on("lemon, tiqer", "tiger lemon") and words_on("tigerlemon", "tiger lemon")
        assert not any(words_on(p, "tiger lemon") for p in ("", None, "tiger", "apple queen", "lemonade stand"))

    def test_no_two_words_are_easily_taken_for_each_other(self) -> None:
        assert all(not words_on(b, a) for a in WORDS for b in WORDS if a != b) and len(set(WORDS)) == len(WORDS)


class TestTheCheck:
    def test_no_photo_is_read_unless_they_asked(self, w) -> None:
        assert w.photo() is None and w.reads == 0
        w.seal.start(NOW)
        assert w.photo(at=NOW + WORDS_LAST + timedelta(minutes=1)) is None and w.reads == 0

    def test_the_first_photo_is_remembered_after_their_yes(self, w) -> None:
        said = w.seal.start(NOW)
        assert "TIGER LEMON" in said and w.seal.start(NOW + timedelta(hours=2)) == said                # asked again: the same words
        out = w.photo()
        assert out.text == "I read the number 482913. Is that right?"
        assert "Noted: 482913" in w.press(out, "Yes") and not w.seal.is_open(NOW) and w.told == []
        assert "QUEEN BRIDGE" in w.seal.start(NOW)

    def test_a_number_read_wrong_is_not_kept(self, w) -> None:
        w.seal.start(NOW)
        out = w.photo("482918")
        assert "sharper photo" in w.press(out, "No") and w.seal.is_open(NOW)
        assert "482913" in w.photo().text

    def test_the_same_seal(self, w) -> None:
        assert w.known().photo(words="queen bridge") == "It's the same seal: 482913, as before. Thank you for showing me." and w.told == [] and not w.seal.is_open(NOW)

    def test_an_older_photo_does_not_count(self, w) -> None:
        assert "can't read the two words" in w.known().photo(words="TIGER LEMON") and "QUEEN BRIDGE" in w.photo(words="") and w.seal.is_open(NOW)

    def test_another_number_is_asked_about_and_the_keyholder_hears_it(self, w) -> None:
        out = w.known().photo("771204", words="queen bridge")
        assert "771204" in out.text and "482913" in out.text and "what happened" in out.text
        assert len(w.told) == 1 and "another number" in w.told[0] and "Nothing happens" in w.told[0] and "771204" not in w.told[0]
        said = w.press(out, "I needed the key")
        assert "nothing happens because of it" in said and "771204" in said and w.told[1].endswith("the wearer needed the key.")
        w.seal.start(NOW)
        assert "same seal: 771204" in w.photo("771204", words="eagle butter")

    def test_one_digit_off_is_read_again_first(self, w) -> None:
        w.known()
        assert "not sure about one digit" in w.photo("482918", words="queen bridge") and w.told == []
        assert "same seal" in w.photo("482913", words="queen bridge") and w.told == []

    def test_one_digit_off_twice_is_another_number(self, w) -> None:
        w.known().photo("482918", words="queen bridge")
        assert "what happened" in w.photo("482918", words="queen bridge").text and len(w.told) == 1

    def test_no_seal_in_the_photo(self, w) -> None:
        w.seal.start(NOW)
        assert "don't see a numbered seal" in w.photo("", there=False) and w.told == []                   # the first one: nothing to compare with
        w.press(w.photo(), "Yes")
        w.seal.start(NOW)
        out = w.photo("", there=False, words="queen bridge")
        assert "what happened" in out.text and len(w.told) == 1
        assert "new seal is on" in w.press(out, "The seal broke")
        w.seal.start(NOW)
        assert "Is that right?" in w.photo("555000", words="eagle butter").text                           # starts over with the next seal

    def test_a_seal_that_looks_open(self, w) -> None:
        out = w.known().photo(words="queen bridge", loop="open")
        assert "looks open to me" in out.text and "misjudged" in w.press(out, "It's closed") and "they say it's closed" in w.told[1]

    def test_what_cannot_be_read(self, w) -> None:
        w.known()
        assert "can't read its whole number" in w.photo("4", words="queen bridge") and w.seal.is_open(NOW)
        w.seal._read = lambda _i: 1 / 0
        assert "few minutes" in w.seal.handle((PNG,), NOW)
        w.seal._read = lambda _i: "[]"
        assert "few minutes" in w.seal.handle((PNG,), NOW) and w.told == []

    def test_a_closed_question(self, w) -> None:
        assert "closed" in w.seal.press(row_id="x", action="seal_key", now=NOW)
        out = w.known().photo("771204", words="queen bridge")
        assert w.press(out, "The seal broke") and "question is closed" in w.press(out, "The seal broke")

    def test_telling_the_keyholder_can_fail(self, w) -> None:
        w.seal._tell = lambda key, text: 1 / 0
        assert "what happened" in w.known().photo("771204", words="queen bridge").text


class TestDownload:
    URL = "https://cdn.chaster.app/files/x.png"

    def answer(self, data=PNG, status=200):
        r = MagicMock(status_code=status)
        r.iter_content.return_value = [data]
        r.__enter__.return_value = r
        return r

    def test_the_token_goes_to_the_api_host_only(self) -> None:
        with patch("requests.get", return_value=self.answer()) as get:
            assert ChasterConversationClient().download_picture(access_token="tok", url=self.URL) == PNG
            assert "Authorization" not in get.call_args.kwargs["headers"] and get.call_args.kwargs["allow_redirects"] is False
            ChasterConversationClient().download_picture(access_token="tok", url="https://api.chaster.app/files/x")
            assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer tok"

    @pytest.mark.parametrize("url", ["http://cdn.chaster.app/x", "https://chaster.app.example.com/x", "https://example.com/x", "https://127.0.0.1/x", "file:///x", "", None])
    def test_other_hosts_are_never_opened(self, url) -> None:
        with patch("requests.get") as get, pytest.raises(ChasterLockApiError):
            ChasterConversationClient().download_picture(access_token="tok", url=url)
        get.assert_not_called()

    @pytest.mark.parametrize("data, status", [(PNG, 403), (b"<html>", 200), (PNG + b"x" * MAX_INCOMING_BYTES, 200)], ids=["refused", "no picture", "too large"])
    def test_what_is_refused(self, data, status) -> None:
        with patch("requests.get", return_value=self.answer(data, status)), pytest.raises(ChasterLockApiError):
            ChasterConversationClient().download_picture(access_token="tok", url=self.URL)

    def test_the_addresses_in_a_message(self) -> None:
        assert picture_urls({"attachments": [{"url": "a"}, {"url": ""}, "x", {"url": "b"}, {"url": "c"}]}) == ("a", "b")
        assert picture_urls({}) == () == picture_urls({"attachments": None})


class TestOverChaster:
    """The whole way: a chat message with a picture, through the poll, the download, the reader and back."""

    @pytest.fixture
    def e(self, tmp_path):
        e = E2E(tmp_path)
        e.say("hello")
        for _ in range(12):
            if e.runtime.application_service.onboarding_service.is_complete(e.runtime.application_service.onboarding_service.get_or_create_preferences(e.runtime.wearer_user_id, now=NOW)[0]):
                break
            e.say("1")
        e.files = {}
        e.conv.download_picture = lambda *, access_token, url: e.files[url]
        return e

    def send(self, e, text, *urls) -> str:
        e.n += 1
        before = len(e.conv.sent)
        e.conv.pages[CONV] = [{"_id": f"m{e.n}", "user": ACCOUNT, "message": text, "type": "message", "attachments": [{"url": u} for u in urls],
                               "createdAt": (NOW + timedelta(minutes=e.n)).isoformat().replace("+00:00", "Z")}]
        for m in e.runtime.chat_poller.poll_once():
            run(e.runtime.chat_adapter.handle_incoming_message(m))
        return "\n".join(s[1] for s in e.conv.sent[before:])

    def test_from_the_request_to_the_number(self, e) -> None:
        seal, e.files["u1"] = e.runtime.everyday.seal, PNG
        seal._choose = lambda words: words[0]
        seal._read = lambda image: json.dumps({"seal_visible": image == PNG, "number": "482913", "loop": "closed", "paper_words": "apple bridge"})
        assert "APPLE BRIDGE" in e.say("Can you check my seal?")
        assert "I read the number 482913" in self.send(e, "", "u1")
        assert "Noted: 482913" in e.say("1")

    def test_a_picture_without_a_request_is_answered_and_not_read(self, e) -> None:
        e.files["u1"] = PNG
        e.runtime.everyday.seal._read = lambda _i: pytest.fail("read without a request")
        assert self.send(e, "", "u1") == NOT_MINE
        assert "Write these two words" in self.send(e, "This is the seal on my spare key", "u1")

    def test_a_picture_that_cannot_be_opened(self, e) -> None:
        assert self.send(e, "", "gone") == UNREADABLE_FILE
        with e.runtime.core.transaction() as tx:
            kept = [r["content"] for r in tx.fetch_all("SELECT content FROM conversation_messages WHERE role = 'user' ORDER BY created_at")][-1:]
        assert kept == ["[1 picture]"]

    def test_the_chat_model_is_told_that_it_cannot_see_the_picture(self, e) -> None:
        e.files["u1"], asked = PNG, []
        engine = e.runtime.application_service._conversation_engine
        real = engine.generate_response
        engine.generate_response = lambda **kw: (asked.append(kw), real(**kw))[1]
        self.send(e, "Look at the cake I baked", "u1")
        assert "You cannot see it" in asked[0]["extra_system_context"]
        e.say("It was chocolate")
        assert "You cannot see it" not in (asked[1].get("extra_system_context") or "")

    def test_it_is_told_once_to_who_joined_before(self, e) -> None:
        from types import SimpleNamespace
        from system.seal_check import ABOUT_SEAL, SEAL_CHECK_SINCE
        from system.tenant_factory import TenantFactory

        def told():
            with e.runtime.core.transaction() as tx:
                return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE dedupe_key = 'settings:seal_check:once'")]

        before, after = SimpleNamespace(accepted_at=SEAL_CHECK_SINCE - timedelta(hours=1)), SimpleNamespace(accepted_at=SEAL_CHECK_SINCE)
        tell, later = (lambda tenant, at: TenantFactory._tell_seal_check(e.runtime.core, e.runtime.wearer_user_id, tenant, at)), SEAL_CHECK_SINCE + timedelta(hours=2)
        tell(after, later), tell(before, SEAL_CHECK_SINCE - timedelta(minutes=1))
        assert told() == []
        tell(before, later), tell(before, later + timedelta(days=1))
        assert told() == [ABOUT_SEAL]
