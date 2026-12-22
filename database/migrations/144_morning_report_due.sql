-- =============================================================================
-- 144 (D271, owner 2026-12-22: "make his morning report due at 18:00 on workdays"): a wearer's own workday deadline of the morning report, local
-- "HH:MM" (writer: system/wearer_locale.py, set by the owner with `py -m cli morning-due`). NULL: not set, 12:00 applies.
ALTER TABLE wearer_locale ADD COLUMN morning_due_workday TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (144, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'wearer_locale: own workday deadline of the morning report (D271)');
