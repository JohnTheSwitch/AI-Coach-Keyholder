"""D157 (live, 2026-12-10): what went wrong for the first invited wearer in their first ten minutes. Their settings and limits, sent in one
message in plain words, were dropped by onboarding; their question about the next step got a deep breath from the model; a day before they
joined was paid; and a `timezone` command over Chaster would never have been answered. No network."""

from __future__ import annotations

import asyncio
import threading
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from kinks.service import KinkProfile
from system.tenant_loops import TenantLoopSupervisor
from system.wearer_locale import WearerLocale, WearerLocaleStore
from system.wearer_settings_text import Setting, asks_how_to_lock, asks_what_next, split_settings, timezone_from_words
from tests.lines.test_lines import NOW, core
from tests.system.test_chaster_wearer_e2e import E2E, e  # noqa: F401
from tests.system.test_tenant_gateway import G

# An invented message of the same shape: never a real wearer's words in this repository.
THEIRS = ("Time zone US pacific.  Public holidays standard Canadian (Christmas, Boxing Day, New Year\u2019s Eve, etc)\n"
          "Kinks love bondage protocol plugs pup edging cosplay\nKinks like chores writing\n"
          "Kinks limit needles tickling cbt")


class TestTheMessageItself:
    def test_every_setting_is_found(self) -> None:
        found, rest = split_settings(THEIRS)
        assert [(s.kind, s.value) for s in found[:2]] == [("timezone", "America/Los_Angeles"), ("holidays", "CA")]
        assert [s.kind for s in found[2:]] == ["kinks"] * 3 and rest == ""

    @pytest.mark.parametrize("text", ["my holidays were great", "I went home. Holidays are over", "timezone is confusing me today",
                                      "My kinks like bondage are deep", "I hate public holidays in the us", "timezone CET", ""])
    def test_ordinary_sentences_stay_messages(self, text) -> None:
        assert split_settings(text) == ([], text)

    def test_the_rest_is_never_swallowed(self) -> None:
        assert split_settings("kinks limit clips. My cage hurts a lot!") == ([Setting("kinks", "kinks limit clips.")], "My cage hurts a lot!")
        assert split_settings("Yes Sir. Timezone: New York")[1] == "Yes Sir."

    @pytest.mark.parametrize("said, zone", [("eastern USA", "America/New_York"), ("EST", "America/New_York"), ("Central Europe", "Europe/Berlin"),
                                            ("US Central", "America/Chicago"), ("new york", "America/New_York"), ("europe/berlin", "Europe/Berlin"),
                                            ("eastern australia", None), ("CET", None), ("UTC+2", None), ("here", None)])
    def test_zones_in_plain_words(self, said, zone) -> None:
        assert timezone_from_words(said) == zone

    def test_the_question_about_the_next_step(self) -> None:
        assert asks_what_next("So what should I do next?  This is new to me") and asks_what_next("what now")
        assert not asks_what_next("what are you doing next week?") and not asks_what_next("next time I'll win")


class TestHowToLock:
    @pytest.mark.parametrize("said", ["I need the password to be able to lock myself", "What is the lock password?", "how do I join your lock"])
    def test_the_question_is_recognised(self, said) -> None:
        assert asks_how_to_lock(said)

    @pytest.mark.parametrize("said", ["the lockbox is closed", "I forgot my password for work", "keep me locked", "I locked myself in"])
    def test_other_talk_is_not(self, said) -> None:
        assert not asks_how_to_lock(said)


