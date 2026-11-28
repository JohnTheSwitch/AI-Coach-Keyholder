-- 100: someone unknown messages the keyholder account on Chaster (owner, 2026-11-28: "You approve first"). The message is forwarded to the
-- owner with Approve / Ignore; nothing is sent to them before he approves. Written only by messaging/join_requests.py.
CREATE TABLE IF NOT EXISTS chaster_join_requests (
    id                 TEXT PRIMARY KEY,
    chaster_account_id TEXT NOT NULL,
    username           TEXT NOT NULL,
    conversation_id    TEXT NOT NULL,
    status             TEXT NOT NULL CHECK (status IN ('open', 'approved', 'ignored')),
    created_at         TEXT NOT NULL,
    decided_at         TEXT
);
CREATE INDEX IF NOT EXISTS ix_chaster_join_requests_account ON chaster_join_requests (chaster_account_id, status);

INSERT INTO schema_version (version, applied_at, description)
VALUES (100, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'Chaster join requests the owner approves');
