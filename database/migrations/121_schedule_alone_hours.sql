-- =============================================================================
-- Migration 121 -- D161 (2026-12-10): the hours a wearer is alone at home, so their daily task comes then
-- =============================================================================
-- schedule_alone_hours (writer: schedule_settings/alone.py): one row per day
--   day       '0'..'6' (0 = Monday) for every such weekday, or an ISO date for that one day (it wins over the weekday)
--   start_at, end_at  local HH:MM; both NULL = that day they are not alone at all
-- =============================================================================

CREATE TABLE IF NOT EXISTS schedule_alone_hours (
    day         TEXT PRIMARY KEY,
    start_at    TEXT,
    end_at      TEXT,
    changed_at  TEXT NOT NULL,
    CHECK ((start_at IS NULL) = (end_at IS NULL))
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (121, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'schedule_settings: alone hours per wearer (D161)');
