"""Owner, 2026-11-30 ("Why isn't there another accessory to it (especially the alone version). Like handcuffs"; "Only in prostate")."""

from __future__ import annotations

from datetime import date


def test_prostate_training_gets_one_safe_add_on(tmp_path) -> None:
    from tests.obedience.test_obedience import World
    w = World(tmp_path)
    seen = set()
    for seed in range(40):
        import random
        w.tasks._rng = random.Random(seed)
        task = w.tasks.track_task(date(2026, 12, 1), owned=frozenset({"deep_diver", "leather_cuffs", "blindfold", "collar", "toy_cuffs"}))
        if task is None or not task.key.startswith("track:prostate"):
            continue
        assert "AirPods" not in task.text
        if "behind your back" in task.text:
            seen.add("back")
        if "cuffs" in task.text:
            seen.add("cuffs")
            assert "unbuckle at once" in task.dm_note
        elif "blindfolded" in task.text:
            seen.add("blind")
        elif "collar" in task.text:
            seen.add("collar")
    assert {"cuffs", "back"} <= seen
