-- 128: a fixed token cost for a coming-while-locked card (D196, owner 2026-12-13: what happened before the rule counts as 1 token, not 2). NULL:
-- the usual rule (release_engine/caged.caged_cost). Written only by infractions/signals.offer_self_report (Claude's `caged-offer`).
ALTER TABLE infraction_signals ADD COLUMN token_cost INTEGER CHECK (token_cost IS NULL OR token_cost IN (1, 2));

INSERT INTO schema_version (version, applied_at, description)
VALUES (128, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'infractions: a fixed token cost for a coming-while-locked card (D196)');
