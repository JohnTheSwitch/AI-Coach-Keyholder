-- =============================================================================
-- Migration 113 -- single-account mode (owner, 2026-12-05: "other people installing this on their own pc can use their own chaster account
-- and don't have to have a second one"; he chose "Own account + permissions")
-- =============================================================================
-- 1. single_account_checks (writer: chaster_execution/single_account_check.py): each run of `python -m cli single-account-check`, the live
--    freeze-and-unfreeze test on a TEST self-lock that must pass before the bot acts on a lock through the wearer's own account.
-- 2. infraction_signals is rebuilt only to widen the kind CHECK (new kind self_unfreeze: he unfroze his own lock and the bot did not);
--    every row and column is copied unchanged, including claude_review (migration 106).
-- =============================================================================

CREATE TABLE IF NOT EXISTS single_account_checks (
    id                  TEXT PRIMARY KEY,
    account_user_id     TEXT NOT NULL,
    chaster_account_id  TEXT,
    lock_id             TEXT NOT NULL,
    outcome             TEXT NOT NULL CHECK (outcome IN ('passed', 'failed', 'refused')),
    detail              TEXT NOT NULL,
    steps_json          TEXT NOT NULL,
    created_at          TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_single_account_checks_account ON single_account_checks(account_user_id, outcome);

CREATE TABLE infraction_signals_new (
    id                      TEXT PRIMARY KEY,
    user_id                 TEXT NOT NULL,
    kind                    TEXT NOT NULL CHECK (kind IN ('hygiene_duration', 'hygiene_frequency', 'lock_claim', 'exemption_overrun', 'photo_rejected',
                                                          'checkin_noncompliance', 'self_report_hygiene',
                                                          'exemption_override', 'proof_failed', 'contradiction', 'relock_picture_missing',
                                                          'obedience_missed', 'health_claim', 'release_window_overrun', 'tampering', 'caged_orgasm',
                                                          'self_unfreeze')),
    subject_id              TEXT NOT NULL,
    trust_domain            TEXT NOT NULL,
    detail                  TEXT NOT NULL,
    status                  TEXT NOT NULL CHECK (status IN ('waiting', 'judging', 'decided', 'cleared', 'open', 'confirmed', 'dismissed', 'offered')),
    review_after            TEXT NOT NULL,
    incident_id             TEXT NOT NULL,
    incident_registered_at  TEXT,
    cleared_reason          TEXT,
    created_at              TEXT NOT NULL,
    decided_at              TEXT,
    facts                   TEXT,
    window_start            TEXT,
    window_end              TEXT,
    explanation             TEXT,
    explanation_at          TEXT,
    follow_up               TEXT,
    follow_up_asked_at      TEXT,
    follow_up_at            TEXT,
    appeal                  TEXT,
    appealed_at             TEXT,
    awaiting                TEXT CHECK (awaiting IS NULL OR awaiting IN ('explanation', 'follow_up', 'appeal')),
    awaiting_since          TEXT,
    verdict                 TEXT CHECK (verdict IS NULL OR verdict IN ('explained', 'unclear', 'not_explained', 'silence', 'self_reported')),
    verdict_reason          TEXT,
    judged_at               TEXT,
    judge_pending_since     TEXT,
    confirm_after           TEXT,
    rule_group_id           TEXT,
    admitted                INTEGER CHECK (admitted IS NULL OR admitted IN (0, 1)),
    claude_review           TEXT,
    UNIQUE (kind, subject_id)
);

INSERT INTO infraction_signals_new (id, user_id, kind, subject_id, trust_domain, detail, status, review_after, incident_id, incident_registered_at, cleared_reason,
                                    created_at, decided_at, facts, window_start, window_end, explanation, explanation_at, follow_up, follow_up_asked_at,
                                    follow_up_at, appeal, appealed_at, awaiting, awaiting_since, verdict, verdict_reason, judged_at, judge_pending_since,
                                    confirm_after, rule_group_id, admitted, claude_review)
SELECT id, user_id, kind, subject_id, trust_domain, detail, status, review_after, incident_id, incident_registered_at, cleared_reason,
       created_at, decided_at, facts, window_start, window_end, explanation, explanation_at, follow_up, follow_up_asked_at,
       follow_up_at, appeal, appealed_at, awaiting, awaiting_since, verdict, verdict_reason, judged_at, judge_pending_since,
       confirm_after, rule_group_id, admitted, claude_review
FROM infraction_signals;

DROP TABLE infraction_signals;
ALTER TABLE infraction_signals_new RENAME TO infraction_signals;
CREATE INDEX IF NOT EXISTS idx_infraction_signals_status ON infraction_signals(status, review_after);
CREATE INDEX IF NOT EXISTS idx_infraction_signals_incident ON infraction_signals(incident_id);

INSERT INTO schema_version (version, applied_at, description)
VALUES (113, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'single-account mode: test-lock checks, self_unfreeze signal kind');
