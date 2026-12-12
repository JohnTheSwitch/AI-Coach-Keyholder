-- 126: respect toward the keyholder (D186, owner 2026-12-12: "Yes, I want you to add this rule"). One row per insult aimed at the keyholder; until it is apologised
-- for, the conversation waits. A second one within 7 days also gets lines. Written only by protocol/respect.py.
CREATE TABLE IF NOT EXISTS respect_incidents (
    id             TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL,
    said_at        TEXT NOT NULL,
    repeated       INTEGER NOT NULL DEFAULT 0 CHECK (repeated IN (0, 1)),
    apologised_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_respect_incidents_user ON respect_incidents (user_id, said_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (126, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'protocol: respect toward the keyholder (D186)');
