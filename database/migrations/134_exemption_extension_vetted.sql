-- =============================================================================
-- 134 (D235, owner 2026-12-18: "Yes, change the health review rule"): a health exemption whose extra time the judge approved on a stated reason
-- (or Claude extended) and that ended within that time is not reviewed again afterwards for its length (writer: exemptions/service.py).
-- extension_vetted_at: the last time more time was approved on a stated reason. NULL: never (or before 134).
ALTER TABLE wear_exemptions ADD COLUMN extension_vetted_at TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (134, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'exemptions: extension_vetted_at, a judged extension is not reviewed again (D235)');
