-- =============================================================================
-- 111_health_sleep_awake.sql
--
-- Owner, 2026-12-02 (his Apple Watch "Sleep Score": duration 50, bedtime 30, interruptions 20): the night's time awake, so the sleep bonus can
-- score interruptions too. health_data/ is the only writer. Nullable: older nights never had it.
-- =============================================================================

ALTER TABLE health_sleep ADD COLUMN awake_hours REAL;

INSERT INTO schema_version (version, applied_at, description)
VALUES (111, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'health data: time awake in a night');
