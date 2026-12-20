-- =============================================================================
-- 136 (D248, owner 2026-12-20: "Do gaming mode"): while the owner plays, the bot doesn't load the conversation model (writer: gaming/service.py).
-- One row per gaming session. until: when it ends by itself (2 hours, moved on by "still playing"). asked_at: when "Still playing?" went out
-- for the current period. ended_at/end_reason: how it ended (off, lapsed, restart); NULL while it runs.
CREATE TABLE gaming_sessions (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    until       TEXT NOT NULL,
    asked_at    TEXT,
    ended_at    TEXT,
    end_reason  TEXT CHECK (end_reason IS NULL OR end_reason IN ('off', 'lapsed', 'restart'))
);
CREATE INDEX idx_gaming_sessions_open ON gaming_sessions (ended_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (136, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'gaming mode (D248)');
