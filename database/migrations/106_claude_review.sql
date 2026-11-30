-- =============================================================================
-- 106_claude_review.sql
--
-- Owner, 2026-11-30 (brat gaps): a detector finding Claude reviews instead of the wearer or the local model. `claude_review` says why:
-- 'late_health' (the health button after he owned up or lost: cleared at once, then reviewed), 'unjudged' (the model could not judge his
-- answer for JUDGE_GIVE_UP). Written only by infractions/signals.py. Nullable: every older row is an ordinary finding.
-- =============================================================================

ALTER TABLE infraction_signals ADD COLUMN claude_review TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (106, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'Claude review of findings');
