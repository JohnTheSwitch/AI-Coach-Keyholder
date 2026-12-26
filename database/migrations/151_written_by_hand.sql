-- D306 (owner, 2026-12-26): when he last wrote to a wearer himself from the keyholder account, so nobody says a wearer is waiting who has
-- his answer. Only in the owner's database is it filled. `chaster_sent`: a digest of each message the bot sent (never the text), to tell
-- its own messages from his; `chaster_by_hand`: the time of his last message per conversation, never the text.
CREATE TABLE chaster_sent (
    conversation_id TEXT NOT NULL,
    digest          TEXT NOT NULL,
    sent_at         TEXT NOT NULL,
    PRIMARY KEY (conversation_id, digest)
);

CREATE TABLE chaster_by_hand (
    conversation_id TEXT PRIMARY KEY,
    written_at      TEXT NOT NULL
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (151, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'written by hand');
