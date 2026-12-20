-- =============================================================================
-- 139 (owner, 2026-12-20, idea 8 "clean-streak milestones", step 3 of the approved order; "continue until you're done"): a streak of clean
-- days whose planned full training was done (or came off for plans, health or an exemption), and the milestone bonus a day paid.
-- Writer: system/daily_evaluation.py. NULL on rows from before, and on paused days (they neither extend nor break it).
ALTER TABLE daily_evaluations ADD COLUMN training_streak_after INTEGER;
ALTER TABLE daily_evaluations ADD COLUMN milestone_bonus TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (139, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'training-clean milestones (idea 8)');
