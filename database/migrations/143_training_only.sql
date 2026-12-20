-- =============================================================================
-- 143 (owner, 2026-12-20, idea 11; step 7 of the approved order): training-only mode while he is unlocked.
-- 1. freeze_periods gets the reason 'training_only' (writer: penalty_engine): the penalty window waits while he is unlocked. The table is
--    rebuilt for its CHECK, every row copied unchanged (the way 048 rebuilt infraction_signals); nothing references it.
-- 2. training_only_periods (writer: training_only/service.py): one row per unlocked stretch.
CREATE TABLE freeze_periods_new (
    id                          TEXT PRIMARY KEY,
    penalty_window_id           TEXT NOT NULL REFERENCES penalty_windows(id),
    started_at                   TEXT NOT NULL,
    ended_at                      TEXT,               -- NULL = this reason is still active
    reason                        TEXT NOT NULL,      -- 'temporary_wear_exemption' | 'emergency_override' | 'partnered_intimacy_authorization' | 'training_only'

    exemption_id                  TEXT,                -- populated ONLY for reason='temporary_wear_exemption'
    authorization_decision_id     TEXT,                -- populated ONLY for reason='partnered_intimacy_authorization'
    expires_at                     TEXT,                -- populated ONLY when the reason carries a policy-driven cap

    end_reason                     TEXT,                -- 'resumed_normally' | 'expired' | NULL while still open

    CHECK (
        (reason = 'temporary_wear_exemption'        AND exemption_id IS NOT NULL AND authorization_decision_id IS NULL) OR
        (reason = 'partnered_intimacy_authorization' AND authorization_decision_id IS NOT NULL AND exemption_id IS NULL) OR
        (reason = 'emergency_override'               AND exemption_id IS NULL AND authorization_decision_id IS NULL) OR
        (reason = 'training_only'                    AND exemption_id IS NULL AND authorization_decision_id IS NULL)
    )
);
INSERT INTO freeze_periods_new (id, penalty_window_id, started_at, ended_at, reason, exemption_id, authorization_decision_id, expires_at, end_reason)
    SELECT id, penalty_window_id, started_at, ended_at, reason, exemption_id, authorization_decision_id, expires_at, end_reason FROM freeze_periods;
DROP TABLE freeze_periods;
ALTER TABLE freeze_periods_new RENAME TO freeze_periods;
CREATE UNIQUE INDEX IF NOT EXISTS idx_freeze_periods_one_open_intimacy_auth
    ON freeze_periods (penalty_window_id)
    WHERE reason = 'partnered_intimacy_authorization' AND ended_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_freeze_periods_window ON freeze_periods(penalty_window_id);
CREATE INDEX IF NOT EXISTS idx_freeze_periods_open ON freeze_periods(penalty_window_id, ended_at);
CREATE INDEX IF NOT EXISTS idx_freeze_periods_auth_decision ON freeze_periods(authorization_decision_id);

CREATE TABLE training_only_periods (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    ended_at      TEXT,
    window_id     TEXT,              -- the penalty window it froze, if one ran
    sessions      INTEGER,           -- set at the end: sessions given while it ran
    verified      INTEGER            -- set at the end: of them verified
);
CREATE UNIQUE INDEX idx_training_only_one_open ON training_only_periods (user_id) WHERE ended_at IS NULL;

INSERT INTO schema_version (version, applied_at, description)
VALUES (143, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'training-only mode (idea 11)');
