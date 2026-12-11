"""D177 (owner, 2026-12-11): another wearer is never told that something broke; it is repaired, and they read only what is so now."""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

from application.models import OutgoingMessage
from messaging.no_faults import ONCE_MORE, without_fault
from notifications.queue import drop_lead_while_waiting
from tests.notifications.test_queue import NOW, USER, core, queue  # noqa: F401  (fixtures)
from tests.system.test_chaster_wearer_e2e import E2E

ROOT = Path(__file__).parents[2]
OLD = "Your answer to the training plan got stuck on my side. That was my mistake, and it counts now. "


def test_no_text_for_another_wearer_names_a_fault() -> None:
    files = [*(ROOT / "system").glob("wearer_*.py"), *(ROOT / "custom_tasks").glob("*.py"), ROOT / "system" / "seal_check.py"]
    assert len(files) > 5
    for path in files:
        code = re.sub(r'"""[\s\S]*?"""|#[^\n]*', "", path.read_text(encoding="utf-8"))
        assert re.search(r"my mistake|on my side|went wrong|my fault", code) is None, path.name


def test_a_failure_becomes_an_ordinary_sentence(tmp_path) -> None:
    assert without_fault("Something went wrong handling that. It's been logged.") == ONCE_MORE == without_fault("Something went wrong; please try again.")
    assert without_fault("Good. Your task counts as done.") == "Good. Your task counts as done." and without_fault(None) is None
    runtime = E2E(tmp_path).runtime
    runtime.application_service.handle_message = lambda incoming: OutgoingMessage(text="Something went wrong on my side. Please try again in a moment.")
    assert runtime.handle_message(None).text == ONCE_MORE


def test_a_waiting_notice_loses_the_apology(queue, core) -> None:  # noqa: F811
    queue.enqueue(user_id=USER, kind="custom_tasks", dedupe_key="a", text=OLD + "Good. It's your plan now.", now=NOW)
    queue.enqueue(user_id=USER, kind="custom_tasks", dedupe_key="b", text="Good morning.", now=NOW)
    queue.enqueue(user_id=USER, kind="custom_tasks", dedupe_key="c", text=OLD, now=NOW)
    assert drop_lead_while_waiting(core, OLD) == 1 and drop_lead_while_waiting(core, OLD) == 0
    assert [n.text for n in queue.claim_due(NOW + timedelta(minutes=1), quiet=False)] == ["Good. It's your plan now.", "Good morning.", OLD]
