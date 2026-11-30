-- =============================================================================
-- 105_training_makeups.sql
--
-- Owner, 2026-11-30 ("Owed make-up session"): a full session that did not happen for an excused reason (no free slot, plans, an
-- exemption) is made up within MAKEUP_DAYS. The make-up is a planned session like any other; `makeup_of` names the local date it
-- makes up. Written only by training/service.py. Nullable: every older row is an ordinary session.
-- =============================================================================

ALTER TABLE training_sessions ADD COLUMN makeup_of TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (105, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'training make-up sessions');
