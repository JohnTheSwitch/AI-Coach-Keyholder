-- D299 (owner, 2026-12-25): the protocol ladder becomes a one-year program of 25 steps (protocol/service.py). The thank-you, title and
-- reflection rungs are gone; whoever was past "ask properly" goes on from there. `protocol_draws`: the monthly draw, one row a month.
CREATE TABLE protocol_ladder_new (
    user_id      TEXT PRIMARY KEY,
    rung         INTEGER NOT NULL CHECK (rung BETWEEN 1 AND 25),
    rung_since   TEXT NOT NULL,
    next_at      TEXT,
    window_seen  INTEGER NOT NULL DEFAULT 0,
    finished_at  TEXT,
    created_at   TEXT NOT NULL
);
INSERT INTO protocol_ladder_new (user_id, rung, rung_since, next_at, window_seen, created_at)
    SELECT user_id, MIN(rung, 2), rung_since, CASE WHEN rung = 1 THEN next_at END, window_seen, created_at FROM protocol_ladder;
DROP TABLE protocol_ladder;
ALTER TABLE protocol_ladder_new RENAME TO protocol_ladder;

CREATE TABLE protocol_draws (
    user_id     TEXT NOT NULL,
    month       TEXT NOT NULL,
    offered_at  TEXT NOT NULL,
    drawn_at    TEXT,
    drawn_on    TEXT,
    card        TEXT CHECK (card IS NULL OR card IN ('progress', 'free_sunday', 'long_pose')),
    reward      TEXT,
    PRIMARY KEY (user_id, month)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (150, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'year program');
