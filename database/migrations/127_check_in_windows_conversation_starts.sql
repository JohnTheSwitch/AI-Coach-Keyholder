-- 127 (D187, D188; owner 2026-12-12: "Yes, that is a brilliant idea").
-- check_in_windows: a wearer's own time of day for their check-ins (local HH:MM), for one whose free evening falls when the bot is off. Written only by
-- supervision/check_in_window.py.
-- conversation_starts: the keyholder writes first once a day, in the wearer's free time. Written only by system/conversation_starter.py.
CREATE TABLE IF NOT EXISTS check_in_windows (
    user_id     TEXT PRIMARY KEY,
    starts      TEXT NOT NULL,
    ends        TEXT NOT NULL,
    reason      TEXT,
    set_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversation_starts (
    user_id     TEXT NOT NULL,
    local_date  TEXT NOT NULL,
    sent_at     TEXT NOT NULL,
    text        TEXT NOT NULL,
    PRIMARY KEY (user_id, local_date)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (127, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'supervision: a wearer''s own check-in hours (D187); the keyholder writes first (D188)');
