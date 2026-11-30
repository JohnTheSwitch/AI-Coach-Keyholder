-- =============================================================================
-- 108_audit_log.sql
--
-- Owner, 2026-11-30: append-only audit records (audit_log/service.py, its only writer): owner CLI commands that change something, and the
-- stretches the bot was off. Fingerprinted by the tamper watch.
-- =============================================================================

CREATE TABLE IF NOT EXISTS operator_actions (
    id          TEXT PRIMARY KEY,
    command     TEXT NOT NULL,
    argv_json   TEXT NOT NULL,
    exit_code   INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_operator_actions_at ON operator_actions(created_at);

CREATE TABLE IF NOT EXISTS bot_downtime (
    id               TEXT PRIMARY KEY,
    down_since       TEXT NOT NULL,
    back_at          TEXT NOT NULL,
    minutes          INTEGER NOT NULL,
    deadlines_moved  INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_bot_downtime_back ON bot_downtime(back_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (108, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'audit log: owner commands and bot downtime');
