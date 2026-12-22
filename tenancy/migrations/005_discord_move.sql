-- =============================================================================
-- Platform database, migration 005 -- D275 (owner, 2026-12-23): a wearer who joined over Chaster continues on Discord
-- =============================================================================
-- `moved_to_discord_at`: this wearer joined over Chaster and later proved a Discord account of theirs. Their Chaster account stays who they
-- are for the lock; Discord is where they talk. `discord_moves` holds the one-time codes (only as a hash), one open code per tenant.
-- =============================================================================

ALTER TABLE tenants ADD COLUMN moved_to_discord_at TEXT;

CREATE TABLE discord_moves (
    tenant_id  TEXT PRIMARY KEY REFERENCES tenants(id),
    code_hash  TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (5, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'platform: tenants.moved_to_discord_at, discord_moves');
