"""Versioned operator observations scoped to the registered recording session."""

import json
from typing import Annotated
from uuid import uuid4

from pydantic import AwareDatetime, Field, field_validator

from .contracts import ContractModel, Identifier
from .delegation_store import encoded, timestamp
from .memory import RevisionConflict


class ClinicianUpdate(ContractModel):
    operation: Identifier
    expected_revision: int = Field(ge=0)
    note: str = Field(min_length=1, max_length=1200)
    occurred_at: Annotated[AwareDatetime, Field(strict=False)] | None = None
    supersedes: Identifier | None = None

    @field_validator("note")
    @classmethod
    def validate_note(cls, value):
        if not value.strip():
            raise ValueError("State note must contain text.")
        return value.strip()


class WindowChange(ClinicianUpdate):
    start_s: int = Field(ge=0)
    window_s: int = Field(ge=1, le=60)


class ClinicianStore:
    def __init__(self, connect, project):
        self.connect = connect
        self.project = project
        with connect() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS subject_state_events (
                project TEXT NOT NULL, record TEXT NOT NULL, revision INTEGER NOT NULL,
                operation TEXT NOT NULL, request TEXT NOT NULL, event TEXT NOT NULL,
                PRIMARY KEY(project, record, revision), UNIQUE(project, record, operation));
                CREATE TABLE IF NOT EXISTS run_context (
                    run_id TEXT PRIMARY KEY REFERENCES jobs(id), revision INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS run_reanalysis (
                    run_id TEXT PRIMARY KEY REFERENCES jobs(id), root_run_id TEXT NOT NULL,
                    parent_run_id TEXT NOT NULL, event_id TEXT NOT NULL UNIQUE, revision INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS reanalysis_root ON run_reanalysis(root_run_id, revision DESC);""")

    def _head(self, db, record):
        head = db.execute("SELECT revision,event FROM subject_state_events WHERE project=? AND record=? "
                          "ORDER BY revision DESC LIMIT 1", (self.project, record)).fetchone()
        return {"record": record, "revision": head["revision"] if head else 0,
                "event": json.loads(head["event"]) if head else None}

    def append(self, record, update, actor):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            event = self.append_event(db, record, update, actor)
            db.commit()
        return event

    def existing_event(self, db, record, update, parent_run_id=None):
        request = update.model_dump(mode="json")
        if parent_run_id:
            request["parent_run_id"] = parent_run_id
        payload = encoded(request)
        existing = db.execute("SELECT request,event FROM subject_state_events WHERE project=? AND record=? AND operation=?",
                              (self.project, record, update.operation)).fetchone()
        if existing and existing["request"] != payload:
            raise RevisionConflict("Operation already names a different state update.")
        return (json.loads(existing["event"]) if existing else None), payload

    def append_event(self, db, record, update, actor, parent_run_id=None):
        existing, payload = self.existing_event(db, record, update, parent_run_id)
        if existing:
            return existing
        head = self._head(db, record)
        if head["revision"] != update.expected_revision:
            raise RevisionConflict(f"State changed. Current revision is {head['revision']}.")
        if update.supersedes and (head["event"] is None or head["event"]["event_id"] != update.supersedes):
            raise RevisionConflict("A correction must reference this session's current event.")
        now = timestamp()
        event = {"event_id": "state-" + uuid4().hex, "project": self.project, "record": record,
                 "revision": head["revision"] + 1, "operation": update.operation, "author": actor,
                 "note": update.note, "supersedes": update.supersedes, "recorded_at": now,
                 "occurred_at": update.occurred_at.isoformat() if update.occurred_at else now,
                 "effective_from": now, "kind": "correction" if update.supersedes else "observation"}
        if parent_run_id:
            event.update(kind="analysis_window_changed", parent_run_id=parent_run_id,
                         window={"start_s": update.start_s, "end_s": update.start_s + update.window_s})
        db.execute("INSERT INTO subject_state_events VALUES (?,?,?,?,?,?)",
                   (self.project, record, event["revision"], update.operation, payload, encoded(event)))
        return event

    def current(self, record):
        with self.connect() as db:
            return self._head(db, record)

    def events(self, record, after):
        with self.connect() as db:
            rows = db.execute("SELECT event FROM subject_state_events WHERE project=? AND record=? AND revision>? "
                              "ORDER BY revision LIMIT 101", (self.project, record, after)).fetchall()
        events = [json.loads(row["event"]) for row in rows[:100]]
        return {"events": events, "next_cursor": events[-1]["revision"] if events else after,
                "has_more": len(rows) > 100}

    def bind(self, db, record, run_id):
        db.execute("INSERT INTO run_context VALUES (?,?)", (run_id, self._head(db, record)["revision"]))

    def for_run(self, record, run_id):
        with self.connect() as db:
            db.execute("BEGIN")
            head = self._head(db, record)
            row = db.execute("SELECT revision FROM run_context WHERE run_id=?", (run_id,)).fetchone()
            chain = self.lineage(db, run_id)
        return (row["revision"] if row else 0), head, chain

    def lineage(self, db, run_id):
        current = db.execute("SELECT * FROM run_reanalysis WHERE run_id=?", (run_id,)).fetchone()
        root = current["root_run_id"] if current else run_id
        newest = db.execute("SELECT run_id FROM run_reanalysis WHERE root_run_id=? ORDER BY revision DESC LIMIT 1",
                            (root,)).fetchone()
        return {"root_run_id": root, "latest_run_id": newest["run_id"] if newest else run_id,
                "parent_run_id": current["parent_run_id"] if current else None,
                "trigger_event_id": current["event_id"] if current else None}
