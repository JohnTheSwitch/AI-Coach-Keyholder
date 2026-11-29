-- 101: an incident can be withdrawn (owner, 2026-11-29: he told the bot about his date before the task's deadline, and a date never
-- costs him). Additive only:
--   incident_withdrawals: written only by trust_manager (TrustManager.withdraw_incident). The incident row and its confirmation history
--     stay as they were; a withdrawn incident no longer counts anywhere that reads confirmed incidents.
--   incident_warnings.withdrawn_at: written only by penalty_engine; a withdrawn warning is no prior offense.
--   line_assignments.withdrawn_at: written only by lines; the assignment is closed (status done) without being written.
CREATE TABLE IF NOT EXISTS incident_withdrawals (
    incident_id   TEXT PRIMARY KEY,
    reason        TEXT NOT NULL,
    withdrawn_at  TEXT NOT NULL
);

ALTER TABLE incident_warnings ADD COLUMN withdrawn_at TEXT;
ALTER TABLE line_assignments ADD COLUMN withdrawn_at TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (101, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'Incident withdrawals');
