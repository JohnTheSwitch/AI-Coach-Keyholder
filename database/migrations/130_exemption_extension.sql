-- 130 (D212, owner 2026-12-15: "I want to extend the wear exemption"): "I need longer" on a running exemption. While the wearer is asked why,
-- the extra hours wait here (writer: exemptions/service.py); both are cleared when the judge has ruled.
ALTER TABLE wear_exemptions ADD COLUMN extend_hours INTEGER;
ALTER TABLE wear_exemptions ADD COLUMN extend_asked_at TEXT;

INSERT INTO schema_version (version, applied_at, description)
VALUES (130, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'exemptions: more time asked for on a running exemption (D212)');
