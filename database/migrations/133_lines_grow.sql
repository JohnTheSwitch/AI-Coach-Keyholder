-- =============================================================================
-- 133 (D221, Claude under the owner's 2026-12-17 mandate to tighten): owed lines that sit unwritten grow (writer: lines/service.py).
-- progress_at: the last time any of an assignment's lines counted (typed, a sheet photo submitted, a sheet verified). NULL: none since 133.
-- grown: lines added to an assignment because a day passed with no lines written. NULL: never grown.
-- line_growth: one row per evaluated local day that added lines, so a day is charged at most once.
ALTER TABLE line_assignments ADD COLUMN progress_at TEXT;
ALTER TABLE line_assignments ADD COLUMN grown INTEGER;

CREATE TABLE IF NOT EXISTS line_growth (
    user_id            TEXT NOT NULL,
    local_date         TEXT NOT NULL,
    line_assignment_id TEXT NOT NULL,
    added              INTEGER NOT NULL,
    created_at         TEXT NOT NULL,
    PRIMARY KEY (user_id, local_date)
);

INSERT INTO schema_version (version, applied_at, description)
VALUES (133, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), 'lines: owed lines grow on a day with none written (D221)');
