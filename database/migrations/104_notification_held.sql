-- =============================================================================
-- 104_notification_held.sql
--
-- Owner, 2026-11-30 ("Clock starts on delivery"): when the delivery loop holds a notice for quiet hours, it notes since when, so a
-- detector question or verdict waiting for the morning keeps its full answer / appeal time (infractions/signals.py `_hold_unseen`).
-- Written only by notifications/queue.py. Nullable: older rows were never marked.
-- =============================================================================

ALTER TABLE notifications ADD COLUMN held_since TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (104, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'notifications held for quiet hours');
