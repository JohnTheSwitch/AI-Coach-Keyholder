"""D58 correction (owner, 2026-11-28)."""



def test_days_evaluated_while_unlocked_are_taken_back(tmp_path) -> None:
    """Owner, 2026-11-28 ("Take it back"): 26 and 27 Nov counted as locked days while he was unlocked (D58)."""
    from datetime import date, datetime, timezone
    from decimal import Decimal
    from system.daily_evaluation import DailyEvaluationTask
    from tests.lines.test_lines import core as make_core

    core = make_core(tmp_path)
    now = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
    with core.raw_connection() as conn:
        for d, progress, pool, streak, paused in [("2026-11-25", "0.28", "0.428", 1, 0), ("2026-11-26", "0.28", "0.708", 2, 0),
                                                   ("2026-11-27", "0.28", "0.988", 3, 0)]:
            conn.execute("INSERT INTO daily_evaluations (user_id, local_date, goals_assigned, goals_met, check_ins_due, check_ins_ok, violations, "
                         "trust_used, progress, pool_after, tokens_earned, clean, streak_after, bonus, created_at, paused) "
                         "VALUES ('u', ?, 0, 0, 0, 0, 0, '0', ?, ?, 0, 1, ?, '0', '2026-11-28T00:00:00Z', ?)", (d, progress, pool, streak, paused))
        conn.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES ('u', '0.988', '2026-11-28T00:00:00Z')")
        conn.execute("INSERT INTO clean_streak_state (user_id, streak, updated_at) VALUES ('u', 3, '2026-11-28T00:00:00Z')")
        conn.commit()
    task = DailyEvaluationTask.__new__(DailyEvaluationTask)
    task._core, task._user = core, "u"
    days = [date(2026, 11, 26), date(2026, 11, 27)]
    assert task.correct_as_paused(days, reason="test", now=now) == ["2026-11-26", "2026-11-27"]
    with core.transaction() as tx:
        assert Decimal(tx.fetch_one("SELECT pool FROM token_pool_state")["pool"]) == Decimal("0.428")
        assert tx.fetch_one("SELECT streak FROM clean_streak_state")["streak"] == 1
        assert [r["paused"] for r in tx.fetch_all("SELECT paused FROM daily_evaluations ORDER BY local_date")] == [0, 1, 1]
        assert tx.fetch_one("SELECT 1 FROM domain_events WHERE event_type = 'daily_evaluation.corrected'") is not None
    assert task.correct_as_paused(days, reason="test", now=now) == []             # once only
    assert task.correct_as_paused([date(2026, 11, 25)], reason="test", now=now) == []   # not the newest days: nothing


def test_a_promised_paused_day_gives_both_streaks_back_and_takes_the_notice_back(tmp_path) -> None:
    """D268 (owner, 2026-12-22): "honour what the bot told me"."""
    from datetime import date, datetime, timezone
    from notifications.queue import enqueue_in_transaction
    from system.daily_evaluation import correct_days_as_paused
    from tests.lines.test_lines import core as make_core

    core = make_core(tmp_path)
    now = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
    with core.raw_connection() as conn:
        for d, progress, pool, clean, streak, training in [("2026-11-26", "0.4", "0.5", 1, 5, 1), ("2026-11-27", "0.1", "0.6", 0, 0, 0)]:
            conn.execute("INSERT INTO daily_evaluations (user_id, local_date, goals_assigned, goals_met, check_ins_due, check_ins_ok, violations, trust_used, "
                         "progress, pool_after, tokens_earned, clean, streak_after, bonus, created_at, paused, training_streak_after) "
                         "VALUES ('u', ?, 0, 0, 0, 0, 0, '0', ?, ?, 0, ?, ?, '0', '2026-11-28T00:00:00Z', 0, ?)", (d, progress, pool, clean, streak, training))
        conn.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES ('u', '0.6', '2026-11-28T00:00:00Z')")
        conn.execute("INSERT INTO clean_streak_state (user_id, streak, updated_at) VALUES ('u', 0, '2026-11-28T00:00:00Z')")
        conn.commit()
    with core.transaction() as tx:
        enqueue_in_transaction(tx, user_id="u", kind="release_token_forecast", dedupe_key="release_token_forecast:u:2026-11-27", text="cost you time", now=now)
    assert correct_days_as_paused(core, "u", [date(2026, 11, 27)], reason="test", now=now, tell="Friday is paused.") == ["2026-11-27"]
    with core.transaction() as tx:
        assert tx.fetch_one("SELECT streak FROM clean_streak_state")["streak"] == 5
        last = tx.fetch_one("SELECT training_streak_after AS t FROM daily_evaluations WHERE training_streak_after IS NOT NULL ORDER BY local_date DESC LIMIT 1")
        assert last["t"] == 1
        assert [r["text"] for r in tx.fetch_all("SELECT text FROM notifications")] == ["Friday is paused."]
    assert correct_days_as_paused(core, "u", [date(2026, 11, 27)], reason="test", now=now, tell="again") == []


