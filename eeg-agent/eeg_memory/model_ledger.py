"""Model receipts and conservative budgets sharing the local task transaction store."""

import json
import math
from uuid import uuid4

from .delegation_store import BudgetExceeded, encoded, fingerprint
from .memory import RevisionConflict


class ModelLedger:
    def __init__(self, store):
        self.store = store
        with store.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS model_limits (
                    project TEXT, thread TEXT, manifest TEXT, max_calls INTEGER, max_micro_usd INTEGER,
                    PRIMARY KEY(project,thread));
                CREATE TABLE IF NOT EXISTS model_calls (
                    id TEXT PRIMARY KEY, project TEXT, thread TEXT, task_id TEXT, attempt_id TEXT,
                    operation TEXT, state TEXT, reserved_micro_usd INTEGER,
                    charged_micro_usd INTEGER, receipt TEXT);
                CREATE INDEX IF NOT EXISTS model_operation
                    ON model_calls(project,thread,task_id,operation,state);
                CREATE TABLE IF NOT EXISTS model_reuse (
                    project TEXT, thread TEXT, task_id TEXT, attempt_id TEXT, operation TEXT,
                    PRIMARY KEY(project,thread,task_id,attempt_id,operation));
            """)

    def configure(self, p, t, manifest, max_calls, max_micro_usd):
        config = encoded(manifest)
        with self.store.transaction() as db:
            row = db.execute("SELECT * FROM model_limits WHERE project=? AND thread=?", (p, t)).fetchone()
            if row and (row["manifest"], row["max_calls"], row["max_micro_usd"]) != (
                config, max_calls, max_micro_usd,
            ):
                raise RevisionConflict("Model configuration or budget changed; create a new run.")
            db.execute("INSERT OR IGNORE INTO model_limits VALUES(?,?,?,?,?)",
                       (p, t, config, max_calls, max_micro_usd))

    def recover(self, p, t):
        with self.store.transaction() as db:
            db.execute("UPDATE model_calls SET state='unknown' WHERE project=? AND thread=? AND state='running'",
                       (p, t))

    def ask(self, p, t, task_id, attempt_id, client, messages):
        body = client.body(messages)
        operation = fingerprint([client.config.public(), body.decode("utf-8")])
        reserved = client.reserve_micro_usd(body)
        with self.store.transaction() as db:
            old = db.execute("SELECT receipt FROM model_calls WHERE project=? AND thread=? AND task_id=? AND operation=? AND state='succeeded'",
                             (p, t, task_id, operation)).fetchone()
            if old:
                db.execute("INSERT OR IGNORE INTO model_reuse VALUES(?,?,?,?,?)",
                           (p, t, task_id, attempt_id, operation))
                return json.loads(old["receipt"])
            limit = db.execute("SELECT * FROM model_limits WHERE project=? AND thread=?", (p, t)).fetchone()
            totals = db.execute("SELECT COUNT(*),COALESCE(SUM(charged_micro_usd),0) FROM model_calls WHERE project=? AND thread=?",
                                (p, t)).fetchone()
            if totals[0] >= limit["max_calls"] or totals[1] + reserved > limit["max_micro_usd"]:
                raise BudgetExceeded("Cumulative model-call or local cost budget exhausted.")
            call_id = "m" + uuid4().hex
            db.execute("INSERT INTO model_calls VALUES(?,?,?,?,?,?,'running',?,?,NULL)",
                       (call_id, p, t, task_id, attempt_id, operation, reserved, reserved))
            self.store._event(db, p, t, task_id, "model_started",
                              {"call_id": call_id, "attempt_id": attempt_id, "model": client.config.model})
        try:
            receipt = client.complete(messages)
        except Exception:
            with self.store.transaction() as db:
                db.execute("UPDATE model_calls SET state='unknown' WHERE id=?", (call_id,))
                self.store._event(db, p, t, task_id, "model_unknown", {"call_id": call_id})
            raise
        usage = receipt.get("usage") or {}
        prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
        known = type(prompt) is int and prompt >= 0 and type(completion) is int and completion >= 0
        charged = math.ceil(prompt * client.config.input_usd_per_million
                            + completion * client.config.output_usd_per_million) if known else reserved
        with self.store.transaction() as db:
            db.execute("UPDATE model_calls SET state='succeeded',charged_micro_usd=?,receipt=? WHERE id=?",
                       (charged, encoded(receipt), call_id))
            self.store._event(db, p, t, task_id, "model_finished",
                              {"call_id": call_id, "provider_id": receipt.get("id"), "usage_known": known})
        return receipt

    def rows(self, p, t):
        with self.store.transaction() as db:
            return [{**dict(row), "receipt": json.loads(row["receipt"]) if row["receipt"] else None}
                    for row in db.execute("SELECT * FROM model_calls WHERE project=? AND thread=? ORDER BY rowid", (p, t))]

    def usage(self, p, t, task_id, attempt_id):
        rows = [row for row in self.rows(p, t) if row["task_id"] == task_id and row["attempt_id"] == attempt_id]
        with self.store.transaction() as db:
            reused = db.execute("SELECT COUNT(*) FROM model_reuse WHERE project=? AND thread=? AND task_id=? AND attempt_id=?",
                                (p, t, task_id, attempt_id)).fetchone()[0]
        inputs, outputs = 0, 0
        for row in rows:
            usage = (row["receipt"] or {}).get("usage") or {}
            if (type(usage.get("prompt_tokens")) is not int or type(usage.get("completion_tokens")) is not int
                    or usage["prompt_tokens"] < 0 or usage["completion_tokens"] < 0):
                inputs = outputs = None
                break
            inputs += usage["prompt_tokens"]
            outputs += usage["completion_tokens"]
        return {"model_calls": len(rows), "cached_model_calls": reused,
                "input_tokens": inputs, "output_tokens": outputs}
