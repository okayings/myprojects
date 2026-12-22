"""Durable local task ledger. Each mutation uses its own SQLite transaction."""

from contextlib import contextmanager, closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .contracts import validate_transition
from .memory import RevisionConflict


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(encoded(value).encode("utf-8")).hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class BudgetExceeded(ValueError):
    pass


class RunBusy(RevisionConflict):
    pass


@contextmanager
def process_lease(lock_dir, project, thread):
    """OS advisory lock releases even on process death; no stale PID guessing."""
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / (fingerprint([project, thread]) + ".lock")
    with lock_path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        import os
        if os.name == "nt":
            import msvcrt
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        try:
            acquire()
        except OSError as exc:
            raise RunBusy("This run is already active.") from exc
        try:
            yield
        finally:
            release()


class TaskStore:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "tasks.sqlite"
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    project TEXT, thread TEXT, request TEXT NOT NULL,
                    state TEXT NOT NULL, tool_calls INTEGER NOT NULL DEFAULT 0,
                    report TEXT, PRIMARY KEY(project, thread));
                CREATE TABLE IF NOT EXISTS tasks (
                    project TEXT, thread TEXT, task_id TEXT, envelope TEXT NOT NULL,
                    state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    result TEXT, PRIMARY KEY(project, thread, task_id));
                CREATE TABLE IF NOT EXISTS attempts (
                    id TEXT PRIMARY KEY, project TEXT, thread TEXT, task_id TEXT,
                    number INTEGER, state TEXT, namespace TEXT);
                CREATE TABLE IF NOT EXISTS calls (
                    id TEXT PRIMARY KEY, project TEXT, thread TEXT, task_id TEXT,
                    attempt_id TEXT, operation TEXT, capability TEXT,
                    state TEXT, payload TEXT, output TEXT, error TEXT);
                CREATE INDEX IF NOT EXISTS call_operation
                    ON calls(project, thread, task_id, operation, state);
                CREATE TABLE IF NOT EXISTS objects (
                    project TEXT, thread TEXT, kind TEXT, id TEXT, metadata TEXT,
                    content TEXT, PRIMARY KEY(project, thread, kind, id));
                CREATE TABLE IF NOT EXISTS events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT,
                    thread TEXT, task_id TEXT, kind TEXT, detail TEXT, created_at TEXT);
            """)

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def lease(self, project, thread):
        return process_lease(self.directory / "locks", project, thread)

    @staticmethod
    def _event(db, p, t, task_id, kind, detail):
        db.execute("INSERT INTO events(project,thread,task_id,kind,detail,created_at) VALUES(?,?,?,?,?,?)",
                   (p, t, task_id, kind, encoded(detail), timestamp()))

    def event(self, p, t, task_id, kind, detail):
        with self.transaction() as db:
            self._event(db, p, t, task_id, kind, detail)

    def create(self, p, t, request, *, controller="scripted"):
        with self.transaction() as db:
            old = db.execute("SELECT request FROM runs WHERE project=? AND thread=?", (p, t)).fetchone()
            if old:
                if old["request"] != encoded(request):
                    raise RevisionConflict("Run ID was reused with different input.")
                return False
            db.execute("INSERT INTO runs(project,thread,request,state) VALUES(?,?,?,'running')",
                       (p, t, encoded(request)))
            self._event(db, p, t, "root", "run_created", {"controller": controller})
            return True

    def run(self, p, t):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM runs WHERE project=? AND thread=?", (p, t)).fetchone()
            if row is None:
                raise KeyError("Unknown project/thread.")
            result = dict(row)
            result["request"] = json.loads(row["request"])
            result["report"] = json.loads(row["report"]) if row["report"] else None
            return result

    def set_report(self, p, t, report):
        with self.transaction() as db:
            db.execute("UPDATE runs SET state=?,report=? WHERE project=? AND thread=?",
                       (report["status"], encoded(report), p, t))

    def add_task(self, p, t, task):
        raw = task.model_dump(mode="json")
        with self.transaction() as db:
            old = db.execute("SELECT envelope FROM tasks WHERE project=? AND thread=? AND task_id=?",
                             (p, t, task.task_id)).fetchone()
            if old:
                if old["envelope"] != encoded(raw):
                    raise RevisionConflict("Task envelope changed after registration.")
                return
            db.execute("INSERT INTO tasks(project,thread,task_id,envelope,state) VALUES(?,?,?,?,'planned')",
                       (p, t, task.task_id, encoded(raw)))
            self._event(db, p, t, task.task_id, "task_registered",
                        {"role": task.agent_role, "parent": task.parent_task_id})

    def tasks(self, p, t):
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM tasks WHERE project=? AND thread=? ORDER BY rowid",
                              (p, t)).fetchall()
            return [{**dict(row), "envelope": json.loads(row["envelope"]),
                     "result": json.loads(row["result"]) if row["result"] else None} for row in rows]

    def bind_inputs(self, p, t, task):
        with self.transaction() as db:
            row = db.execute("SELECT state FROM tasks WHERE project=? AND thread=? AND task_id=?",
                             (p, t, task.task_id)).fetchone()
            if row["state"] not in {"planned", "blocked", "ready"}:
                raise RevisionConflict("Cannot change inputs after an attempt has started.")
            db.execute("UPDATE tasks SET envelope=? WHERE project=? AND thread=? AND task_id=?",
                       (encoded(task.model_dump(mode="json")), p, t, task.task_id))

    def transition(self, p, t, task_id, target):
        with self.transaction() as db:
            row = db.execute("SELECT state FROM tasks WHERE project=? AND thread=? AND task_id=?",
                             (p, t, task_id)).fetchone()
            validate_transition(row["state"], target)
            db.execute("UPDATE tasks SET state=? WHERE project=? AND thread=? AND task_id=?",
                       (target, p, t, task_id))

    def claim(self, p, t, task):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM tasks WHERE project=? AND thread=? AND task_id=?",
                             (p, t, task.task_id)).fetchone()
            if row["state"] != "ready":
                raise RevisionConflict("Task is not ready.")
            if row["attempts"] >= task.budget.max_attempts:
                raise BudgetExceeded("Task attempt budget exhausted.")
            attempt_id, number = "a" + uuid4().hex, row["attempts"] + 1
            namespace = f"delegate/{p}/{t}/{task.task_id}/{attempt_id}"
            db.execute("UPDATE tasks SET state='running',attempts=? WHERE project=? AND thread=? AND task_id=?",
                       (number, p, t, task.task_id))
            db.execute("INSERT INTO attempts VALUES(?,?,?,?,?,'running',?)",
                       (attempt_id, p, t, task.task_id, number, namespace))
            self._event(db, p, t, task.task_id, "attempt_started",
                        {"attempt_id": attempt_id, "number": number, "namespace": namespace})
            return attempt_id, number, namespace

    def finish(self, p, t, task_id, attempt, state, result):
        with self.transaction() as db:
            row = db.execute("SELECT state FROM tasks WHERE project=? AND thread=? AND task_id=?",
                             (p, t, task_id)).fetchone()
            validate_transition(row["state"], state)
            db.execute("UPDATE tasks SET state=?,result=? WHERE project=? AND thread=? AND task_id=?",
                       (state, encoded(result), p, t, task_id))
            db.execute("UPDATE attempts SET state=? WHERE id=?", (state, attempt))
            self._event(db, p, t, task_id, "attempt_finished", {"attempt_id": attempt, "state": state})

    def recover(self, p, t):
        """Only call while holding the OS run lease."""
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM tasks WHERE project=? AND thread=? AND state='running' AND task_id<>'root'",
                              (p, t)).fetchall()
            for row in rows:
                limit = json.loads(row["envelope"])["budget"]["max_attempts"]
                target = "ready" if row["attempts"] < limit else "failed"
                db.execute("UPDATE tasks SET state=? WHERE project=? AND thread=? AND task_id=?",
                           (target, p, t, row["task_id"]))
                db.execute("UPDATE attempts SET state='abandoned' WHERE project=? AND thread=? AND task_id=? AND state='running'",
                           (p, t, row["task_id"]))
                self._event(db, p, t, row["task_id"], "attempt_recovered", {"state": target})
            db.execute("UPDATE calls SET state='abandoned',error='process interrupted' WHERE project=? AND thread=? AND state='running'",
                       (p, t))

    def reserve_call(self, p, t, task, attempt_id, capability, payload, operation, root_limit):
        with self.transaction() as db:
            cached = db.execute("SELECT output FROM calls WHERE project=? AND thread=? AND task_id=? AND operation=? AND state='succeeded'",
                                (p, t, task.task_id, operation)).fetchone()
            if cached:
                return None, json.loads(cached["output"])
            root = db.execute("SELECT tool_calls FROM runs WHERE project=? AND thread=?", (p, t)).fetchone()
            local = db.execute("SELECT COUNT(*) FROM calls WHERE project=? AND thread=? AND task_id=?",
                               (p, t, task.task_id)).fetchone()[0]
            if root["tool_calls"] >= root_limit or local >= task.budget.max_tool_calls:
                raise BudgetExceeded("Cumulative tool-call budget exhausted.")
            call_id = "c" + uuid4().hex
            db.execute("UPDATE runs SET tool_calls=tool_calls+1 WHERE project=? AND thread=?", (p, t))
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,'running',?,NULL,NULL)",
                       (call_id, p, t, task.task_id, attempt_id, operation, capability, encoded(payload)))
            self._event(db, p, t, task.task_id, "tool_started",
                        {"call_id": call_id, "capability": capability, "attempt_id": attempt_id})
            return call_id, None

    def finish_call(self, p, t, task_id, call_id, *, output=None, error=None):
        state = "failed" if error is not None else "succeeded"
        with self.transaction() as db:
            db.execute("UPDATE calls SET state=?,output=?,error=? WHERE id=?",
                       (state, encoded(output) if error is None else None, error, call_id))
            self._event(db, p, t, task_id, "tool_finished", {"call_id": call_id, "state": state})

    def put_object(self, p, t, kind, ref_id, metadata, content):
        with self.transaction() as db:
            old = db.execute("SELECT metadata,content FROM objects WHERE project=? AND thread=? AND kind=? AND id=?",
                             (p, t, kind, ref_id)).fetchone()
            if old:
                if old["content"] != encoded(content):
                    raise RevisionConflict("Registered object ID content conflict.")
                return json.loads(old["metadata"])
            db.execute("INSERT INTO objects VALUES(?,?,?,?,?,?)",
                       (p, t, kind, ref_id, encoded(metadata), encoded(content)))
            return metadata

    def objects(self, p, t, kind):
        with self.transaction() as db:
            rows = db.execute("SELECT * FROM objects WHERE project=? AND thread=? AND kind=?",
                              (p, t, kind)).fetchall()
            return {row["id"]: {"metadata": json.loads(row["metadata"]), "content": json.loads(row["content"])}
                    for row in rows}

    def calls(self, p, t, attempt_id=None):
        with self.transaction() as db:
            query = "SELECT * FROM calls WHERE project=? AND thread=?"
            params = [p, t]
            if attempt_id is not None:
                query += " AND attempt_id=?"
                params.append(attempt_id)
            return [dict(row) for row in db.execute(query + " ORDER BY rowid", params)]

    def events(self, p, t):
        with self.transaction() as db:
            return [{**dict(row), "detail": json.loads(row["detail"])}
                    for row in db.execute("SELECT * FROM events WHERE project=? AND thread=? ORDER BY seq", (p, t))]
