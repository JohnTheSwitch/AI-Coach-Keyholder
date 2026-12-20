"""D152 (owner, 2026-12-09: "I want the system to be highly adaptable to different people's kinks"; chose "Kink profile + catalogue")."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from obedience.service import without_photo
from kinks.catalogue import AREAS, BY_KEY, CATALOGUE, GROUPS
from kinks.service import ASK_TEXT, KinkProfile, get_kink_profile
from obedience.service import GEAR, ROLE
from tests.obedience.test_obedience import U, World

NOW = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2]


def profile(w, owned=frozenset({"straps", "collar", "clothespins", "wand"})):
    return KinkProfile(w.core, user_id=U, owned=lambda: owned)


def test_they_rate_areas_and_only_love_and_like_give_tasks(tmp_path) -> None:
    w = World(tmp_path)
    k = profile(w)
    assert "You haven't rated any kink areas yet." in k.command(U, "kinks", NOW)
    assert k.command("someone-else", "kinks love bondage", NOW) is None
    assert k.command(U, "kinks love bondage discipline", NOW).startswith("Done.")
    assert k.command(U, "kinks like pet play, protocol", NOW).startswith("Done.")
    assert k.command(U, "kinks maybe impact clips", NOW).startswith("Done.")
    assert k.command(U, "kinks limit feminization", NOW).startswith("Done.")
    assert get_kink_profile(w.core, U) == {"bondage": "love", "discipline": "love", "pet_play": "like", "protocol": "like", "impact": "maybe",
                                           "clips": "maybe", "feminization": "limit"}
    areas = {t.area for t in k.fitting()}
    assert areas <= {"bondage", "discipline", "pet_play", "protocol"} and {"bondage", "discipline"} <= areas
    assert "I don't know" in k.command(U, "kinks love tickling", NOW)
    assert k.command(U, "kinks limit bondage", NOW).startswith("Done.")                    # consent first: at once
    assert not any(t.area == "bondage" for t in k.fitting())


def test_gear_groups_and_rejections(tmp_path) -> None:
    w = World(tmp_path)
    k = profile(w, owned=frozenset())
    k.command(U, "kinks love bondage collar", NOW)
    assert not any(t.needs for t in k.fitting())                                           # no gear: only tasks that need none
    k = profile(w, owned=frozenset({"handcuffs"}))
    task = next(t for t in k.fitting() if t.area == "bondage")
    assert k.gear_for(task, frozenset({"handcuffs"})) == frozenset({"handcuffs"})
    number = CATALOGUE.index(task) + 1
    assert k.command(U, f"kink reject {number}", NOW).startswith("Done")
    assert task.key not in {t.key for t in k.fitting()} and f"Rejected: {number}" in k.command(U, "kink tasks", NOW)
    assert k.command(U, f"kink allow {number}", NOW).startswith("Done") and task.key in {t.key for t in k.fitting()}
    assert "There's no task" in k.command(U, "kink reject 999", NOW)


def test_the_questionnaire_is_asked_once_while_empty(tmp_path) -> None:
    w = World(tmp_path)
    k = profile(w)
    assert k.ask_tick(NOW) is True and k.ask_tick(NOW) is False
    with w.core.transaction() as tx:
        assert tx.fetch_one("SELECT COUNT(*) AS n FROM notifications WHERE kind = 'kinks'")["n"] == 1
    k.command(U, "kinks like service", NOW)
    assert k.ask_tick(NOW) is False
    assert all(words in ASK_TEXT for words, _a in AREAS.values())


def test_the_daily_task_comes_from_their_profile(tmp_path) -> None:
    from custom_tasks.service import CustomTasks
    w = World(tmp_path)
    w.tasks.custom = CustomTasks(w.core, user_id=U)
    w.tasks.default_owned = frozenset({"straps"})
    w.tasks.kinks = profile(w, owned=frozenset({"straps"}))
    assert w.tasks._pick_custom(date(2026, 12, 9), "alone", frozenset({"straps"})).key == "custom:fallback"     # nothing rated yet
    w.tasks.kinks.command(U, "kinks love bondage", NOW)
    picked = w.tasks._pick_custom(date(2026, 12, 9), "alone", frozenset({"straps"}))
    assert picked.key.startswith("kink:bondage:") and picked.kind == "erotic" and picked.needs <= frozenset({"straps"})
    assert w.tasks._pick_custom(date(2026, 12, 9), "discreet", frozenset({"straps"})).key == "custom:fallback"   # alone only


class TestTheCatalogueKeepsTheRules:
    def test_every_task_is_private_shows_no_face_and_says_what_the_photo_shows(self) -> None:
        assert len(BY_KEY) == len(CATALOGUE)
        for t in CATALOGUE:
            assert t.area in AREAS and t.modes == frozenset({"alone"}) and "Photo:" in t.text, t.key
            assert t.needs <= set(GROUPS), t.key
            low = t.text.lower()
            for word in ("public", "outside", "outdoors", "your face", "post ", "share", "breath", "choke", "alcohol", "hold your pee",
                         "overnight", "all day"):
                assert word not in low, (t.key, word)

    def test_bondage_is_always_escapable_and_clips_are_short(self) -> None:
        for t in CATALOGUE:
            low = t.text.lower()
            if t.area == "bondage":
                assert "reach" in low or "in your hand" in low, t.key
            if t.area == "clips":
                assert "never longer" in low and "3 minutes" in low, t.key
            if t.area in ("impact", "cbt"):
                assert "no marks" in low, t.key
            if "naked" in low or "underwear" in low:                                        # D163: nobody sees them, on purpose or by accident
                assert "curtains closed" in low or "mirror" in low or "collar" in low, t.key
                assert "your folded clothes" in low or not any(w in low.split("photo:")[1] for w in ("naked", "body", "chest")), t.key
            if t.area == "oral":
                assert "nose free" in low or "before you gag" in low, t.key
                assert "hold it yourself" in low, t.key
            if "plug in" in low or t.area == "anal":
                assert "lube" in low, t.key
            assert len(without_photo(t.text)) <= 200, t.key                                # Chaster's limit for a task

    def test_a_combination_needs_every_area(self, tmp_path) -> None:
        k = profile(World(tmp_path), owned=frozenset({"collar", "butt_plug", "treadmill"}))
        k.command(U, "kinks love nudity exercise", NOW)
        keys = {t.key for t in k.fitting()}
        assert {"kink:nudity:1", "kink:exercise:8", "kink:exercise:3", "kink:exercise:10"} <= keys
        assert "kink:nudity:2" not in keys and "kink:exercise:9" not in keys                # the collar and the plug are not rated
        k.command(U, "kinks like collar", NOW)
        assert "kink:nudity:2" in {t.key for t in k.fitting()}
        assert k.weight(BY_KEY["kink:exercise:8"]) == 4 and k.weight(BY_KEY["kink:nudity:2"]) == 3 and k.weight(BY_KEY["kink:collar:1"]) == 1

    def test_what_they_love_and_have_no_gear_for(self, tmp_path) -> None:
        k = profile(World(tmp_path), owned=frozenset())
        k.command(U, "kinks love clips nudity", NOW)
        assert k.wanting_gear() == {"clips": ["clothespins", "clamps"]}

    def test_an_old_line_is_read_again_only_for_new_areas(self, tmp_path) -> None:
        k = profile(World(tmp_path))
        k.command(U, "kinks limit collar", NOW)
        assert k.rate_new("Kinks love collars exhibitionism\nKinks like deepthroating", NOW) == ["nudity", "gagging"]
        assert k.levels() == {"collar": "limit", "nudity": "love", "gagging": "like"}

    def test_it_names_no_owners_gear(self) -> None:
        brands = ("bijou", "satisfyer", "diver", "gildo", "rimfire", "realrock", "lovetoy", "airpods", "hidden desire", "crushious")
        for t in CATALOGUE:
            assert not any(b in t.text.lower() for b in brands), t.key

    def test_groups_name_real_gear(self) -> None:
        for group, pieces in GROUPS.items():
            assert pieces <= set(GEAR) and all(p in ROLE for p in pieces), group


def test_the_wiring() -> None:
    factory = (ROOT / "system" / "tenant_factory.py").read_text(encoding="utf-8")
    assert "obedience.kinks = runtime.kinks" in factory and '("kink questionnaire", kinks.ask_tick)' in factory
    assert 'runtime.features.unavailable["erotic_tasks"] = erotic_not_yet' in factory


def test_handcuffs_never_go_on_ankles() -> None:
    """D165: a wearer with only handcuffs got "Cuff your ankles"."""
    from kinks.catalogue import CATALOGUE, GROUPS
    for task in CATALOGUE:
        if "ankles" in task.text and "cuff" in task.text.lower():
            assert "ankle_straps" in task.needs, task.key
    assert "handcuffs" not in GROUPS["ankle_straps"] and "handcuffs" in GROUPS["restraint"]
