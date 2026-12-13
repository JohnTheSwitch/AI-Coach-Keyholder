-- 129 (D199, owner 2026-12-13: he asked to "send a screenshot of the workout in the app I use"): a screenshot of a finished workout in his app
-- counts like the Chaster photo of the gym. training_screenshots (writer: training/screenshot.py): one row per screenshot that counted, by the hash of its
-- bytes, so the same picture never counts twice.
CREATE TABLE IF NOT EXISTS training_screenshots (
    image_hash        TEXT PRIMARY KEY,
    user_id           TEXT NOT NULL,
    local_date        TEXT NOT NULL,
    outcome           TEXT NOT NULL,
    received_at       TEXT NOT NULL
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (129, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'training: screenshots of a finished workout that counted (D199)');
