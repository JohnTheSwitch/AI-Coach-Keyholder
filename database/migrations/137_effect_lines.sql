-- =============================================================================
-- 137 (owner, 2026-12-20, policy 2: "what would push me most to workout more or behave better is seeing directly how my decisions effect
-- things"): the effects record. One row per consequence, with its cause (writer: effects/service.py). Rows without effect_text name the cause
-- only. told_at: when the effect line went out in the DM.
CREATE TABLE effect_lines (
    id               TEXT PRIMARY KEY,
    user_id          TEXT NOT NULL,
    cause_key        TEXT NOT NULL,
    cause_text       TEXT,
    effect_text      TEXT,
    source_event_id  TEXT NOT NULL UNIQUE,
    occurred_at      TEXT NOT NULL,
    told_at          TEXT
);
CREATE INDEX idx_effect_lines_cause ON effect_lines (cause_key);
CREATE INDEX idx_effect_lines_untold ON effect_lines (told_at, occurred_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (137, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'effects record (policy 2)');