class TestOverChasterFromTheFirstMessage:
    def test_everything_is_kept_before_onboarding_is_done(self, e) -> None:  # noqa: F811
        said = e.say(THEIRS)
        rt = e.runtime
        assert "America/Los_Angeles" in said and "CA" in said and "language" not in said.lower()
        assert WearerLocaleStore(rt.core).get() == WearerLocale("America/Los_Angeles", "CA")
        levels = rt.kinks.levels()
        assert {a for a, v in levels.items() if v == "love"} == {"bondage", "protocol", "anal", "pet_play", "edging"}
        assert levels["service"] == levels["writing"] == "like" and levels["cbt"] == "limit"
        assert rt.custom_tasks.limits()["hard"] == "needles tickling"                 # no area: kept in their own words, and said so
        assert "needles tickling" in said and 'don\'t know "cosplay"' in said
        assert "language" in e.say("hi").lower()                                      # onboarding still asks its own questions

    def test_the_rest_of_the_message_is_answered_too(self, e) -> None:  # noqa: F811
        for text in ("hi", "english", "neutral", "alex"):
            e.say(text)
        said = e.say("holidays US\nThank you Sir, good morning")
        assert "public holidays are now: US" in said and said.endswith("a reply")

    def test_the_open_steps_come_after_onboarding_and_on_request_until_they_are_done(self, e) -> None:  # noqa: F811
        for text in ("hi", "english", "neutral"):
            e.say(text)
        done = e.say("alex")
        assert "`timezone eastern USA`" in done and "`holidays US`" in done and "I connect it by myself" in done
        assert "`timezone eastern USA`" in e.say("So what should I do next?")
        e.say(THEIRS)
        left = e.say("what now")
        assert "timezone" not in left and "limits hard" not in left and "I connect it by myself" in left
        e.runtime.application_service.next_steps.open_steps = lambda: []
        assert e.say("what now") == "a reply"

    def test_a_lock_password_question_is_answered_by_code_and_the_keyholder_is_told(self, e) -> None:  # noqa: F811
        for text in ("hi", "english", "neutral", "alex"):
            e.say(text)
        told = []
        e.runtime.application_service.next_steps._tell = lambda key, text: told.append(key.split(":")[0])
        said = e.say("I need the password to be able to lock myself")
        assert "I don't hold any lock password" in said and "I've told them" in said and told == ["lock_how"]
        steps, at = e.runtime.application_service.next_steps, NOW                     # D306: he has written to them himself since
        steps.now, steps.written_by_hand = (lambda: at + timedelta(hours=1)), (lambda: at)
        said = e.say("What is the lock password?")
        assert "look there first" in said and told == ["lock_how"]
        assert "I've told them" in e.say("What is the lock password?") and told == ["lock_how"] * 2

    def test_a_day_before_they_joined_is_not_theirs(self, e) -> None:  # noqa: F811
        daily = e.runtime.wiring.daily
        joined = e.reg.get(e.tenant_id).accepted_at
        assert daily.first_day is not None and daily._pending_days(joined + timedelta(hours=1)) == []
        assert daily._pending_days(joined + timedelta(days=1)) == [daily.first_day]
        daily.first_day = None                                                        # the owner: as before
        assert len(daily._pending_days(joined + timedelta(hours=1))) == 1


class TestOverDiscord:
    def test_several_settings_in_one_dm(self, tmp_path) -> None:
        g = G(tmp_path)
        tenant = g.member()
        said = g.say("2000002", "Time zone: eastern USA\nPublic holidays: US").text
        assert "America/New_York" in said and "US" in said and tenant.id not in g.supervisor.runtimes
        assert WearerLocaleStore(g.w.factory.build(tenant.id).core).get() == WearerLocale("America/New_York", "US")
        assert g.zero_calls == []


class TestKinks:
    def profile(self, tmp_path):
        k = KinkProfile(core(tmp_path), user_id="u")
        kept = []
        k.keep_limit = lambda words, now: kept.append(words) or True
        return k, kept

    def test_the_questionnaires_own_example_works_in_one_message(self, tmp_path) -> None:
        k, kept = self.profile(tmp_path)
        said = k.command("u", "`kinks love bondage discipline`\n`kinks like protocol service`\n`kinks maybe impact`\n`kinks limit feminization cbt`", NOW)
        assert said.startswith("Done.") and kept == []
        assert k.levels() == {"bondage": "love", "discipline": "love", "protocol": "like", "service": "like", "impact": "maybe",
                              "feminization": "limit", "cbt": "limit"}

    def test_a_limit_that_could_not_be_kept_is_never_called_kept(self, tmp_path) -> None:
        k, _kept = self.profile(tmp_path)
        k.keep_limit = lambda words, now: False
        said = k.command("u", "kinks limit needles", NOW)
        assert "Kept" not in said and "I don't know" in said

    def test_hard_limits_are_added_never_replaced_or_cut(self, tmp_path) -> None:
        from custom_tasks.service import CustomTasks
        c = CustomTasks(core(tmp_path), user_id="u")
        assert c.add_hard_limit("needles", NOW) and c.add_hard_limit("tickling", NOW) and c.add_hard_limit("needles", NOW)
        assert c.limits()["hard"] == "needles, tickling"
        assert not c.add_hard_limit("x" * 600, NOW) and c.limits()["hard"] == "needles, tickling"


