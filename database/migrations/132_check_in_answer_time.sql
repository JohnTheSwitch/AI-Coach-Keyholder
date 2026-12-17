-- =============================================================================
-- 132 (D218, owner 2026-12-17: "give him 3 hours"): a wearer's own time to answer a check-in, in minutes (writer: system/wearer_locale.py,
-- set by the owner with `py -m cli check-in-time`). NULL: not set, the configured time applies (CHECKIN_RESPONSE_TIMEOUT_MINUTES, 60).
ALTER TABLE wearer_locale ADD COLUMN check_in_answer_minutes INTEGER;

INSERT INTO schema_version (version, applied_at, description)
VALUES (132, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'wearer_locale: own time to answer a check-in (D218)');
