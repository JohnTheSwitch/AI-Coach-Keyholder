-- =============================================================================
-- 152 (D312, owner 2026-12-28): a wearer who hasn't written for two days is left alone until they do (writer: silence/service.py).
-- wearer_heard: when this wearer last wrote or pressed something. silence_breaks: each time everything stopped for them.
CREATE TABLE wearer_heard (
    user_id     TEXT PRIMARY KEY,
    heard_at    TEXT NOT NULL
);
CREATE TABLE silence_breaks (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    last_heard  TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    ended_at    TEXT
);
CREATE INDEX idx_silence_breaks_user ON silence_breaks (user_id, ended_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (152, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'silence breaks (D312)');
