-- =============================================================================
-- 142 (owner, 2026-12-20, idea 12 with his own design; step 6 of the approved order): the strictness ratchet (writer: ratchet/service.py).
-- ratchet_state: the current step (0-8). ratchet_weeks: one row per decided week (Monday-Sunday): add or rest week, what was found, the change.
CREATE TABLE ratchet_state (
    user_id       TEXT PRIMARY KEY,
    level         INTEGER NOT NULL DEFAULT 0 CHECK (level BETWEEN 0 AND 8),
    first_week    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE ratchet_weeks (
    user_id       TEXT NOT NULL,
    week_start    TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('add', 'rest')),
    counted       INTEGER NOT NULL,
    clean         INTEGER NOT NULL,
    serious       INTEGER NOT NULL,
    minor         INTEGER NOT NULL,
    short_done    INTEGER NOT NULL,
    training_ok   INTEGER NOT NULL,
    change        INTEGER NOT NULL CHECK (change IN (-1, 0, 1)),
    level_after   INTEGER NOT NULL,
    decided_at    TEXT NOT NULL,
    PRIMARY KEY (user_id, week_start)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (142, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'strictness ratchet (idea 12)');
