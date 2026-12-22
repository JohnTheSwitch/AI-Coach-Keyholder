-- =============================================================================
-- 145 (D273, owner 2026-12-22): every token needs one full upper-body and one full leg workout (writer: release_engine/token_workouts.py).
-- token_workout_rule: one row per wearer the rule is meant for. In force from the relock after the first release confirmed after armed_at.
-- token_workouts: every verified workout and complete week counted under the rule, once; token_day = the token it was used for.
CREATE TABLE token_workout_rule (
    user_id     TEXT PRIMARY KEY,
    armed_at    TEXT NOT NULL,
    release_at  TEXT,
    started_at  TEXT              -- NULL: not in force yet
);
CREATE TABLE token_workouts (
    ref         TEXT NOT NULL,    -- the obedience task's id, or 'week:<Sunday>'
    user_id     TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('upper', 'legs', 'short', 'week')),
    local_date  TEXT NOT NULL,
    paid_on     TEXT NOT NULL,    -- the evaluated day whose progress it was added to
    amount      TEXT NOT NULL,
    token_day   TEXT,
    PRIMARY KEY (user_id, ref)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (145, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'token_workout_rule, token_workouts: a workout pair per token (D273)');
