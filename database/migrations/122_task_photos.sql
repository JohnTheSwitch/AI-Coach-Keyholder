-- 122: whether a wearer's tasks need a photo (D162, owner 2026-12-10: "Just turn off picture verification for him"). Without a row they do, as
-- before. Off: the Chaster task asks for no picture and nothing goes to the community vote; the wearer marks it as done and is believed.
-- Written only by obedience/service.py (CLI `tenants task-photos`).
CREATE TABLE IF NOT EXISTS task_photos (
    user_id     TEXT PRIMARY KEY,
    is_on       INTEGER NOT NULL CHECK (is_on IN (0, 1)),
    changed_at  TEXT NOT NULL
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (122, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'obedience: per-wearer switch for photos of tasks (D162)');
