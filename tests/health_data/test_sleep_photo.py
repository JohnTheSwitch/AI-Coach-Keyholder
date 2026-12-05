"""Owner, 2026-12-03: the morning Sleep Score screenshot, read by a vision model; code decides what counts."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from health_data.service import HealthData, get_sleep_score
from health_data.sleep_photo import SleepPhoto, duration_hours, label_date
from tests.notifications.test_queue import core  # noqa: F401  (fixture)

PRAGUE = timezone(timedelta(hours=1))
NOW = datetime(2026, 12, 3, 6, 30, tzinfo=timezone.utc)       # 07:30 in Prague


def _today(dt: datetime) -> date:
    return dt.astimezone(PRAGUE).date()


def _photo(core, reading, *, active=True):  # noqa: F811
    health = HealthData(core, user_id="u", local_date=_today)
    read = (lambda _img: json.dumps(reading)) if not callable(reading) else reading
    return SleepPhoto(core, health, read=read, today=_today, active=lambda: active), health


@pytest.mark.parametrize("label, expected", [
    ("Wed 3. 12.", date(2026, 12, 3)), ("3.12.2026", date(2026, 12, 3)), ("Dec 3", date(2026, 12, 3)), ("3 December", date(2026, 12, 3)),
    ("07:02", None), (None, None), ("", None),
])
def test_dates_as_apple_writes_them(label, expected) -> None:
    assert label_date(label, date(2026, 12, 3)) == expected


def test_a_december_label_read_in_january_is_last_year() -> None:
    assert label_date("Wed 31. 12.", date(2027, 1, 1)) == date(2026, 12, 31)


def test_durations() -> None:
    assert duration_hours("6h 41m") == 6.68 and duration_hours("6hr 44min") == 6.73 and duration_hours("7h") == 7.0 and duration_hours("x") is None


def test_todays_dated_page_counts_once(core) -> None:  # noqa: F811
    photo, health = _photo(core, {"is_sleep_score": True, "date_label": "Thu 3. 12.", "score": 76, "duration": "6hr 44min"})
    reply = photo.handle("u", (b"png",), NOW)
    assert "76 (OK)" in reply and "+0.04" in reply
    assert get_sleep_score(core, "u", "2026-12-03", lambda d: d.astimezone(PRAGUE)) == 76 and health.get_sleep_hours(date(2026, 12, 3)) == 6.73
    assert photo.handle("u", (b"png",), NOW) == "I already have last night's Sleep Score."


@pytest.mark.parametrize("reading, says", [
    ({"is_sleep_score": True, "date_label": None, "score": 76, "duration": None}, "no date"),            # the summary page
    ({"is_sleep_score": True, "date_label": "Wed 2. 12.", "score": 80, "duration": None}, "Only last night's counts"),
    ({"is_sleep_score": True, "date_label": "Thu 3. 12.", "score": 140, "duration": None}, "can't read the number"),
])
def test_what_does_not_count_says_why_and_stores_nothing(core, reading, says) -> None:  # noqa: F811
    photo, health = _photo(core, reading)
    assert says in photo.handle("u", (b"png",), NOW)
    assert health.get_apple_score(date(2026, 12, 3)) is None


def test_other_pictures_and_other_users_go_on_as_usual(core) -> None:  # noqa: F811
    photo, _h = _photo(core, {"is_sleep_score": False, "date_label": None, "score": None, "duration": None})
    assert photo.handle("u", (b"png",), NOW) is None
    assert photo.handle("someone-else", (b"png",), NOW) is None


def test_a_failed_read_is_said_plainly(core) -> None:  # noqa: F811
    def broken(_img):
        raise TimeoutError
    photo, _h = _photo(core, broken)
    assert "couldn't read" in photo.handle("u", (b"png",), NOW)


def test_the_morning_question_once_a_day_and_not_while_the_export_runs(core) -> None:  # noqa: F811
    photo, _h = _photo(core, {})
    assert photo.ask_tick(NOW) is True and photo.ask_tick(NOW + timedelta(hours=1)) is False
    off, _h2 = _photo(core, {}, active=False)
    assert off.ask_tick(NOW + timedelta(days=1)) is False
    with core.transaction() as tx:
        rows = tx.fetch_all("SELECT kind, immediate FROM notifications")
    assert [(r["kind"], r["immediate"]) for r in rows] == [("sleep_photo", 0)]


def test_no_question_once_the_score_is_in(core) -> None:  # noqa: F811
    photo, health = _photo(core, {})
    health.record_apple_score(date(2026, 12, 3), 80, asleep_hours=None, sleep_start=None, now=NOW)
    assert photo.ask_tick(NOW) is False


def test_the_app_hands_pictures_to_the_reader_first() -> None:
    import inspect

    from application import service
    src = inspect.getsource(service.ApplicationService._handle_for)
    assert src.index("self.sleep_photo.handle") < src.index("self._confirm_pending_forget")


def test_a_screenshot_read_is_labelled_as_the_image_models(core) -> None:  # noqa: F811
    photo, _h = _photo(core, {"is_sleep_score": True, "date_label": "Thu 3. 12.", "score": 76, "duration": None})
    photo.handle("u", (b"png",), NOW)
    with core.transaction() as tx:
        assert tx.fetch_one("SELECT source FROM health_sleep")["source"] == "Apple Sleep Score (screenshot, read by the image model)"


def test_with_the_export_running_the_screenshot_is_asked_only_when_the_night_did_not_arrive() -> None:
    """Owner, 2026-12-05: the export runs from home only; nothing by 10:30 local and the screenshot is asked for."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from health_data.sleep_photo import screenshot_needed
    zone = ZoneInfo("Europe/Prague")
    early, late = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc), datetime(2026, 12, 5, 9, 31, tzinfo=timezone.utc)   # 10:00 / 10:31
    none, some = (lambda d: None), (lambda d: 7.2)
    assert screenshot_needed(early, zone=zone, export_running=False, hours_of=some)          # no export: always, as before
    assert not screenshot_needed(early, zone=zone, export_running=True, hours_of=none)       # still waiting for the export
    assert screenshot_needed(late, zone=zone, export_running=True, hours_of=none)            # it never came
    assert not screenshot_needed(late, zone=zone, export_running=True, hours_of=some)        # it came


