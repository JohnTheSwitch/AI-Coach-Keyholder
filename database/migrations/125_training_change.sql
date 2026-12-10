-- 125: a wearer asked for changes to the training plan they were sent (D172, owner 2026-12-10); their next words are kept as what to change. Written only by
-- custom_tasks/training_interview.py.
ALTER TABLE training_interviews ADD COLUMN change_asked_at TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (125, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'custom_tasks: changes a wearer wants in their training plan (D172)');
