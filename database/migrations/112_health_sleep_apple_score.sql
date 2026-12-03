-- =============================================================================
-- 112_health_sleep_apple_score.sql
--
-- Owner, 2026-12-03 ("Could you use my todays and yesterdays sleep score and put it there manually? I don't know when I'll have time to
-- setup the tailscale"): Apple's own Sleep Score for a night, read by Claude from his screenshot (Claude's `sleep-score-record`). When
-- present it is the night's score, instead of the one rebuilt from the export. health_data/ is the only writer. Nullable: no other night has it.
-- =============================================================================

ALTER TABLE health_sleep ADD COLUMN apple_score INTEGER;

INSERT INTO schema_version (version, applied_at, description)
VALUES (112, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'health data: Apple Sleep Score entered by Claude');