def test_a_question_still_waiting_is_taken_back_when_the_answer_comes_first(core) -> None:  # noqa: F811
    """Live, 2026-12-05: the screenshot came at 09:14 in quiet hours; the 00:05 question still went out at 10:01."""
    def waiting():
        with core.transaction() as tx:
            return [r["kind"] for r in tx.fetch_all("SELECT kind FROM notifications WHERE status = 'pending'")]
    photo, health = _photo(core, {})
    assert photo.ask_tick(NOW) and waiting() == ["sleep_photo"]
    health.record_apple_score(_today(NOW), 71, asleep_hours=None, sleep_start=None, now=NOW, entered_by="read by the image model")
    assert waiting() == []
    photo.ask_tick(NOW + timedelta(days=1))                                      # the next day's question
    night = {"date": "x", "totalSleep": 7.0, "sleepStart": "2026-12-03 23:00:00 +0100", "sleepEnd": "2026-12-04 06:00:00 +0100"}
    health.ingest({"data": {"metrics": [{"name": "sleep_analysis", "data": [night]}]}}, NOW + timedelta(days=1))
    assert waiting() == []                                                       # the export brought the night


def test_only_an_export_that_is_delivering_replaces_the_morning_question(core) -> None:  # noqa: F811
    """D112 (owner, 2026-12-05: "pause this ... just use the photo sending"): the receiver alone is not enough."""
    from health_data.sleep_photo import export_running
    photo, health = _photo(core, {})
    assert health.get_last_delivery_at() is None and not export_running(True, None, NOW)
    health.record_apple_score(_today(NOW), 71, asleep_hours=None, sleep_start=None, now=NOW)
    assert health.get_last_delivery_at() is None                               # a screenshot is not a delivery
    night = {"date": "x", "totalSleep": 7.0, "sleepStart": "2026-12-01 23:00:00 +0100", "sleepEnd": "2026-12-02 06:00:00 +0100"}
    health.ingest({"data": {"metrics": [{"name": "sleep_analysis", "data": [night]}]}}, NOW)
    last = health.get_last_delivery_at()
    assert last == NOW and export_running(True, last, NOW + timedelta(hours=5))
    assert not export_running(True, last, NOW + timedelta(hours=7)) and not export_running(False, last, NOW)
