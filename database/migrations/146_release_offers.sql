-- =============================================================================
-- 146 (D279, owner 2026-12-23): a due release is offered, and the wearer starts it within 12 hours (writer: system/release_offer.py).
-- The token is spent only when it starts. started_at: they pressed; closed_at: opened, ran out, or held after all.
CREATE TABLE release_offers (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    plan_id     TEXT NOT NULL,
    offered_at  TEXT NOT NULL,
    ends_at     TEXT NOT NULL,
    started_at  TEXT,
    closed_at   TEXT,
    outcome     TEXT CHECK (outcome IN ('opened', 'ran_out', 'held'))
);
CREATE UNIQUE INDEX uq_release_offers_one_open ON release_offers(user_id) WHERE closed_at IS NULL;
INSERT INTO schema_version (version, applied_at, description)
VALUES (146, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'release_offers: a due release is offered, the wearer starts it (D279)');
