"""I04 authoritative experience lifecycle; MemOS is the derived retrieval index."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator

from .contracts import ContractModel, Identifier, Role, Text
from .delegation_store import TaskStore, encoded, fingerprint
from .memory import RevisionConflict


class MemoryScope(ContractModel):
    project: Identifier
    subject_id: Identifier | None = None
    family: Text
    model_version: Text
    recipe: Text

    def partition(self, role):
        return fingerprint([self.model_dump(mode="json"), role])


class MemorySource(ContractModel):
    store_id: Identifier
    project: Identifier
    thread: Identifier
    kind: Literal["artifact", "evidence", "plan", "call"]
    ref_id: Identifier
    checksum: str = Field(pattern=r"^[a-f0-9]{64}$")


class Experience(ContractModel):
    memory_id: Identifier
    operation_id: Text
    scope: MemoryScope
    roles: tuple[Role, ...] = Field(min_length=1, max_length=4)
    kind: Literal["event", "strategy", "model_observation"]
    text: str = Field(min_length=1, max_length=1200)
    sources: tuple[MemorySource, ...] = Field(min_length=1, max_length=8)
    event_time: AwareDatetime
    valid_until: AwareDatetime | None = None
    supersedes: Identifier | None = None
    source_kind: Literal["tool_event", "rule_candidate", "model_candidate", "user_correction"]

    @model_validator(mode="after")
    def source_scope(self):
        if any(s.project != self.scope.project for s in self.sources):
            raise ValueError("Experience cannot cite another project.")
        if len(set(self.roles)) != len(self.roles):
            raise ValueError("Memory roles must be distinct.")
        if self.valid_until and self.valid_until <= self.event_time:
            raise ValueError("Memory validity must be positive.")
        # Do not silently turn tool/model notes into procedural authority.
        if self.kind == "strategy" and self.source_kind == "tool_event":
            raise ValueError("Strategies must be proposed and reviewed.")
        return self


class ExperienceStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS experiences (
                    memory_id TEXT PRIMARY KEY, project TEXT, operation_id TEXT, payload TEXT,
                    checksum TEXT, state TEXT, UNIQUE(project,operation_id));
                CREATE TABLE IF NOT EXISTS memory_index (
                    memory_id TEXT, role TEXT, partition TEXT, state TEXT, refs TEXT, error TEXT,
                    PRIMARY KEY(memory_id,role));
                CREATE TABLE IF NOT EXISTS memory_history (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, memory_id TEXT, operation TEXT,
                    action TEXT, detail TEXT, at TEXT, UNIQUE(memory_id,operation));
            """)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _history(db, memory_id, operation, action, detail):
        prior = db.execute("SELECT action,detail FROM memory_history WHERE memory_id=? AND operation=?",
                           (memory_id, operation)).fetchone()
        if prior:
            if (prior["action"], prior["detail"]) != (action, encoded(detail)):
                raise RevisionConflict("Memory operation was reused for a different change.")
            return
        db.execute("INSERT INTO memory_history(memory_id,operation,action,detail,at) VALUES(?,?,?,?,?)",
                   (memory_id, operation, action, encoded(detail), datetime.now(timezone.utc).isoformat()))

    def add(self, event):
        payload = event.model_dump(mode="json")
        state = "proposed" if event.kind == "strategy" or event.source_kind in {"model_candidate", "user_correction"} else "active"
        with self.transaction() as db:
            old = db.execute("SELECT * FROM experiences WHERE memory_id=? OR (project=? AND operation_id=?)",
                             (event.memory_id, event.scope.project, event.operation_id)).fetchone()
            if old:
                if old["payload"] != encoded(payload):
                    raise RevisionConflict("Experience identity or operation content conflict.")
                return old["memory_id"]
            db.execute("INSERT INTO experiences VALUES(?,?,?,?,?,?)", (
                event.memory_id, event.scope.project, event.operation_id, encoded(payload), fingerprint(payload), state,
            ))
            for role in event.roles:
                db.execute("INSERT INTO memory_index VALUES(?,?,?,'pending','[]',NULL)",
                           (event.memory_id, role, event.scope.partition(role)))
            self._history(db, event.memory_id, "create", state, {})
        return event.memory_id

    def get(self, memory_id):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM experiences WHERE memory_id=?", (memory_id,)).fetchone()
            if row is None:
                raise KeyError("Experience not found.")
            data = dict(row)
            if fingerprint(json.loads(row["payload"])) != row["checksum"]:
                raise ValueError("Experience checksum mismatch.")
            data["event"] = Experience.model_validate_json(row["payload"])
            return data

    def all(self, project):
        with self.transaction() as db:
            ids = [r[0] for r in db.execute("SELECT memory_id FROM experiences WHERE project=? ORDER BY rowid", (project,))]
        return [self.get(memory_id) for memory_id in ids]

    def transition(self, memory_id, action, operation, reason=""):
        if action not in {"approve", "revoke"}:
            raise ValueError("Unknown memory lifecycle action.")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM experiences WHERE memory_id=?", (memory_id,)).fetchone()
            if not row:
                raise KeyError("Experience not found.")
            prior = db.execute("SELECT action,detail FROM memory_history WHERE memory_id=? AND operation=?",
                               (memory_id, operation)).fetchone()
            if prior:
                if prior["action"] != action or prior["detail"] != encoded({"reason": reason}):
                    raise RevisionConflict("Memory lifecycle operation conflict.")
                return
            event = Experience.model_validate_json(row["payload"])
            if action == "approve" and row["state"] != "proposed":
                raise RevisionConflict("Only a proposed experience can be approved.")
            target = "active" if action == "approve" else "revoked"
            db.execute("UPDATE experiences SET state=? WHERE memory_id=?", (target, memory_id))
            self._history(db, memory_id, operation, action, {"reason": reason})
            if action == "approve" and event.supersedes:
                old = db.execute("SELECT project,state FROM experiences WHERE memory_id=?", (event.supersedes,)).fetchone()
                if not old or old["project"] != event.scope.project:
                    raise RevisionConflict("Correction must supersede an experience in the same project.")
                db.execute("UPDATE experiences SET state='superseded' WHERE memory_id=?", (event.supersedes,))
                self._history(db, event.supersedes, "superseded/"+memory_id, "superseded", {"by": memory_id})

    def index_rows(self, memory_id=None):
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM memory_index"+(" WHERE memory_id=?" if memory_id else ""),
                              (memory_id,) if memory_id else ()).fetchall()
            return [{**dict(r), "refs": json.loads(r["refs"])} for r in rows]

    def index_result(self, memory_id, role, *, refs=None, error=None):
        with self.transaction() as db:
            if error is not None:
                db.execute("UPDATE memory_index SET state='pending',error=? WHERE memory_id=? AND role=?",
                           (error[:300], memory_id, role))
            else:
                db.execute("UPDATE memory_index SET state='indexed',refs=?,error=NULL WHERE memory_id=? AND role=?",
                           (encoded(refs), memory_id, role))


