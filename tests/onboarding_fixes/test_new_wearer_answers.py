"""Live, 2026-12-20 (a new wearer): "europe" for the time zone, "Limitis hard are Public", "gagging, nipple play", "disciplin", "Deutsch"."""

from __future__ import annotations

from kinks.service import _areas_from
from system.wearer_settings_text import bare_timezone, split_settings


def test_a_bare_place_names_the_zone_and_europe_follows_the_holiday_country() -> None:
    assert bare_timezone("europe", "DE") == "Europe/Berlin" and bare_timezone("Europe", None) is None
    assert bare_timezone("berlin", None) == "Europe/Berlin" and bare_timezone("Victoria", None) is None
    assert bare_timezone("thats nice", "DE") is None and bare_timezone("it was a good day but i wont make it", "DE") is None


def test_a_typo_in_limits_still_saves_the_limit() -> None:
    found, rest = split_settings("Limitis hard are Public")
    assert [(f.kind, f.value) for f in found] == [("limits", "limits hard Public")] and rest == ""


def test_kink_items_are_matched_whole_and_unknown_ones_named_as_written() -> None:
    assert _areas_from("bondage, gagging, nipple play, anal play, Clips, fire") == (["bondage", "gagging", "clips", "anal"], ["fire"])
    assert _areas_from("humiliation, disciplin")[0] == ["humiliation", "discipline"]


def test_another_language_goes_on_in_english(tmp_path) -> None:
    from datetime import datetime, timezone
    from application.onboarding_service import OnboardingService
    from infrastructure.database import Database as CoreDatabase
    from tests.migrated import apply_all_migrations
    core = CoreDatabase(tmp_path / "o.db")
    apply_all_migrations(core)
    now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
    with core.transaction() as tx:
        tx.execute("INSERT INTO user_accounts (id, created_at, last_seen_at) VALUES ('u1', ?, ?)", (now.isoformat(), now.isoformat()))
    svc = OnboardingService(core.db_path, core=core)
    prefs, _ = svc.get_or_create_preferences("u1", now=now)
    out = svc.process_message(prefs, "Deutsch", now=now)
    assert out.reply.text.startswith("I only speak English for now") and "voice" in out.reply.text


def test_a_dropped_bare_answer_is_recovered_when_the_runtime_is_built(tmp_path) -> None:
    from datetime import datetime, timedelta, timezone
    from infrastructure.database import Database as CoreDatabase
    from system.wearer_locale import WearerLocaleStore
    from system.wearer_settings import recover_dropped
    from tests.migrated import apply_all_migrations
    core = CoreDatabase(tmp_path / "r.db")
    apply_all_migrations(core)
    now = datetime(2026, 12, 20, 17, tzinfo=timezone.utc)
    WearerLocaleStore(core).set_holiday_country("DE", now=now - timedelta(hours=4))
    with core.transaction() as tx:
        for n, text in enumerate(("Holidays DE", "europe", "thats nice")):
            tx.execute("INSERT INTO conversation_messages (id, created_at, role, content) VALUES (?, ?, 'user', ?)",
                       (f"m{n}", (now - timedelta(hours=3 - n)).isoformat(), text))
    said = recover_dropped(core, "w1", now)
    assert WearerLocaleStore(core).get().timezone == "Europe/Berlin" and "Europe/Berlin" in said
    assert recover_dropped(core, "w1", now + timedelta(minutes=1)) is None


def test_an_earlier_kinks_line_fills_a_new_area(tmp_path) -> None:
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from infrastructure.database import Database as CoreDatabase
    from kinks.service import KinkProfile
    from system.tenant_factory import TenantFactory
    from tests.migrated import apply_all_migrations
    core = CoreDatabase(tmp_path / "k.db")
    apply_all_migrations(core)
    now = datetime(2026, 12, 20, 17, tzinfo=timezone.utc)
    kinks = KinkProfile(core, user_id="w1")
    kinks.rate({"bondage": "love", "chastity": "love"}, now)
    db = SimpleNamespace(get_user_messages_between=lambda a, b: [(now, "Kinks Love bondage, gagging, nipple play, Chastity")])
    runtime = SimpleNamespace(kinks=kinks, wearer_user_id="w1")
    TenantFactory._new_kink_areas(runtime, core, db, SimpleNamespace(accepted_at=now - timedelta(hours=5)), now)
    assert kinks.levels()["gagging"] == "love" and kinks.levels()["clips"] == "love" and kinks.levels()["bondage"] == "love"
    with core.transaction() as tx:
        [text] = [r["text"] for r in tx.fetch_all("SELECT text FROM notifications")]
    assert "gagging (love)" in text


