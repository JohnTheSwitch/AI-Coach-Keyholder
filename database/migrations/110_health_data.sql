-- =============================================================================
-- 110_health_data.sql
--
-- Owner, 2026-12-01 ("Could we connect it to apple health?"; Apple Watch; "Workout proof", "Sleep-aware days"; Tailscale): what his phone's
-- Health Auto Export sends, kept small. health_data/ is the only writer. Provider-reported data, never "verified" by itself.
-- =============================================================================

CREATE TABLE IF NOT EXISTS health_sleep (
    user_id        TEXT NOT NULL,
    night_date     TEXT NOT NULL,          -- the local date the night ended on (the morning)
    asleep_hours   REAL,
    in_bed_hours   REAL,
    sleep_start    TEXT,
    sleep_end      TEXT,
    source         TEXT,
    received_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, night_date)
);

CREATE TABLE IF NOT EXISTS health_workouts (
    id             TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    name           TEXT NOT NULL,
    start_at       TEXT NOT NULL,
    end_at         TEXT NOT NULL,
    local_date     TEXT NOT NULL,
    duration_min   REAL NOT NULL,
    avg_hr         REAL,
    active_kcal    REAL,
    source         TEXT,
    received_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, id)
);
CREATE INDEX IF NOT EXISTS idx_health_workouts_day ON health_workouts(user_id, local_date);

INSERT INTO schema_version (version, applied_at, description)
VALUES (110, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'health data: sleep and workouts from Apple Health (Health Auto Export)');
