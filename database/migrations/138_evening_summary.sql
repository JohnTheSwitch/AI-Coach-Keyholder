-- =============================================================================
-- 138 (owner, 2026-12-20, idea 15, step 2 of the approved order): the evening summary at 21:00 (writer: evening_summary/service.py).
-- One row per local day it was sent, so a restart never sends it twice.
CREATE TABLE evening_summaries (
    user_id     TEXT NOT NULL,
    local_date  TEXT NOT NULL,
    sent_at     TEXT NOT NULL,
    folded      INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, local_date)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (138, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'evening summary (idea 15)');
