-- =============================================================================
-- 154 (D320, owner 2026-12-29): several sets paid in one plug session (writer: lines/service.py). plug_with: the id of the set whose session
-- pays this one too; NULL: its own session, or none.
ALTER TABLE line_assignments ADD COLUMN plug_with TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (154, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'sets that share a plug session (D320)');
