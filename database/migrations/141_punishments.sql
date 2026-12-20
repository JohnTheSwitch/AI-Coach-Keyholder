-- =============================================================================
-- 141 (owner, 2026-12-20, idea 1 as a trial he can switch off; step 5 of the approved order): punishments the keyholder chooses
-- (writer: punishments/service.py). One row per incident it decided for; toy-free days from penalty windows.
CREATE TABLE punishment_choices (
    incident_id  TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('lines', 'kneel', 'corner')),
    minutes      INTEGER,
    chosen_at    TEXT NOT NULL,
    task_id      TEXT
);
CREATE INDEX idx_punishment_choices_user ON punishment_choices (user_id, chosen_at);

CREATE TABLE toy_free_days (
    user_id      TEXT NOT NULL,
    local_date   TEXT NOT NULL,
    incident_id  TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    PRIMARY KEY (user_id, local_date)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (141, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'keyholder-chosen punishments (idea 1, trial)');
