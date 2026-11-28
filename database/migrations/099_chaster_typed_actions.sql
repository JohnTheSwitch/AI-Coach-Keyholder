-- 099: the Chaster channel in full (owner, 2026-11-15/28): Chaster chat has no buttons, so a message that would carry buttons is sent with
-- numbered options, and the wearer answers with the number (or the option's words). Written only by messaging/typed_actions.py; the newest
-- message's options replace the older ones.
CREATE TABLE IF NOT EXISTS chaster_typed_actions (
    user_id    TEXT NOT NULL,
    position   INTEGER NOT NULL,
    action_id  TEXT NOT NULL,
    label      TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, position)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (99, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'Chaster typed answers for buttons');
