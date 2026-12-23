-- =============================================================================
-- 147 (D281, owner 2026-12-23): school holidays or time off, first and last free day; their weekdays are free days like a public holiday
-- (writer: schedule_settings/service.py).
CREATE TABLE schedule_holidays (
    first_day   TEXT PRIMARY KEY,
    last_day    TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    CHECK (last_day >= first_day)
);
INSERT INTO schema_version (version, applied_at, description)
VALUES (147, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'schedule_holidays: school holidays count as free days (D281)');
