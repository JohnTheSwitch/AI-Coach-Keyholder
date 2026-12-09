-- =============================================================================
-- Migration 119 -- D152 (owner, 2026-12-09: "I want the system to be highly adaptable to different people's kinks"; he chose a kink
-- profile and a shared catalogue)
-- =============================================================================
-- kink_profile (writer: kinks/service.py): per wearer and kink area, love / like / maybe / limit. Only love and like areas give tasks.
-- kink_task_rejections (writer: kinks/service.py): catalogue tasks the wearer said never again to; never given while the row exists.
-- =============================================================================

CREATE TABLE IF NOT EXISTS kink_profile (
    user_id     TEXT NOT NULL,
    area        TEXT NOT NULL,
    level       TEXT NOT NULL CHECK (level IN ('love', 'like', 'maybe', 'limit')),
    changed_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, area)
);

CREATE TABLE IF NOT EXISTS kink_task_rejections (
    user_id      TEXT NOT NULL,
    task_key     TEXT NOT NULL,
    rejected_at  TEXT NOT NULL,
    PRIMARY KEY (user_id, task_key)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (119, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'kinks: kink profile and rejected catalogue tasks (D152)');
