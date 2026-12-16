"""
One migrated database per test process, copied instead of re-migrated.

Most tests start from a fresh database with every migration in
`database/migrations/` applied. Running all of them takes about 0.3 s,
which was most of the suite's run time. `apply_all_migrations(core)`
gives the same result by copying a template that was migrated once, the
normal way, with SQLite's backup API. A database that already has tables
is migrated file by file as before, so nothing that depends on the
existing contents changes. The template is rebuilt if a migration file
changes during the run.

Tests that check a migration itself (a partial chain, an upgrade from an
old version) keep their own loops and don't use this.
"""

from __future__ import annotations

import sqlite3
import tempfile
from pathlib import Path

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "database" / "migrations"
_template: dict[str, object] = {}


def _files() -> list[Path]:
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def _run_each(conn: sqlite3.Connection) -> None:
    for path in _files():
        conn.executescript(path.read_text(encoding="utf-8"))


def template() -> tuple[Path, list[int]]:
    """The migrated template for this process, built on first use."""
    signature = tuple((p.name, p.stat().st_mtime_ns) for p in _files())
    if _template.get("signature") != signature:
        path = Path(tempfile.mkdtemp(prefix="migrated_template_")) / "template.db"
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            _run_each(conn)
            conn.commit()
        finally:
            conn.close()
        versions = [int(p.name.split("_")[0]) for p in _files()]
        _template.update(signature=signature, path=path, versions=versions)
    return _template["path"], list(_template["versions"])  # type: ignore[arg-type]


def copy_into(conn: sqlite3.Connection) -> list[int] | None:
    """Copy the template into an empty database; None if it isn't empty."""
    if conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
        return None
    path, versions = template()
    source = sqlite3.connect(path)
    try:
        source.backup(conn)
    finally:
        source.close()
    return versions


def apply_all_migrations(core) -> None:
    """Every migration applied to `core`'s database (an infrastructure Database)."""
    with core.raw_connection() as conn:
        if copy_into(conn) is None:
            _run_each(conn)
