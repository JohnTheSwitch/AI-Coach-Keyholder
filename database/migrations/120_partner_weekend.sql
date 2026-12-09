-- 120: a free partner weekend (D153, owner 2026-12-09). For a wearer whose weekend with their partner must be assured, a partner release from
-- Friday 17:00 to Sunday night (their own time zone) costs nothing, also during a Penalty Window; at other times it is paid as before (102).
-- Written only by exemptions/service.py. Nothing about the partner is stored, ever.
CREATE TABLE IF NOT EXISTS partner_weekend (
    user_id     TEXT PRIMARY KEY,
    is_on       INTEGER NOT NULL CHECK (is_on IN (0, 1)),
    changed_at  TEXT NOT NULL
);

-- A free release: partner_releases (102) requires a cost and a spend, so free ones are kept here.
CREATE TABLE IF NOT EXISTS partner_free_releases (
    exemption_id       TEXT PRIMARY KEY,
    user_id            TEXT NOT NULL,
    hours              INTEGER NOT NULL CHECK (hours > 0),
    in_penalty_window  INTEGER NOT NULL CHECK (in_penalty_window IN (0, 1)),
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_partner_free_releases_user ON partner_free_releases (user_id, created_at);

INSERT INTO schema_version (version, applied_at, description)
VALUES (120, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'exemptions: free partner weekend switch and free partner releases (D153)');
