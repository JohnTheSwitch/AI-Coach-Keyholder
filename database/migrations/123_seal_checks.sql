-- 123: the numbered seal on a wearer's backup key (D168, owner 2026-12-10). One row per wearer: the number they confirmed, the two words for the next
-- photo, and the question that is open. Never a picture. Nothing here is an infraction. Written only by system/seal_check.py.
CREATE TABLE IF NOT EXISTS seal_checks (
    user_id     TEXT PRIMARY KEY,
    number      TEXT,
    first_at    TEXT,
    checked_at  TEXT,
    words       TEXT,
    words_at    TEXT,
    reread      TEXT,
    ask_id      TEXT,
    ask_kind    TEXT CHECK (ask_kind IN ('first', 'changed', 'missing', 'open')),
    ask_number  TEXT
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (123, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'system: the numbered seal on a wearer''s backup key (D168)');
