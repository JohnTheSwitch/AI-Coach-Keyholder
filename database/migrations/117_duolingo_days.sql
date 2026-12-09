-- =============================================================================
-- Migration 117 -- D148 (owner, 2026-12-08: "I am currently on streak 8 and would be eager to incorporate it into the system"; chose
-- +0.05 a day, nothing lost on a missed day, a reminder at 20:00)
-- =============================================================================
-- duolingo_days (writer: learning/duolingo.py): one row per local day his Duolingo streak screenshot counted, with the streak it showed.
-- =============================================================================

CREATE TABLE IF NOT EXISTS duolingo_days (
    user_id      TEXT NOT NULL,
    local_date   TEXT NOT NULL,
    streak       INTEGER NOT NULL,
    received_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, local_date)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (117, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'learning: Duolingo streak days (D148)');
