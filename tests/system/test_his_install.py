"""Owner, 2026-12-05 ("fully capable of either hosting another wearer or be hosted on another pc"): the one-offs about HIS days, timetable
and locks run on his own install only (system/his_install.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from system.his_install import HIS_OWNER_USER_ID, is_his_install

ROOT = Path(__file__).parent.parent.parent


def test_only_his_owner_id_is_his_install() -> None:
    assert is_his_install(HIS_OWNER_USER_ID) and is_his_install(f" {HIS_OWNER_USER_ID} ")
    assert not is_his_install(None) and not is_his_install("") and not is_his_install("3c5e8a1e-0000-4000-8000-000000000000")


@pytest.mark.parametrize("call", ["schedule.seed(", "schedule.seed_quiet(", "release_task.zero_time_from =", "correct_as_paused([_d(2026",
                                  "offer_tonight_once(detectors", "correct_28_nov(obedience"])
def test_each_one_off_is_behind_the_gate(call) -> None:
    lines = (ROOT / "bot" / "discord_bot.py").read_text(encoding="utf-8").splitlines()
    at = [i for i, line in enumerate(lines) if call in line]
    assert len(at) == 1, call
    assert any("_his" in line for line in lines[max(0, at[0] - 6):at[0] + 1]), f"{call} runs on every install"
