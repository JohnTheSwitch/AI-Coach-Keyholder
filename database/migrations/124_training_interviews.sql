-- 124: the questions before a wearer's training plan (D170, owner 2026-12-10: "ask him for his equipment and then do a training plan from it"). One row per
-- wearer: when they were asked, and their answers in their own words, for who writes the plan. Written only by custom_tasks/training_interview.py.
CREATE TABLE IF NOT EXISTS training_interviews (
    user_id      TEXT PRIMARY KEY,
    asked_at     TEXT NOT NULL,
    answers      TEXT NOT NULL DEFAULT '',
    answered_at  TEXT,
    declined_at  TEXT
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (124, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'custom_tasks: the questions before a wearer''s training plan (D170)');
