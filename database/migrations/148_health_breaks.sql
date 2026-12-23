-- =============================================================================
-- 148 (D290, owner 2026-12-23): a health break: tasks, workouts and photo check-ins are off while something hurts (writer: health_break/service.py).
-- what: what hurts, in a word. until: when it ends by itself. asked_at: when "How is it?" went out for the current period.
CREATE TABLE health_breaks (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    what        TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    until       TEXT NOT NULL,
    asked_at    TEXT,
    ended_at    TEXT,
    end_reason  TEXT CHECK (end_reason IS NULL OR end_reason IN ('better', 'lapsed'))
);
CREATE INDEX idx_health_breaks_user ON health_breaks (user_id, ended_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (148, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'health breaks (D290)');
