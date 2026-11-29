-- 102: a release with a partner (owner, 2026-11-29; philosophy 4.4, activity_authorization_technical_design.md, its first slice). The opening
-- itself is a wear_exemptions row (kind 'exemption', decided_by 'partner'), so the opening, the relock check, a late relock and the Penalty
-- Window pause all work as for an exemption. This table holds only what the release cost. Nothing about the partner is stored, ever.
-- Written only by exemptions/service.py; the spend itself is a token_ledger row written by release_engine (in the same transaction).
CREATE TABLE IF NOT EXISTS partner_releases (
    exemption_id       TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL,
    hours              INTEGER NOT NULL CHECK (hours > 0),
    cost               INTEGER NOT NULL CHECK (cost > 0),
    in_penalty_window  INTEGER NOT NULL CHECK (in_penalty_window IN (0, 1)),
    spend_entry_id     TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_partner_releases_user ON partner_releases (user_id, created_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (102, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'Partner releases');
