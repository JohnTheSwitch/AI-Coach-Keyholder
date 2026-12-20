-- =============================================================================
-- 140 (owner, 2026-12-20, idea 4 as a trial he can switch off; step 4 of the approved order): a verified workout earns a Deep Diver tease
-- session (writer: tease_rewards/service.py). One row per verified session (source_key = "<local date>:<catalog key>").
CREATE TABLE tease_rewards (
    id           TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    source_key   TEXT NOT NULL,
    minutes      INTEGER NOT NULL,
    earned_at    TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    started_at   TEXT,
    ended_at     TEXT,
    status       TEXT NOT NULL CHECK (status IN ('open', 'running', 'played', 'expired')),
    UNIQUE (user_id, source_key)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (140, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'tease rewards (idea 4, trial)');
