"""D238 (owner, 2026-12-18): "Plug instead" pays owed lines with the Deep Diver, 2 minutes a line, paid on a verified photo of the plug base."""

from __future__ import annotations

from datetime import timedelta

from lines.service import LineService, PaperPort, plug_minutes_for
from tests.lines.test_lines import NOW, U, assign, core, rows
from tests.recovery_tasks.test_recovery_tasks import FakeChaster


class FakeToy:
    def __init__(self) -> None:
        self.starts, self.played, self.stopped = [], 0.0, 0
        self._done = self._problem = None

    def start(self, minutes, mode, *, profile=None, base=0.5, on_problem=None, on_done=None, on_started=None, on_progress=None):
        if self._done is not None:
            return False
        self.starts.append((minutes, mode, profile))
        self._done, self._problem, self.progress = on_done, on_problem, on_progress
        self.played = 0.0
        on_started()
        return True

    def finish(self, seconds: float) -> None:
        self.played, done = seconds, self._done
        self._done = self._problem = None
        done()

    def break_off(self, seconds: float) -> None:
        self.played, problem = seconds, self._problem
        self._done = self._problem = None
        problem("lost")

    def played_seconds(self) -> float:
        return self.played

    def stop(self) -> bool:
        self.stopped += 1
        return True

    def pause(self) -> bool:
        return True

    def resume(self) -> bool:
        return True


def plug(db, chaster, toy):
    s = LineService(db, user_id=U)
    s.paper = PaperPort(chaster=chaster, lock_id=lambda now: "lock", halted=lambda: False, slot_taken=lambda: False)
    s.toy = toy
    return s


def only(db):
    return rows(db, "SELECT * FROM line_assignments")[0]


def text(reply):
    return getattr(reply, "text", reply)


def verify(chaster, status="verified"):
    chaster.entries[chaster.current["id"]] = {"createdAt": NOW.isoformat(), "peerVerification": {"status": status}}


