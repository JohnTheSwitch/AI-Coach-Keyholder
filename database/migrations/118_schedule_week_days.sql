-- =============================================================================
-- Migration 118 -- D151 (owner, 2026-12-08: "Yes for both"): the wearer's week settings through `schedule`, in their own database
-- =============================================================================
-- schedule_week_days (writer: schedule_settings/service.py): per kind and weekday (0 = Monday), whether that day is one of
--   pe        PE days: a school exemption of a day or less is approved by code (D110)
--   no_task   days without the daily obedience task (D136)
--   optional  days with an optional erotic task (D137)
-- A day switched off keeps its row with is_on = 0, so a seed never brings it back.
-- =============================================================================

CREATE TABLE IF NOT EXISTS schedule_week_days (
    kind        TEXT NOT NULL CHECK (kind IN ('pe', 'no_task', 'optional')),
    weekday     INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    is_on       INTEGER NOT NULL CHECK (is_on IN (0, 1)),
    changed_at  TEXT NOT NULL,
    PRIMARY KEY (kind, weekday)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (118, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'schedule_settings: week settings per wearer (D151)');
