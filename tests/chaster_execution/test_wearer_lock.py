"""D163: another wearer's paired lock is set up for them: only the keyholder gives tasks and, without photos (D162), no verification pictures and no
community vote. Every other guarantee of the guard is tested in test_extension_guard.py. No network."""

from __future__ import annotations

from dataclasses import replace

from chaster.extension_plan import WEARER_TASK_SETTINGS, plan_wearer_lock
from tests.chaster_execution.test_extension_guard import NOW, OPENING, Reader, World, _config, _ext

TASKS = {"tasks": [], "allowWearerToConfigureTasks": True, "preventWearerFromAssigningTasks": False, "allowWearerToEditTasks": False,
         "allowWearerToChooseTasks": False, "voteEnabled": False, "peerVerification": {"enabled": True, "punishments": [], "maxVotes": 10}}
PICTURES = _ext("verification-picture", {"visibility": "keyholder", "peerVerification": {"enabled": True}}, mode="unlimited", regularity=86400.0)


def lock():
    return replace(_config(penalty=0), extensions=(_ext("temporary-opening", {**OPENING, "penaltyTime": 0}), PICTURES, _ext("tasks", TASKS, regularity=60.0)))


def sent(plan) -> dict:
    return {e["slug"]: e["config"] for e in plan.body["extensions"]}


def test_without_photos_nothing_is_shown_to_anybody() -> None:
    plan = plan_wearer_lock(lock(), photos=False)
    out = sent(plan)
    assert list(out) == ["temporary-opening", "tasks"] and out["temporary-opening"] == {**OPENING, "penaltyTime": 0}
    assert out["tasks"] == {**TASKS, **WEARER_TASK_SETTINGS, "peerVerification": {"enabled": False, "punishments": [], "maxVotes": 10}}


def test_with_photos_only_the_tasks_are_the_keyholders() -> None:
    out = sent(plan_wearer_lock(lock(), photos=True))
    assert list(out) == ["temporary-opening", "verification-picture", "tasks"] and out["tasks"] == {**TASKS, **WEARER_TASK_SETTINGS}


def test_it_is_applied_once_and_told_after_a_fresh_read(tmp_path) -> None:
    after = replace(lock(), extensions=(lock().extensions[0], _ext("tasks", sent(plan_wearer_lock(lock(), photos=False))["tasks"], regularity=60.0)))
    w = World(tmp_path, Reader(lock(), after))
    w.guard._wearer_photos = lambda: False
    assert not w.guard.has_corrected(lock().lock_id)
    assert w.guard.run(NOW) == [] and w.guard.has_corrected(lock().lock_id) and [a["outcome"] for a in w.audit()] == ["applied"] and len(w.transport.calls) == 1
    assert [k.split(":")[0] for k in w.notices] == ["applied"]
    assert w.guard.run(NOW) == [] and len(w.transport.calls) == 1                         # nothing left to change


def test_their_halt_holds_it(tmp_path) -> None:
    w = World(tmp_path, Reader(lock()), halted=True)
    w.guard._wearer_photos = lambda: False
    w.guard.run(NOW)
    assert w.transport.calls == [] and [a["outcome"] for a in w.audit()] == ["halted"]