class TestPlugInstead:
    def test_the_button_is_offered_only_with_the_toy(self, tmp_path) -> None:
        db = core(tmp_path)
        assign(plug(db, FakeChaster(), FakeToy()), db, "penalty_warning.recorded")
        note = rows(db, "SELECT text, actions_json FROM notifications WHERE kind = 'lines'")[0]
        assert "Plug instead" in note["actions_json"] and "Deep Diver in for 40 minutes" in note["text"]
        db2 = core(tmp_path / "b")
        assign(LineService(db2, user_id=U), db2, "penalty_warning.recorded")
        assert "Plug instead" not in rows(db2, "SELECT actions_json FROM notifications WHERE kind = 'lines'")[0]["actions_json"]

    def test_two_minutes_a_line_at_most_ninety(self) -> None:
        assert plug_minutes_for(20) == 40 and plug_minutes_for(40) == 80 and plug_minutes_for(60) == 90 and plug_minutes_for(1) == 2

    def test_a_full_session_with_a_verified_photo_pays_the_set(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        assign(s, db, "penalty_warning.recorded")
        rid = only(db)["id"]
        assert "40 minutes" in text(s.press(user_id=U, row_id=rid, action="plug", now=NOW))
        s.paper_tick(NOW)
        assert chaster.assigned[-1].startswith("Plug set: the Deep Diver in for 40 minutes")
        assert "It's in: run it" in rows(db, "SELECT actions_json FROM notifications WHERE dedupe_key LIKE 'lines:sheet:%'")[0]["actions_json"]
        assert "Running it for 40 minutes" in text(s.press(user_id=U, row_id=rid, action="plugrun", now=NOW))
        assert toy.starts == [(40.0, "alone", "wear")]
        assert rows(db, "SELECT 1 FROM notifications WHERE dedupe_key LIKE 'lines:sheet:%' AND status = 'pending'") == []      # D322: past
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=10))                 # verified while it still runs: waits for the session
        assert only(db)["status"] == "open" and only(db)["review_status"] == "verified"
        toy.finish(40 * 60)
        row = only(db)
        assert row["status"] == "done" and row["done"] == 20 and s.open_lines(U) == 0
        assert "That set is done" in rows(db, "SELECT text FROM notifications WHERE dedupe_key LIKE 'lines:plug_paid:%'")[0]["text"]

    def test_stopped_early_pays_only_the_time_it_ran(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        assign(s, db, "penalty_warning.recorded")
        rid = only(db)["id"]
        s.press(user_id=U, row_id=rid, action="plug", now=NOW)
        s.paper_tick(NOW)
        s.press(user_id=U, row_id=rid, action="plugrun", now=NOW)
        toy.finish(13 * 60)                                       # Stop after 13 minutes: 6 lines
        assert "once the plug photo is verified" in rows(db, "SELECT text FROM notifications WHERE dedupe_key LIKE 'lines:plug_ended:%'")[0]["text"]
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=20))
        row = only(db)
        assert row["status"] == "open" and row["done"] == 6 and row["mode"] is None and row["task_id"] is None   # D320: free again

    def test_one_session_a_day(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        from tests.lines.test_lines import event
        from infrastructure.database import apply_transition
        for inc in ("a", "b"):
            apply_transition(db, write=lambda tx, _s, inc=inc: s.consumers()["penalty_warning.recorded"](tx, event("penalty_warning.recorded", incident=inc)))
        first, second = [r["id"] for r in rows(db, "SELECT id FROM line_assignments ORDER BY created_at, rowid")]
        s.press(user_id=U, row_id=first, action="plug", now=NOW)
        s.paper_tick(NOW)
        s.press(user_id=U, row_id=first, action="plugrun", now=NOW)
        s.press(user_id=U, row_id=second, action="plug", now=NOW)   # that session has begun: this one is its own
        toy.finish(40 * 60)
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=41))                  # paid; the second set waits for tomorrow
        assert len(chaster.assigned) == 1
        chaster.current = None                                    # the verified task is off the lock
        s.paper_tick(NOW + timedelta(hours=2))
        assert len(chaster.assigned) == 1
        s.paper_tick(NOW + timedelta(days=1))
        assert len(chaster.assigned) == 2

    def test_a_rejected_photo_brings_the_lines_back(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        assign(s, db, "penalty_warning.recorded")
        rid = only(db)["id"]
        s.press(user_id=U, row_id=rid, action="plug", now=NOW)
        s.paper_tick(NOW)
        s.press(user_id=U, row_id=rid, action="plugrun", now=NOW)
        toy.finish(40 * 60)
        verify(chaster, "rejected")
        s.paper_tick(NOW + timedelta(minutes=45))
        row = only(db)
        assert row["mode"] is None and row["done"] == 0 and row["plug_seconds"] is None and s.open_lines(U) == 20

    def test_no_session_in_24_hours_brings_the_lines_back(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        assign(s, db, "penalty_warning.recorded")
        rid = only(db)["id"]
        s.press(user_id=U, row_id=rid, action="plug", now=NOW)
        s.paper_tick(NOW)
        s.paper_tick(NOW + timedelta(hours=25))
        assert only(db)["mode"] is None and chaster.unassigned == 1

    def test_a_lost_toy_keeps_what_ran_and_try_again_runs_the_rest(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        assign(s, db, "penalty_warning.recorded")
        rid = only(db)["id"]
        s.press(user_id=U, row_id=rid, action="plug", now=NOW)
        s.paper_tick(NOW)
        s.press(user_id=U, row_id=rid, action="plugrun", now=NOW)
        toy.break_off(10 * 60)
        assert "Try again (30 min)" in rows(db, "SELECT actions_json FROM notifications WHERE dedupe_key LIKE 'lines:plug_problem:%'")[0]["actions_json"]
        s.press(user_id=U, row_id=rid, action="plugrun", now=NOW + timedelta(minutes=12))   # same day, same set: allowed
        assert toy.starts[-1][0] == 30.0
        toy.finish(30 * 60)
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=50))
        assert only(db)["status"] == "done"

    def test_plug_instead_in_the_dm_takes_the_unwritten_sheet_too(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        from tests.lines.test_lines import event
        from infrastructure.database import apply_transition
        for inc in ("a", "b"):
            apply_transition(db, write=lambda tx, _s, inc=inc: s.consumers()["penalty_warning.recorded"](tx, event("penalty_warning.recorded", incident=inc)))
        s.paper_tick(NOW)                                         # the oldest sheet is in Chaster, not written yet
        reply = s.take(U, "Plug instead", NOW)
        assert reply is not None and "The task is in Chaster" in reply.text and "up to 80 minutes" in reply.text      # D246, D321
        got = rows(db, "SELECT mode, task_id FROM line_assignments ORDER BY created_at, rowid")
        assert [g["mode"] for g in got] == ["plug", "plug"] and got[0]["task_id"] == "t2" and got[1]["task_id"] is None

    def test_not_for_a_release_and_not_without_the_toy(self, tmp_path) -> None:
        db, chaster = core(tmp_path), FakeChaster()
        s = plug(db, chaster, None)
        assign(s, db, "penalty_warning.recorded")
        assert "isn't available" in text(s.press(user_id=U, row_id=only(db)["id"], action="plug", now=NOW))
        assert s.take(U, "plug instead", NOW) is None


class TestLinesNext:
    """D240 (live, 2026-12-19): Claude's `lines-next` puts a later set on Chaster; a sheet there with no photo steps aside."""

    def _two(self, s, db):
        from tests.lines.test_lines import event
        from infrastructure.database import apply_transition
        for inc in ("a", "b"):
            apply_transition(db, write=lambda tx, _s, inc=inc: s.consumers()["penalty_warning.recorded"](tx, event("penalty_warning.recorded", incident=inc)))
        return [r["id"] for r in rows(db, "SELECT id FROM line_assignments ORDER BY created_at, rowid")]

    def test_the_later_set_goes_in_and_the_first_waits(self, tmp_path) -> None:
        db, chaster = core(tmp_path), FakeChaster()
        s = plug(db, chaster, None)
        first, second = self._two(s, db)
        s.paper_tick(NOW)
        assert s.put_next(second, NOW) is None
        assert chaster.unassigned == 1 and len(chaster.assigned) == 2
        tasks = {r["id"]: r["task_id"] for r in rows(db, "SELECT id, task_id FROM line_assignments")}
        assert tasks[first] is None and tasks[second] == "t2"
        assert s.put_next(second, NOW) == "that set is already in Chaster"

    def test_a_sheet_whose_photo_is_in_keeps_its_place(self, tmp_path) -> None:
        db, chaster = core(tmp_path), FakeChaster()
        s = plug(db, chaster, None)
        first, second = self._two(s, db)
        s.paper_tick(NOW)
        chaster.entries["t1"] = {"createdAt": NOW.isoformat()}
        assert "can't step aside" in s.put_next(second, NOW)

    def test_a_plug_set_can_go_first(self, tmp_path) -> None:
        """D245 (live, 2026-12-19): he chose the plug for a set while an unwritten sheet held Chaster."""
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        first, second = self._two(s, db)
        s.paper_tick(NOW)
        s.press(user_id=U, row_id=second, action="plug", now=NOW)        # D246: the press puts it on Chaster by itself
        assert chaster.assigned[-1].startswith("Plug set: the Deep Diver in for 40 minutes")
        assert s.put_next(second, NOW) == "that set is already in Chaster"

    def test_the_owed_answer_has_buttons_and_next_works_without_claude(self, tmp_path) -> None:
        """D246 (owner, 2026-12-19): everything about his lines from the bot alone."""
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        first, second = self._two(s, db)
        s.paper_tick(NOW)
        reply = s.take(U, "how many lines do I owe", NOW)
        labels = [a.label for a in reply.actions]
        assert "Set 2: into Chaster now" in labels and "Pay with the plug" in labels and not any("plug instead" in x for x in labels) and "Set 2: swats instead" in labels
        assert reply.text.splitlines()[1].startswith("1. 20 x")
        assert s.press(user_id=U, row_id=second, action="next", now=NOW) == "It's in Chaster now. Send the photo there."

    def test_a_plug_set_waiting_goes_ahead_of_an_unwritten_sheet(self, tmp_path) -> None:
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, None)
        first, second = self._two(s, db)
        s.paper_tick(NOW)
        s.toy = toy
        with db.raw_connection() as conn:                          # chosen while the toy wasn't reachable
            conn.execute("UPDATE line_assignments SET mode = 'plug' WHERE id = ?", (second,))
            conn.commit()
        s.paper_tick(NOW + timedelta(minutes=2))
        assert chaster.assigned[-1].startswith("Plug set:") and rows(db, "SELECT task_id FROM line_assignments WHERE id = ?", first)[0]["task_id"] is None


class TestOneSessionForTwoSets:
    """D320 (owner, 2026-12-29): five lines left over and a set of forty in one session of 90 minutes."""

    def _five_and_forty(self, tmp_path):
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        forty, five = TestLinesNext()._two(s, db)
        with db.raw_connection() as conn:
            conn.execute("UPDATE line_assignments SET required = 40 WHERE id = ?", (forty,))
            conn.execute("UPDATE line_assignments SET required = 50, done = 45, mode = 'plug' WHERE id = ?", (five,))
            conn.commit()
        return db, chaster, toy, s, forty, five

    def _row(self, db, row_id):
        return rows(db, "SELECT * FROM line_assignments WHERE id = ?", row_id)[0]

    def test_joined_run_and_paid_together(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        labels = [a.label for a in s.owed_message(U).actions]
        assert "Pay with the plug" in labels and "Set 2: write it instead" in labels
        s.paper_tick(NOW)                                         # the oldest plain sheet goes in; then he adds it to the plug
        reply = text(s.press(user_id=U, row_id=forty, action="plug", now=NOW))
        assert "90 minutes for both sets" in reply and "The task is in Chaster" in reply
        assert chaster.assigned[-1].startswith("Plug set: the Deep Diver in for 90 minutes")
        assert self._row(db, forty)["task_id"] is None and self._row(db, forty)["plug_with"] == five
        s.paper_tick(NOW)
        n = len(chaster.assigned)
        s.press(user_id=U, row_id=five, action="plugrun", now=NOW)
        assert toy.starts == [(90.0, "alone", "wear")]
        assert "has started" in text(s.press(user_id=U, row_id=forty, action="swats", now=NOW))
        toy.finish(90 * 60)
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=95))
        assert s.get_open_assignments(U) == [] and len(chaster.assigned) == n
        assert "45 lines paid. Both sets are done." in rows(db, "SELECT text FROM notifications WHERE dedupe_key LIKE 'lines:plug_paid:%'")[0]["text"]

    def test_added_while_the_small_one_is_in_chaster(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        assert s.put_next(five, NOW) is None and "10 minutes" in chaster.assigned[-1]
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        assert "90 minutes" in chaster.assigned[-1] and self._row(db, five)["plug_target_seconds"] == 5400

    def test_added_after_the_photo_keeps_the_task(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        s.put_next(five, NOW)
        verify(chaster)
        n, task = len(chaster.assigned), self._row(db, five)["task_id"]
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        assert len(chaster.assigned) == n and self._row(db, five)["task_id"] == task
        s.press(user_id=U, row_id=five, action="plugrun", now=NOW)
        assert toy.starts[-1][0] == 90.0

    def test_stopped_early_pays_the_small_set_first(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        s.press(user_id=U, row_id=five, action="plugrun", now=NOW)
        toy.finish(30 * 60)
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=40))
        left = self._row(db, forty)
        assert self._row(db, five)["status"] == "done"
        assert (left["done"], left["mode"], left["plug_with"], left["status"]) == (10, None, None, "open")
        note = rows(db, "SELECT text, actions_json FROM notifications WHERE dedupe_key LIKE 'lines:plug_paid:%'")[0]
        assert "15 lines paid. 1 set is done; 30 lines are still owed" in note["text"] and "Swats instead" in note["actions_json"]

    def test_a_rejected_photo_brings_both_back(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        s.press(user_id=U, row_id=five, action="plugrun", now=NOW)
        toy.finish(90 * 60)
        verify(chaster, "rejected")
        s.paper_tick(NOW + timedelta(minutes=95))
        assert sum(r["required"] - r["done"] for r in s.get_open_assignments(U)) == 45
        assert all(self._row(db, i)["mode"] is None and self._row(db, i)["plug_with"] is None for i in (forty, five))

    def test_leaving_the_session_either_way(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        s.press(user_id=U, row_id=forty, action="lines", now=NOW)
        assert "10 minutes" in chaster.assigned[-1] and self._row(db, forty)["plug_with"] is None
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        assert "Lines it is" in text(s.press(user_id=U, row_id=five, action="lines", now=NOW))
        lead = self._row(db, forty)
        assert lead["mode"] == "plug" and lead["plug_with"] is None          # the set added leads now

    def test_a_full_session_takes_no_more(self, tmp_path) -> None:
        db, chaster, toy, s, forty, five = self._five_and_forty(tmp_path)
        with db.raw_connection() as conn:
            conn.execute("UPDATE line_assignments SET done = 0 WHERE id = ?", (five,))
            conn.commit()
        s.press(user_id=U, row_id=forty, action="plug", now=NOW)
        assert self._row(db, forty)["mode"] == "plug" and self._row(db, forty)["plug_with"] is None


class TestPayWithThePlug:
    """D321 (owner, 2026-12-29): one button, as long as he wants, the set with the fewest lines first."""

    def _four(self, tmp_path):
        from infrastructure.database import apply_transition
        from tests.lines.test_lines import event
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        for inc in "abcd":
            apply_transition(db, write=lambda tx, _s, inc=inc: s.consumers()["penalty_warning.recorded"](tx, event("penalty_warning.recorded", incident=inc)))
        ids = [r["id"] for r in rows(db, "SELECT id FROM line_assignments ORDER BY created_at, rowid")]
        with db.raw_connection() as conn:
            for row_id, required, done, mode in zip(ids, (20, 40, 40, 50), (0, 0, 0, 45), (None, None, None, "plug")):
                conn.execute("UPDATE line_assignments SET required = ?, done = ?, mode = ? WHERE id = ?", (required, done, mode, row_id))
            conn.commit()
        return db, chaster, toy, s, ids

    def _left(self, db, ids):
        got = {r["id"]: r for r in rows(db, "SELECT * FROM line_assignments")}
        return [(got[i]["required"] - got[i]["done"], got[i]["mode"], got[i]["plug_with"]) for i in ids]

    def _pay(self, s, ids):
        return s.press(user_id=U, row_id=ids[0], action="plugall", now=NOW)

    def test_smallest_first_for_as_long_as_he_wants(self, tmp_path) -> None:
        db, chaster, toy, s, ids = self._four(tmp_path)
        s.paper_tick(NOW)
        reply = self._pay(s, ids)
        assert "up to 90 minutes" in reply.text and chaster.assigned[-1].startswith("Plug set: the Deep Diver in for 90 minutes")
        assert self._left(db, ids) == [(20, "plug", ids[3]), (40, "plug", ids[3]), (40, None, None), (5, "plug", None)]   # the last 40 don't fit
        s.press(user_id=U, row_id=ids[3], action="plugrun", now=NOW)
        assert toy.starts[-1][0] == 90.0
        toy.finish(30 * 60)                                       # he stops after half an hour: 15 lines
        verify(chaster)
        s.paper_tick(NOW + timedelta(minutes=35))
        assert self._left(db, ids) == [(10, None, None), (40, None, None), (40, None, None), (0, "plug", None)]
        assert self._pay(s, ids) == "One plug session a day, and you've had today's. Tomorrow."

    def test_pressed_twice_is_one_session(self, tmp_path) -> None:
        db, chaster, toy, s, ids = self._four(tmp_path)
        self._pay(s, ids)
        before = self._left(db, ids)
        self._pay(s, ids)
        assert self._left(db, ids) == before and sum(1 for r in rows(db, "SELECT task_id FROM line_assignments") if r["task_id"]) == 1
        s.press(user_id=U, row_id=ids[3], action="plugrun", now=NOW)
        assert "has started" in self._pay(s, ids)

    def test_a_sheet_with_its_photo_in_and_swats_are_left_alone(self, tmp_path) -> None:
        db, chaster, toy, s, ids = self._four(tmp_path)
        assert s.put_next(ids[0], NOW) is None
        verify(chaster, "pending")
        with db.raw_connection() as conn:
            conn.execute("UPDATE line_assignments SET mode = 'swats' WHERE id = ?", (ids[1],))
            conn.commit()
        self._pay(s, ids)
        left = self._left(db, ids)
        assert left[0][1] is None and left[1][1] == "swats" and left[2][1] == "plug" and left[3][1] == "plug"

    def test_said_in_the_dm(self, tmp_path) -> None:
        for i, said in enumerate(("Pay with the plug", "pay with plug", "plug instead")):
            db, chaster, toy, s, ids = self._four(tmp_path / str(i))
            assert "up to 90 minutes" in s.take(U, said, NOW).text


class TestACrashKeepsWhatPlayed:
    """D323 (owner, 2026-12-29: "log the entire session")."""

    def _cut_off(self, tmp_path):
        db, chaster, toy = core(tmp_path), FakeChaster(), FakeToy()
        s = plug(db, chaster, toy)
        assign(s, db, "penalty_warning.recorded")
        rid = only(db)["id"]
        s.press(user_id=U, row_id=rid, action="plug", now=NOW)
        s.press(user_id=U, row_id=rid, action="plugrun", now=NOW)
        toy.progress(12 * 60)
        s.paper_tick(NOW)
        assert rows(db, "SELECT 1 FROM notifications WHERE dedupe_key LIKE 'lines:plug_cut:%'") == []       # still running here
        toy2 = FakeToy()
        return db, chaster, toy2, plug(db, chaster, toy2), rid                                                # the bot came back

    def test_he_can_go_on_with_the_rest(self, tmp_path) -> None:
        db, chaster, toy, s, rid = self._cut_off(tmp_path)
        s.paper_tick(NOW + timedelta(minutes=15))
        s.paper_tick(NOW + timedelta(minutes=17))
        note, = rows(db, "SELECT text, actions_json FROM notifications WHERE dedupe_key LIKE 'lines:plug_cut:%'")
        assert "The 12 minutes that ran are saved" in note["text"] and "Go on (28 min)" in note["actions_json"]
        s.press(user_id=U, row_id=rid, action="plugrun", now=NOW + timedelta(minutes=18))
        assert toy.starts[-1][0] == 28.0

    def test_or_leave_it_and_be_paid_for_it(self, tmp_path) -> None:
        db, chaster, toy, s, rid = self._cut_off(tmp_path)
        verify(chaster)
        s.press(user_id=U, row_id=rid, action="plugend", now=NOW + timedelta(minutes=20))
        s.paper_tick(NOW + timedelta(minutes=22))
        row = only(db)
        assert row["done"] == 6 and row["mode"] is None
