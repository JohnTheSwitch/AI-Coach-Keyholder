-- =============================================================================
-- Migration 116 -- D143 (owner, 2026-12-08: "Both within 30 minutes plus the button")
-- =============================================================================
-- wear_exemptions.appeal_of (writer: exemptions/service.py): on a draft, the declined request it appeals. After a first decline such a
-- draft waits for his next message (within 30 minutes, or after he presses "Add a reason"), which is judged as the one appeal.
-- Nullable: no older row is an appeal draft.
-- =============================================================================

ALTER TABLE wear_exemptions ADD COLUMN appeal_of TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (116, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'exemptions: appeal drafts (D143)');
