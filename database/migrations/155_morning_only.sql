-- =============================================================================
-- 155 (D327, owner 2026-12-30): a wearer with the morning report and no check-ins at random times (writer: system/wearer_locale.py).
ALTER TABLE wearer_locale ADD COLUMN morning_only INTEGER NOT NULL DEFAULT 0;

INSERT INTO schema_version (version, applied_at, description)
VALUES (155, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'morning report only (D327)');
