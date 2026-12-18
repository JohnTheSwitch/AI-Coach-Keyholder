-- =============================================================================
-- 135 (D238, owner 2026-12-18: "Yes, build it"): "Plug instead", a third way to pay owed lines: the Deep Diver worn while the bot runs it,
-- 2 minutes per line, at most 90 minutes a session, one session a day, the plug base photographed in a Chaster task (writer: lines/service.py).
-- line_assignments is rebuilt only to widen the mode CHECK (new value 'plug'); every row is copied, and four nullable columns are added:
-- plug_target_seconds: the session's length for the current plug task. plug_seconds: what the toy has played for it so far (pauses excluded).
-- plug_finished_at: the session ended (time up or Stop). plug_day: the local date the current plug session reached the toy. NULL: none.
CREATE TABLE line_assignments_new (
    id             TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL,
    incident_id    TEXT NOT NULL UNIQUE,
    rule_group_id  TEXT,
    sentence       TEXT NOT NULL,
    required       INTEGER NOT NULL CHECK (required > 0),
    done           INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL CHECK (status IN ('open', 'done')),
    created_at     TEXT NOT NULL,
    completed_at   TEXT,
    lock_id TEXT, task_id TEXT, task_assigned_at TEXT, review_status TEXT,
    mode TEXT CHECK (mode IS NULL OR mode IN ('swats', 'request', 'plug')),
    mode_chosen_at TEXT, request_why TEXT, request_better TEXT, withdrawn_at TEXT, progress_at TEXT, grown INTEGER,
    plug_target_seconds INTEGER, plug_seconds REAL, plug_finished_at TEXT, plug_day TEXT
);
INSERT INTO line_assignments_new (id, user_id, incident_id, rule_group_id, sentence, required, done, status, created_at, completed_at, lock_id,
                                  task_id, task_assigned_at, review_status, mode, mode_chosen_at, request_why, request_better, withdrawn_at,
                                  progress_at, grown)
SELECT id, user_id, incident_id, rule_group_id, sentence, required, done, status, created_at, completed_at, lock_id, task_id, task_assigned_at,
       review_status, mode, mode_chosen_at, request_why, request_better, withdrawn_at, progress_at, grown FROM line_assignments;
DROP TABLE line_assignments;
ALTER TABLE line_assignments_new RENAME TO line_assignments;
CREATE INDEX idx_line_assignments_open ON line_assignments (user_id, status);

INSERT INTO schema_version (version, applied_at, description)
VALUES (135, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'lines: plug instead (D238)');
