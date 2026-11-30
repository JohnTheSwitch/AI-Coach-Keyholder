-- =============================================================================
-- 107_tamper_more_history.sql
--
-- Owner, 2026-11-30 (brat gaps): the tamper watch fingerprints more of what the bot keeps (tokens, findings, incidents, lines, tasks), so a
-- change made to them while the bot was off is noticed. Written only by tamper_watch/service.py. Nullable: filled at the next snapshot.
-- =============================================================================

ALTER TABLE tamper_watch_state ADD COLUMN extra_json TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (107, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'tamper watch: more history fingerprinted');