def test_the_command_needs_a_reason_and_yes() -> None:
    import io
    from types import SimpleNamespace
    from cli.main import run_day_paused
    out = io.StringIO()
    assert run_day_paused(SimpleNamespace(reason=None, yes=True, date="2026-11-27", tell=None), out=out, now=None) == 3 and "Refused" in out.getvalue()
    assert run_day_paused(SimpleNamespace(reason="x", yes=True, date="Friday", tell=None), out=out, now=None) == 3


def test_lost_progress_is_added_back_once_and_only_to_the_newest_day(tmp_path) -> None:
    """D283 (owner, 2026-12-23)."""
    from datetime import date, datetime, timezone
    from decimal import Decimal
    from system.daily_evaluation import credit_day
    from tests.lines.test_lines import core as make_core

    core = make_core(tmp_path)
    now = datetime(2026, 11, 28, 9, 0, tzinfo=timezone.utc)
    with core.raw_connection() as conn:
        for d, progress, pool in [("2026-11-26", "0.28", "0.30"), ("2026-11-27", "0.20", "0.50")]:
            conn.execute("INSERT INTO daily_evaluations (user_id, local_date, goals_assigned, goals_met, check_ins_due, check_ins_ok, violations, trust_used, "
                         "progress, pool_after, tokens_earned, clean, streak_after, bonus, created_at, paused) "
                         "VALUES ('u', ?, 0, 0, 0, 0, 0, '0', ?, ?, 0, 1, 2, '0', '2026-11-28T00:00:00Z', 0)", (d, progress, pool))
        conn.execute("INSERT INTO token_pool_state (user_id, pool, updated_at) VALUES ('u', '0.50', '2026-11-28T00:00:00Z')")
        conn.commit()

    def credit(day, amount):
        return credit_day(core, "u", date(2026, 11, day), Decimal(amount), reason="test", now=now)

    assert credit(26, "0.08") is None                             # a later day was evaluated since
    assert credit(27, "0") is None and credit(27, "1.1") is None and credit(27, "NaN") is None
    assert credit(27, "0.08") == Decimal("0.58")
    assert credit(27, "0.08") is None                             # once only
    with core.transaction() as tx:
        row = tx.fetch_one("SELECT * FROM daily_evaluations WHERE local_date = '2026-11-27'")
        assert (Decimal(row["progress"]), Decimal(row["pool_after"]), row["streak_after"], row["tokens_earned"]) == (Decimal("0.28"), Decimal("0.58"), 2, 0)
        assert Decimal(tx.fetch_one("SELECT pool FROM token_pool_state")["pool"]) == Decimal("0.58")


def test_the_credit_command_needs_a_reason_yes_and_a_number() -> None:
    import io
    from types import SimpleNamespace
    from cli.main import run_day_credit
    for args in (dict(reason=None, yes=True, amount="0.1"), dict(reason="x", yes=False, amount="0.1"), dict(reason="x", yes=True, amount="some")):
        out = io.StringIO()
        assert run_day_credit(SimpleNamespace(date="2026-11-27", **args), out=out, now=None) == 3 and "Refused" in out.getvalue()