def test_a_numbered_answer_saves_the_limit_and_leaves_the_next_item() -> None:
    found, rest = split_settings("1. Limits hard rooftops\n2. Rope, cuffs, a blindfold")
    assert [(f.kind, f.value) for f in found] == [("limits", "limits hard rooftops")] and rest == "Rope, cuffs, a blindfold"
    found, _ = split_settings("limits hard no marks\nnothing in public")
    assert found[0].value == "limits hard no marks\nnothing in public"


def test_dropped_hard_limits_are_recovered_even_when_kinks_were_saved(tmp_path) -> None:
    from datetime import datetime, timedelta, timezone
    from custom_tasks.service import CustomTasks
    from infrastructure.database import Database as CoreDatabase
    from system.wearer_locale import WearerLocaleStore
    from system.wearer_settings import recover_dropped
    from tests.migrated import apply_all_migrations
    core = CoreDatabase(tmp_path / "h.db")
    apply_all_migrations(core)
    now = datetime(2026, 12, 20, 19, tzinfo=timezone.utc)
    WearerLocaleStore(core).set_timezone("Europe/Berlin", now=now - timedelta(hours=5))
    with core.transaction() as tx:
        for n, text in enumerate(("Limitz hard are rooftops", "how are you", "1. Limits hard the office\n2. Rope, cuffs")):
            tx.execute("INSERT INTO conversation_messages (id, created_at, role, content) VALUES (?, ?, 'user', ?)",
                       (f"m{n}", (now - timedelta(hours=3 - n)).isoformat(), text))
    said = recover_dropped(core, "w1", now)
    hard = CustomTasks(core, user_id="w1").limits()["hard"]
    assert "rooftops" in hard and "the office" in hard and "Rope" not in hard
    assert "rooftops" in said and "the office" in said
    assert recover_dropped(core, "w1", now + timedelta(minutes=1)) is None


def test_a_lost_yes_is_found() -> None:
    from system.wearer_everyday import Everyday
    day = Everyday.__new__(Everyday)
    msgs = [(None, "user", "will you give me tasks?"), (None, "assistant", "Do you want your erotic tasks to start?"),
            (None, "user", "what other tasks are there"), (None, "assistant", "There aren't any right now."), (None, "user", "yes i am ready")]
    assert day.lost_yes(msgs) == "TASKS_ON"
    assert day.lost_yes(msgs[:3] + [(None, "user", "no thanks")]) is None
    assert day.lost_yes([(None, "user", "yes")]) is None


def test_a_typed_ye_is_a_yes() -> None:
    from system.wearer_everyday import _NO, _YES, Everyday
    for said in ("ye", "Yea", "yup", "ya sure"):
        assert _YES.fullmatch(" ".join(said.lower().split())) is not None
    assert _YES.fullmatch("yesterday") is None and _NO.fullmatch("ye") is None
    day = Everyday.__new__(Everyday)
    msgs = [(None, "assistant", "Do you want your erotic tasks to start?"), (None, "user", "ye")]
    assert day.lost_yes(msgs) == "TASKS_ON"


def test_a_lost_yes_is_applied_not_asked_again() -> None:
    """Owner, 2026-12-21: "don't message him for confirmation again; he already agreed"."""
    from system.wearer_everyday import Everyday
    day, switched = Everyday.__new__(Everyday), []
    day._on = lambda feature: bool(switched)
    day.set_tasks = lambda on, at: switched.append(on)
    day._why_no_tasks = lambda: None
    day.photos = lambda: True
    day._when_they_come = lambda now: "It comes while you're alone."
    said = day.apply_lost("TASKS_ON", None)
    assert switched == [True] and said.startswith("Your erotic tasks are on now, as you said") and "`erotic tasks off`" in said and "?" not in said
    assert day.apply_lost("TASKS_ON", None) is None                               # on already: nothing to do