class TestAStopFromTheirOwnMessage:
    """A real supervisor loop: the first message asks to stop the runtime (a new time zone), from the worker thread as over Chaster."""

    def test_the_answer_and_the_later_messages_of_that_poll_are_not_lost(self) -> None:
        answered, built, polls = [], [], []

        class Registry:
            managed = True

            def managed_tenants(self):
                return [SimpleNamespace(id="t", is_tenant_zero=False)]

            def is_managed(self, _i):
                return self.managed

        async def scenario(leaves: bool):
            answered.clear(), built.clear(), polls.clear()
            registry, loop, ready = Registry(), asyncio.get_running_loop(), threading.Event()

            def build(tenant_id):
                first = not built

                class Adapter:
                    async def handle_incoming_message(self, message):
                        def turn():
                            if message == "timezone":
                                if leaves:
                                    registry.managed = False
                                asyncio.run_coroutine_threadsafe(supervisor.stop_tenant("t"), loop).result(timeout=5)
                            return message
                        answered.append(await asyncio.to_thread(turn))

                def poll_once():
                    polls.append(first)
                    if not first:
                        ready.set()
                    return ["timezone", "holidays"] if first and len(polls) == 1 else []

                runtime = SimpleNamespace(tenant_id=tenant_id, cycle=lambda: None, notifications=None, clock=None, chat_adapter=Adapter(),
                                          chat_poller=SimpleNamespace(poll_once=poll_once))
                built.append(runtime)
                return runtime

            supervisor = TenantLoopSupervisor(registry=registry, factory=SimpleNamespace(build=build), interval_seconds=0.05, reconcile_seconds=0.05)
            task = asyncio.create_task(supervisor.run())
            for _ in range(100):
                await asyncio.sleep(0.02)
                if ready.is_set() or (leaves and answered and not supervisor._ending):
                    break
            assert not supervisor._ending and not supervisor._answering
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        asyncio.run(scenario(False))
        assert answered == ["timezone", "holidays"] and len(built) == 2                # answered, then rebuilt with the new zone
        assert polls.count(True) == 1                                                  # the old loop never polled again
        asyncio.run(scenario(True))
        assert answered == ["timezone"] and len(built) == 1                            # they left: the answer still goes out, nothing after it


class TestSettingsDroppedBefore:
    """The message was sent while the older version ran: the next start saves it from their own stored messages, once, and tells them."""

    def stored(self, e, text):  # noqa: F811
        from database.database import Database
        from messaging.chaster_log import log_chaster_exchange
        log_chaster_exchange(Database(e.runtime.db_path, core=e.runtime.core), now=e.w.clock.now() - timedelta(minutes=30), text=text,
                             reply="What language would you like to use?", conversation_id=None, message_id="m0")

    def notices(self, e):  # noqa: F811
        with e.runtime.core.transaction() as tx:
            return [r["text"] for r in tx.fetch_all("SELECT text FROM notifications WHERE kind = 'settings'")]

    def test_they_are_saved_and_told_once(self, e) -> None:  # noqa: F811
        self.stored(e, THEIRS)
        runtime = e.supervisor._factory.build(e.tenant_id)
        assert WearerLocaleStore(runtime.core).get() == WearerLocale("America/Los_Angeles", "CA")
        assert runtime.kinks.levels()["cbt"] == "limit" and runtime.custom_tasks.limits()["hard"] == "needles tickling"
        [text] = self.notices(e)
        assert "Your settings are saved" in text and "America/Los_Angeles" in text and "needles tickling" in text and "I connect it by myself" in text
        assert "`timezone eastern USA`" not in text                                  # what is saved is no open step
        runtime.kinks.command(runtime.wearer_user_id, "kinks limit bondage", e.w.clock.now())
        again = e.supervisor._factory.build(e.tenant_id)
        assert again.kinks.levels()["bondage"] == "limit" and len(self.notices(e)) == 1     # never replayed over a newer choice

    def test_nothing_to_recover_says_nothing(self, e) -> None:  # noqa: F811
        self.stored(e, "my holidays were great")
        e.supervisor._factory.build(e.tenant_id)
        assert self.notices(e) == []
