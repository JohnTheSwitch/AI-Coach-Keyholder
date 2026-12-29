-- =============================================================================
-- 153 (D315, owner 2026-12-29): a day a wearer said beforehand they would be out (writer: supervision/day_out.py). back_at: when they wrote they were back.
CREATE TABLE days_out (
    user_id     TEXT NOT NULL,
    local_date  TEXT NOT NULL,
    told_at     TEXT NOT NULL,
    back_at     TEXT,
    PRIMARY KEY (user_id, local_date)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (153, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'days out (D315)');
