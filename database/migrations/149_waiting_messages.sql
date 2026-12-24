-- =============================================================================
-- 149 (D295, log check 2026-12-24): messages the model could not answer yet were kept in memory only, so a restart dropped them
-- (writer: application/service.py). A row lives until its answer is queued, or until it is too old to answer.
CREATE TABLE waiting_messages (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    text          TEXT NOT NULL,
    chat_context  TEXT,
    received_at   TEXT NOT NULL
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (149, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'waiting messages survive a restart (D295)');