class MemoryService:
    def __init__(self, store, backend, task_store, source_stores=()):
        self.store: ExperienceStore = store
        self.backend = backend
        self.tasks: TaskStore = task_store
        self.source_stores = {self.store_id(s): s for s in (*source_stores, task_store)}

    @staticmethod
    def store_id(tasks):
        return "store-"+fingerprint(str(tasks.directory.resolve()))[:24]

    def source(self, project, thread, kind, ref_id, store_id=None):
        store_id = store_id or self.store_id(self.tasks)
        tasks = self.source_stores.get(store_id)
        if tasks is None:
            raise ValueError("Experience source store is not registered.")
        if kind == "call":
            row = next((r for r in tasks.calls(project, thread) if r["id"] == ref_id), None)
        else:
            row = tasks.objects(project, thread, kind).get(ref_id)
            if row and kind == "artifact" and fingerprint(row["content"]) != row["metadata"]["checksum_sha256"]:
                raise ValueError("Source artifact checksum mismatch.")
        if row is None:
            raise ValueError("Experience source is missing.")
        return MemorySource(store_id=store_id, project=project, thread=thread, kind=kind, ref_id=ref_id, checksum=fingerprint(row))

    def verify_sources(self, event):
        for source in event.sources:
            current = self.source(source.project, source.thread, source.kind, source.ref_id, source.store_id)
            if current.checksum != source.checksum:
                raise ValueError("Experience source changed.")
            tasks = self.source_stores[source.store_id]
            source_scope = None
            if source.kind in {"artifact", "evidence"}:
                metadata = tasks.objects(source.project,source.thread,source.kind)[source.ref_id]["metadata"]
                source_scope = metadata.get("scope") or metadata.get("source_ref",{}).get("scope")
            else:
                task_id = "root"
                if source.kind == "call":
                    task_id = next(c["task_id"] for c in tasks.calls(source.project,source.thread) if c["id"]==source.ref_id)
                producer = next((t for t in tasks.tasks(source.project,source.thread) if t["task_id"]==task_id),None)
                if producer:
                    source_scope = producer["envelope"]["scope"]
            if source_scope and source_scope.get("project_id") != event.scope.project:
                raise ValueError("Experience source project mismatch.")
            if event.scope.subject_id is not None and (
                not source_scope or source_scope.get("subject_id") != event.scope.subject_id
            ):
                raise ValueError("Experience subject is not bound to its source evidence.")

    def add(self, event):
        self.verify_sources(event)
        return self.store.add(event)

    def eligible(self, scope, role):
        now = datetime.now(timezone.utc)
        rows = []
        for row in self.store.all(scope.project):
            event = row["event"]
            if row["state"] != "active" or role not in event.roles:
                continue
            if event.valid_until and event.valid_until <= now or event.event_time > now:
                continue
            expected = event.scope.model_dump(mode="json")
            actual = scope.model_dump(mode="json")
            if expected["subject_id"] is None:
                actual["subject_id"] = None
            if expected != actual:
                continue
            try:
                self.verify_sources(event)
            except (ValueError, KeyError):
                continue
            rows.append(row)
        return rows

    def stamp(self, scope, role):
        rows = self.eligible(scope, role)
        indexes = {r["memory_id"]: r for r in self.store.index_rows() if r["role"] == role}
        return fingerprint([(r["memory_id"], r["checksum"], indexes.get(r["memory_id"])) for r in rows])

    def sync(self, project):
        outcomes = []
        for row in self.store.all(project):
            event = row["event"]
            if row["state"] != "active":
                continue
            try:
                self.verify_sources(event)
            except (ValueError, KeyError):
                outcomes.append({"memory_id": event.memory_id, "status": "invalid_source"})
                continue
            for item in self.store.index_rows(event.memory_id):
                if item["state"] == "indexed":
                    continue
                try:
                    result = self.backend.put(item["partition"], event.memory_id, event.text)
                    refs = result["refs"]
                    if not refs:
                        raise ValueError("MemOS did not return persisted trace IDs.")
                    self.store.index_result(event.memory_id, item["role"], refs=refs)
                    outcomes.append({"memory_id": event.memory_id, "role": item["role"], "status": "indexed", "refs": refs})
                except (ValueError, OSError, TimeoutError) as exc:
                    self.store.index_result(event.memory_id, item["role"], error=type(exc).__name__)
                    outcomes.append({"memory_id": event.memory_id, "role": item["role"], "status": "pending"})
        return outcomes

    def retrieve(self, scope, role, query, *, limit=3):
        if not 1 <= limit <= 3 or not query.strip() or len(query) > 240:
            raise ValueError("Experience query/limit exceeds its task bounds.")
        eligible = self.eligible(scope, role)
        if not eligible:
            return {"status": "empty", "backend": self.backend.name, "items": []}
        refs, partitions = {}, set()
        indexed = {r["memory_id"]: r for r in eligible}
        for row in self.store.index_rows():
            if row["memory_id"] in indexed and row["role"] == role and row["state"] == "indexed":
                partitions.add(row["partition"])
                for ref in row["refs"]:
                    refs[(row["partition"], ref)] = row["memory_id"]
        if not partitions:
            return {"status": "pending_index", "backend": self.backend.name, "items": []}
        hits = []
        try:
            for partition in sorted(partitions):
                result = self.backend.search(partition, query, limit=12)
                for hit in result["hits"]:
                    memory_id = refs.get((partition, hit["ref_id"]))
                    if memory_id:
                        hits.append((float(hit["score"]), memory_id, hit["ref_id"]))
        except (ValueError, OSError, TimeoutError):
            return {"status": "unavailable", "backend": self.backend.name, "items": []}
        seen, items, chars = set(), [], 0
        # Revalidate after the backend call; feedback may have arrived while it ran.
        current = {r["memory_id"]: r for r in self.eligible(scope, role)}
        for score, memory_id, ref in sorted(hits, reverse=True):
            if memory_id in seen or memory_id not in current:
                continue
            event = current[memory_id]["event"]
            item = {"memory_id":memory_id,"kind":event.kind,"text":event.text[:900],
                    "event_time":event.event_time.isoformat(),"source_kind":event.source_kind,
                    "source_refs":[s.model_dump(mode="json") for s in event.sources[:2]],
                    "source_count":len(event.sources),"text_truncated":len(event.text)>900,
                    "backend_ref":ref,"score":score}
            cost = len(encoded(item))
            if chars + cost > 2000:
                continue
            chars += cost
            seen.add(memory_id)
            items.append(item)
            if len(items) >= limit:
                break
        return {"status": "ok" if items else "no_match", "backend": self.backend.name, "items": items}

    def approve(self, project, memory_id, operation):
        event = self.store.get(memory_id)["event"]
        if event.scope.project != project:
            raise ValueError("Memory approval scope mismatch.")
        self.verify_sources(event)
        self.store.transition(memory_id, "approve", operation)

    def revoke(self, project, memory_id, operation, reason):
        event = self.store.get(memory_id)["event"]
        if event.scope.project != project:
            raise ValueError("Memory revocation scope mismatch.")
        self.store.transition(memory_id, "revoke", operation, reason)
        # Local revocation takes effect immediately, even if the derived index is offline.
        outcomes = []
        for item in self.store.index_rows(memory_id):
            try:
                self.backend.delete(item["partition"], item["refs"])
                outcomes.append({"role": item["role"], "status": "index_removed"})
            except (ValueError, OSError, TimeoutError):
                outcomes.append({"role": item["role"], "status": "index_stale_filtered"})
        return outcomes

    def correct(self, project, memory_id, operation, text):
        old = self.store.get(memory_id)["event"]
        if old.scope.project != project:
            raise ValueError("Memory correction scope mismatch.")
        new_id = "m"+fingerprint([project, "correction", operation])[:32]
        try:
            existing = self.store.get(new_id)["event"]
        except KeyError:
            existing = None
        if existing:
            if existing.text != text or existing.supersedes != memory_id:
                raise RevisionConflict("Correction operation was reused for a different change.")
        else:
            corrected = Experience(
                memory_id=new_id, operation_id=operation, scope=old.scope, roles=old.roles,
                kind="strategy", text=text, sources=old.sources, event_time=datetime.now(timezone.utc),
                source_kind="user_correction", supersedes=memory_id,
            )
            self.add(corrected)
        # Explicit negative feedback invalidates the old item now; its replacement needs approval.
        self.revoke(project, memory_id, "feedback/"+operation, "User correction proposed.")
        return new_id
