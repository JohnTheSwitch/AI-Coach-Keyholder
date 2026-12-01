-- =============================================================================
-- 109_claude_commands.sql
--
-- Owner, 2026-12-01 ("Make yourself tools to control and correct things in the system, so you can do things without building a one time
-- exception for that. Just make yourself something like an api"): commands from Claude's review, queued by `cli claude run` and carried
-- out by the running bot with its own services (claude_ops/, the only writer). Append-only apart from the outcome columns.
-- =============================================================================

CREATE TABLE IF NOT EXISTS claude_commands (
    id          TEXT PRIMARY KEY,
    command     TEXT NOT NULL,
    args_json   TEXT NOT NULL,
    reason      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'refused', 'failed')),
    result      TEXT,
    created_at  TEXT NOT NULL,
    done_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_claude_commands_status ON claude_commands(status, created_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (109, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'claude commands: corrections from Claude''s review, carried out by the bot');
