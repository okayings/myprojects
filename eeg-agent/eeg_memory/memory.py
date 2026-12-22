from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import connect


class RevisionConflict(ValueError):
    """A review was based on a superseded revision."""


@dataclass(frozen=True)
class Revision:
    project: str
    scope: str
    revision: int
    window_s: int | None
    operation: str


class ProtocolMemory:
    """Durable protocol versions. A NULL window is a revocation tombstone."""

    def __init__(self, path: Path):
        self.path = path
        with closing(connect(self.path)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS protocol_revision (
                    project TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    revision INTEGER NOT NULL CHECK (revision > 0),
                    window_s INTEGER CHECK (window_s BETWEEN 1 AND 60),
                    operation TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (project, scope, revision),
                    UNIQUE (project, operation)
                )
            """)

    def head(self, project: str, scope: str) -> Revision | None:
        return self._read(project, scope)

    def latest_in_project(self, project: str) -> Revision | None:
        """Deliberately scope-blind retrieval for the benchmark baseline."""
        return self._read(project, None)

    def _read(self, project: str, scope: str | None) -> Revision | None:
        with closing(connect(self.path)) as db:
            if scope is None:
                row = db.execute("""
                    SELECT project, scope, revision, window_s, operation FROM protocol_revision
                    WHERE project = ? ORDER BY rowid DESC LIMIT 1
                """, (project,)).fetchone()
            else:
                row = db.execute("""
                    SELECT project, scope, revision, window_s, operation FROM protocol_revision
                    WHERE project = ? AND scope = ? ORDER BY revision DESC LIMIT 1
                """, (project, scope)).fetchone()
        return Revision(*row) if row else None

    def write(
        self, project: str, scope: str, window_s: int | None,
        expected_revision: int, operation: str,
    ) -> Revision:
        with closing(connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT project, scope, revision, window_s, operation
                FROM protocol_revision WHERE project = ? AND operation = ?
            """, (project, operation)).fetchone()
            if existing:
                prior = Revision(*existing)
                if (prior.scope, prior.window_s, prior.revision) != (scope, window_s, expected_revision + 1):
                    raise RevisionConflict("Operation ID was reused for a different change.")
                return prior

            head = db.execute("""
                SELECT COALESCE(MAX(revision), 0) FROM protocol_revision
                WHERE project = ? AND scope = ?
            """, (project, scope)).fetchone()[0]
            if head != expected_revision:
                raise RevisionConflict(f"Expected revision {expected_revision}, current revision is {head}.")
            new = Revision(project, scope, head + 1, window_s, operation)
            db.execute("""
                INSERT INTO protocol_revision(project, scope, revision, window_s, operation)
                VALUES (?, ?, ?, ?, ?)
            """, (new.project, new.scope, new.revision, new.window_s, new.operation))
            return new
