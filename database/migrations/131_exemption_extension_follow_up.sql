-- 131 (D213, live 2026-12-15: "Can I extend my exemption by a day? It still hurts." was declined because the judge wanted one more answer):
-- the judge's one follow-up question on more time, and the first reason it follows (writer: exemptions/service.py); cleared when ruled.
ALTER TABLE wear_exemptions ADD COLUMN extend_reason TEXT;
ALTER TABLE wear_exemptions ADD COLUMN extend_follow_up TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (131, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'exemptions: the follow-up question on more time (D213)');
