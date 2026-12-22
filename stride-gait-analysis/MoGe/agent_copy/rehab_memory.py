"""Evidence-first rehabilitation memory, independent of vision and Qt.

The model may propose preferences, but cannot approve facts, targets or summaries.
Every lookup rechecks patient scope, approval, expiration and supersession.
"""
import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from pathlib import Path


POLICY_VERSION = "rehab-memory-14"
REVIEW_PROMPT = "请先暂停训练，请医护人员查看。"
MAX_RECENT_CYCLES = 30
MAX_CONTEXT_CHARS = 6500
MAX_DIALOGUE_TURNS = 4
JOURNAL_SCHEMA_VERSION = 1
SESSION_STATE_KINDS = ("session_started", "session_state", "session_finished")
SESSION_TRANSITION_KINDS = ("patient_feedback", "clinician_duration_confirmation")
KINDS = {"clinician_plan", "preference", "episode"}
NOTE_CATEGORIES = {"fatigue", "pain", "balance", "assistance", "asymmetry", "timing", "other"}
FINISHED_REVIEW_SOURCE = "archived_session_finished"
NEXT_DURATION_SOURCE = "prior_clinician_confirmed_duration"


def identity(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", value):
        raise ValueError("Use an anonymous identifier: letters, digits, _, - or .")
    return value


def thread_id(patient, session):
    return hashlib.sha256((identity(patient) + ":" + identity(session)).encode()).hexdigest()


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_journal_item(line, patient, session, previous):
    item = json.loads(line)
    if not isinstance(item, dict) or item.get("patient") != patient or item.get("session") != session:
        raise ValueError("Journal scope mismatch")
    sequence = item.get("sequence")
    version = item.get("schema_version", 0)
    if type(version) is not int or version not in (0, JOURNAL_SCHEMA_VERSION):
        raise ValueError("Unsupported journal schema")
    if type(sequence) is not int or sequence <= previous:
        raise ValueError("Journal sequence must increase")
    if version == JOURNAL_SCHEMA_VERSION and sequence != previous + 1:
        raise ValueError("Journal sequence gap")
    if (not isinstance(item.get("event_id"), str) or not item["event_id"] or
            not isinstance(item.get("kind"), str) or not isinstance(item.get("data"), dict)):
        raise ValueError("Invalid journal event")
    return item


def session_state_predicate(prefix=""):
    """Use the same fixed predicate for the state lookup and its partial index."""
    return (f"({prefix}kind IN {SESSION_STATE_KINDS} OR ({prefix}kind IN {SESSION_TRANSITION_KINDS} "
            f"AND json_type({prefix}payload,'$.state')='object'))")


def compact_cycle(record, source):
    """Allowlist numeric evidence only; never send video, paths or body dimensions."""
    cycle_id = str(record.get("cycle_id", ""))[:180]
    if not cycle_id:
        return None
    phases = record.get("foot_phases") or {}
    raw_level = record.get("cycle_confidence", record.get("confidence", record.get("level", "UNKNOWN")))
    level = raw_level if raw_level in ("VALID", "CANDIDATE", "REJECT", "EXCLUDED_AUDIT", "EXCLUDED_DUPLICATE") else "UNKNOWN"
    if record.get("audit_exclusion"):
        level = "EXCLUDED_AUDIT"
    result = {"cycle_id": cycle_id, "source": source,
              "level": "OBSERVED" if source == "observation" else level}
    exclusion = record.get("audit_exclusion")
    result["audit_exclusion"] = exclusion[:120] if isinstance(exclusion, str) else None
    score = record.get("score", record.get("detector_score"))
    result["detector_score"] = score if finite(score) else None
    for key, value in (("duration", record.get("circle", record.get("duration"))),
                       ("left_stance", (phases.get("left") or {}).get("stance_seconds", record.get("left_stance"))),
                       ("right_stance", (phases.get("right") or {}).get("stance_seconds", record.get("right_stance"))),
                       ("left_swing", (phases.get("left") or {}).get("swing_seconds", record.get("left_swing"))),
                       ("right_swing", (phases.get("right") or {}).get("swing_seconds", record.get("right_swing")))):
        result[key] = round(float(value), 6) if finite(value) and value > 0 else None
    for key in ("media_start", "media_end"):
        value = record.get(key)
        result[key] = value if finite(value) and value >= 0 else None
    return result


def normalize_snapshot(snapshot):
    normalized = {}
    for key in ("observations", "finalized"):
        source = "observation" if key == "observations" else "finalized"
        # A repeated ID is a revision, never a new cycle. The two streams stay separate.
        by_id = {}
        for record in snapshot.get(key, [])[-MAX_RECENT_CYCLES:]:
            item = compact_cycle(record, source)
            if item:
                by_id[item["cycle_id"]] = item
        normalized[key] = list(by_id.values())
    reference = snapshot.get("rolling_reference")
    normalized["rolling_reference"] = reference if finite(reference) and reference > 0 else None
    normalized["reference_window"] = 10 if snapshot.get("reference_window") == 10 else 5
    normalized["reference_kind"] = "rolling_observation_reference_NOT_clinical_goal"
    side = snapshot.get("affected_side")
    normalized["affected_side"] = side if side in ("left", "right") else "unspecified"
    normalized["total_observations"] = max(len(normalized["observations"]), int(snapshot.get("total_observations", 0)))
    return normalized


def gait_summary(snapshot):
    result = {"rolling_reference": snapshot["rolling_reference"], "reference_kind": snapshot["reference_kind"],
              "reference_window": snapshot["reference_window"], "affected_side": snapshot["affected_side"],
              "total_observations": snapshot["total_observations"]}
    for name in ("observations", "finalized"):
        records = snapshot[name]
        # Observations describe immediate feedback, finalized VALID supports describe audit evidence.
        usable = [r for r in records if r["left_stance"] and r["right_stance"]
                  and (name == "observations" or r["level"] == "VALID")]
        levels = {}
        for record in records:
            levels[record["level"]] = levels.get(record["level"], 0) + 1
        part = {"window_count": len(records), "paired_count": len(usable), "levels": levels,
                "evidence_cycle_ids": [r["cycle_id"] for r in usable[-10:]]}
        if usable:
            for side in ("left", "right"):
                values = [r[side + "_stance"] for r in usable]
                part[side + "_stance_mean"] = round(sum(values) / len(values), 4)
            part["latest_pair"] = [usable[-1]["left_stance"], usable[-1]["right_stance"]]
        result[name] = part
    return result


class RehabMemory:
    def __init__(self, path, clock=time.time):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.clock = clock
        self.db.executescript(f"""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS memories (
          id TEXT PRIMARY KEY, patient TEXT NOT NULL, session TEXT, kind TEXT NOT NULL,
          key TEXT NOT NULL, payload TEXT NOT NULL, source TEXT NOT NULL, status TEXT NOT NULL,
          created REAL NOT NULL, expires REAL NOT NULL, priority INTEGER NOT NULL,
          approved_by TEXT, evidence TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS recall_scope ON memories(patient,status,kind,expires);
        CREATE TABLE IF NOT EXISTS turns (
          patient TEXT NOT NULL, session TEXT NOT NULL, turn_id TEXT NOT NULL,
          created REAL NOT NULL, input_text TEXT NOT NULL, output_text TEXT NOT NULL,
          PRIMARY KEY(patient,session,turn_id));
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY, patient TEXT NOT NULL, session TEXT, created REAL NOT NULL,
          event TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS responses (
          patient TEXT NOT NULL, session TEXT NOT NULL, turn_id TEXT NOT NULL,
          fingerprint TEXT NOT NULL, result TEXT NOT NULL,
          PRIMARY KEY(patient,session,turn_id));
        CREATE TABLE IF NOT EXISTS session_flags (
          patient TEXT NOT NULL, session TEXT NOT NULL, key TEXT NOT NULL,
          payload TEXT NOT NULL, PRIMARY KEY(patient,session,key));
        CREATE TABLE IF NOT EXISTS training_sessions (
          patient TEXT NOT NULL, session TEXT NOT NULL, profile TEXT NOT NULL,
          state TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
          PRIMARY KEY(patient,session));
        CREATE TABLE IF NOT EXISTS gait_history (
          patient TEXT NOT NULL, session TEXT NOT NULL, stream TEXT NOT NULL,
          cycle_id TEXT NOT NULL, payload TEXT NOT NULL,
          PRIMARY KEY(patient,session,stream,cycle_id));
        CREATE TABLE IF NOT EXISTS training_events (
          patient TEXT NOT NULL, session TEXT NOT NULL, event_id TEXT NOT NULL,
          kind TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL,
          PRIMARY KEY(patient,session,event_id));
        CREATE TABLE IF NOT EXISTS clinician_notes (
          patient TEXT NOT NULL, session TEXT NOT NULL, note_id TEXT NOT NULL,
          raw TEXT NOT NULL, extracted TEXT NOT NULL, extraction_status TEXT NOT NULL,
          created REAL NOT NULL, PRIMARY KEY(patient,session,note_id));
        CREATE TABLE IF NOT EXISTS journal_offsets (
          patient TEXT NOT NULL, session TEXT NOT NULL, sequence INTEGER NOT NULL,
          PRIMARY KEY(patient,session));
        CREATE TABLE IF NOT EXISTS memory_lifecycle (
          seq INTEGER PRIMARY KEY AUTOINCREMENT, patient TEXT NOT NULL,
          memory_id TEXT NOT NULL, status TEXT NOT NULL, at REAL NOT NULL, detail TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS memory_lifecycle_lookup ON memory_lifecycle(patient,memory_id,at,seq);
        CREATE INDEX IF NOT EXISTS training_state_transition_time ON training_events(patient,session,created DESC)
          WHERE {session_state_predicate()};
        DROP INDEX IF EXISTS training_state_time;
        """)
        # Old databases keep current facts, without fabricating pre-migration history.
        with self.db:
            for row in self.db.execute("SELECT id,patient,status FROM memories WHERE id NOT IN (SELECT memory_id FROM memory_lifecycle)").fetchall():
                self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                    (row["patient"], row["id"], row["status"], self.clock(), '{"legacy_snapshot":true}'))

    def audit(self, patient, session, event, detail):
        self.db.execute("INSERT INTO audit(patient,session,created,event,detail) VALUES(?,?,?,?,?)",
                        (identity(patient), session, self.clock(), event,
                         json.dumps(detail, ensure_ascii=False, allow_nan=False)))
        self.db.commit()

    def stage(self, patient, session, kind, key, payload, source, evidence=(), ttl_days=None):
        identity(patient)
        identity(session)
        if kind not in KINDS or not isinstance(payload, dict):
            raise ValueError("Unsupported memory type")
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if len(encoded) > (5000 if kind == "episode" else 1200) or len(key) > 100:
            raise ValueError("Memory exceeds budget")
        if ttl_days is None:
            ttl_days = {"clinician_plan": 30, "preference": 90, "episode": 30}[kind]
        if not 0 < ttl_days <= 365:
            raise ValueError("Memory expiration must be 1..365 days")
        # Repeated proposals with identical evidence are idempotent, including rejected proposals.
        existing = self.db.execute("SELECT id FROM memories WHERE patient=? AND session=? AND kind=? AND key=? AND payload=?",
                                   (patient, session, kind, key, encoded)).fetchone()
        if existing:
            return existing["id"]
        mid = uuid.uuid4().hex
        self.db.execute("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (mid, patient, session, kind, key, encoded, source, "pending", self.clock(),
                         self.clock() + ttl_days * 86400, {"clinician_plan": 100, "preference": 60, "episode": 40}[kind],
                         None, json.dumps(list(evidence))))
        self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                        (patient, mid, "pending", self.clock(), '{}'))
        self.db.commit()
        self.audit(patient, session, "memory_staged", {"memory_id": mid, "kind": kind, "source": source})
        return mid

    def confirm(self, patient, mid, actor):
        if actor != "clinician":
            raise PermissionError("Only the clinician interface may confirm long-term memory")
        row = self.db.execute("SELECT * FROM memories WHERE id=? AND patient=?", (mid, identity(patient))).fetchone()
        if not row or row["status"] != "pending" or row["expires"] <= self.clock():
            raise ValueError("Pending memory missing or expired")
        if row["source"] in (FINISHED_REVIEW_SOURCE, NEXT_DURATION_SOURCE):
            raise ValueError("This proposal requires its own clinician approval command")
        with self.db:
            if row["kind"] in ("clinician_plan", "preference"):
                previous = self.db.execute("SELECT id FROM memories WHERE patient=? AND kind=? AND key=? AND status='approved'",
                                           (patient, row["kind"], row["key"])).fetchall()
                self.db.execute("UPDATE memories SET status='superseded' WHERE patient=? AND kind=? AND key=? AND status='approved'",
                                (patient, row["kind"], row["key"]))
                for old in previous:
                    self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                                    (patient, old["id"], "superseded", self.clock(), json.dumps({"replaced_by": mid})))
            self.db.execute("UPDATE memories SET status='approved', approved_by=? WHERE id=?", (actor, mid))
            self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                            (patient, mid, "approved", self.clock(), json.dumps({"actor": actor})))
        self.audit(patient, row["session"], "memory_confirmed", {"memory_id": mid, "kind": row["kind"]})

    def revoke(self, patient, mid):
        with self.db:
            updated = self.db.execute("UPDATE memories SET status='revoked' WHERE id=? AND patient=?", (mid, identity(patient)))
            if updated.rowcount:
                self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                                (patient, mid, "revoked", self.clock(), '{}'))
        self.audit(patient, None, "memory_revoked", {"memory_id": mid})

    def list_memories(self, patient, limit=60):
        rows = self.db.execute("SELECT * FROM memories WHERE patient=? ORDER BY created DESC LIMIT ?",
                               (identity(patient), max(1, min(100, limit)))).fetchall()
        return [self._decode(row) for row in rows]

    def _finished_event(self, patient, session):
        return self.db.execute("SELECT rowid AS event_row,event_id,payload,created FROM training_events WHERE patient=? AND session=? "
                               "AND kind='session_finished' ORDER BY rowid DESC LIMIT 1",
                               (identity(patient), identity(session))).fetchone()

    def stage_finished_review(self, patient, session):
        """Derive one review from a durable terminal event, including after restart."""
        terminal = self._finished_event(patient, session)
        if terminal is None:
            return None
        state = json.loads(terminal["payload"]).get("state", {})
        if state.get("status") not in ("completed", "finished"):
            return None
        key = "session:" + session
        existing = self.db.execute("SELECT id FROM memories WHERE patient=? AND session=? AND kind='episode' "
                                   "AND key=? AND source=? AND json_extract(payload,'$.source_event_id')=? LIMIT 1",
                                   (patient, session, key, FINISHED_REVIEW_SOURCE, terminal["event_id"])).fetchone()
        if existing:
            return existing["id"]
        from rehab_memory_reasoning import fatigue_measurement
        streams = {}
        for stream, name in (("observation", "observations"), ("finalized", "finalized")):
            rows = self.db.execute("SELECT payload FROM gait_history WHERE patient=? AND session=? AND stream=? "
                                   "ORDER BY rowid DESC LIMIT ?", (patient, session, stream, MAX_RECENT_CYCLES)).fetchall()
            streams[name] = [json.loads(row[0]) for row in reversed(rows)]
        count = self.db.execute("SELECT count(*) FROM gait_history WHERE patient=? AND session=? AND stream='observation'",
                                (patient, session)).fetchone()[0]
        summary = gait_summary(normalize_snapshot({**streams, "total_observations": count,
                                                   "reference_window": state.get("config", {}).get("reference_cycles")}))
        for stream in ("observations", "finalized"):
            summary[stream]["evidence_cycle_ids"] = summary[stream]["evidence_cycle_ids"][-3:]
        return self.stage(patient, session, "episode", key,
                          {"source_event_id": terminal["event_id"], "finished_at": terminal["created"],
                           "measured_window": summary, "scope": "bounded_recent_window",
                           "fatigue": fatigue_measurement(state), "target_duration_seconds": state.get("target_duration_seconds"),
                           "interpretation": "训练表现和自报疲劳记录"}, FINISHED_REVIEW_SOURCE,
                          [terminal["event_id"], *summary["observations"]["evidence_cycle_ids"]])

    def training_reviews(self, patient):
        rows = self.db.execute("SELECT session FROM training_events WHERE patient=? AND kind='session_finished' "
                               "GROUP BY session ORDER BY MAX(rowid) DESC LIMIT 8", (identity(patient),)).fetchall()
        pending, approved = [], []
        for row in rows:
            mid = self.stage_finished_review(patient, row["session"])
            if mid is None:
                continue
            item = self.db.execute("SELECT * FROM memories WHERE patient=? AND id=? AND expires>?",
                                   (patient, mid, self.clock())).fetchone()
            if item and item["status"] in ("pending", "approved"):
                (pending if item["status"] == "pending" else approved).append(self._decode(item))
        return {"pending": pending, "approved": approved}

    def approve_training_review(self, patient, session, mid, source_event_id):
        """Version-check and audit the clinician decision in one SQLite transaction."""
        patient, session = identity(patient), identity(session)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT * FROM memories WHERE id=? AND patient=? AND session=? AND kind='episode' AND source=?",
                                  (mid, patient, session, FINISHED_REVIEW_SOURCE)).fetchone()
            terminal = self._finished_event(patient, session)
            if (not row or not terminal or not source_event_id or row["expires"] <= self.clock() or
                    terminal["event_id"] != source_event_id or json.loads(row["payload"])["source_event_id"] != source_event_id):
                raise ValueError("Training review is stale or outside the requested scope")
            if row["status"] == "approved":
                return "already_approved"
            if row["status"] != "pending":
                raise ValueError("Training review is not pending")
            now = self.clock()
            previous = self.db.execute("SELECT id FROM memories WHERE patient=? AND session=? AND kind='episode' "
                                       "AND key=? AND status='approved'", (patient, session, row["key"])).fetchall()
            decision = {"actor": "clinician", "memory_id": mid, "source_event_id": source_event_id}
            encoded = json.dumps(decision)
            for old in previous:
                self.db.execute("UPDATE memories SET status='superseded' WHERE id=?", (old["id"],))
                self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                                (patient, old["id"], "superseded", now, json.dumps({"replaced_by": mid})))
            self.db.execute("UPDATE memories SET status='approved',approved_by='clinician' WHERE id=?", (mid,))
            self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                            (patient, mid, "approved", now, encoded))
            self.db.execute("INSERT INTO audit(patient,session,created,event,detail) VALUES(?,?,?,?,?)",
                            (patient, session, now, "training_review_approved", encoded))
        return "approved"

    def _next_duration_evidence(self, patient):
        """Carry forward an explicit clinician decision from the latest ended session."""
        from rehab_memory_reasoning import CONDITION_KEYS

        terminal = self.db.execute("SELECT rowid AS event_row, session, event_id, payload FROM training_events "
                                   "WHERE patient=? AND kind='session_finished' ORDER BY rowid DESC LIMIT 1",
                                   (identity(patient),)).fetchone()
        if terminal is None:
            return None
        session = terminal["session"]
        review = self.db.execute("SELECT id FROM memories WHERE patient=? AND session=? AND source=? AND status='approved' "
                                 "AND expires>? AND json_extract(payload,'$.source_event_id')=? LIMIT 1",
                                 (patient, session, FINISHED_REVIEW_SOURCE, self.clock(), terminal["event_id"])).fetchone()
        if review is None:
            return None
        confirmation = self.db.execute("SELECT event_id,payload FROM training_events WHERE patient=? AND session=? "
                                       "AND kind='clinician_duration_confirmation' AND rowid<? ORDER BY rowid DESC LIMIT 1",
                                       (patient, session, terminal["event_row"])).fetchone()
        if confirmation is None:
            return None
        decision = json.loads(confirmation["payload"])
        state = json.loads(terminal["payload"]).get("state", {})
        seconds, version = decision.get("target_duration_seconds"), decision.get("version")
        conditions = state.get("config", {}).get("comparison_context") or {}
        if (decision.get("actor") != "clinician" or not finite(seconds) or not 1 <= seconds <= 7200 or
                seconds != state.get("target_duration_seconds") or type(version) is not int or
                any(not isinstance(conditions.get(k), str) or not conditions[k].strip() or conditions[k] == "unknown"
                    for k in CONDITION_KEYS) or not any(v.get("version") == version and
                    v.get("source") == "clinician_duration_confirmation" and v.get("duration_seconds") == seconds
                    for v in state.get("versions", []))):
            return None
        return {"source_session": session, "source_event_id": terminal["event_id"], "approved_summary_id": review["id"],
                "confirmation_event_id": confirmation["event_id"], "source_training_version": version,
                "proposed_seconds": seconds, "conditions": {key: conditions[key] for key in CONDITION_KEYS}}

    def _duration_plan_used(self, patient, mid, *, excluding=("", "")):
        return self.db.execute("SELECT 1 FROM training_events WHERE patient=? AND kind='session_started' "
                               "AND json_extract(payload,'$.plan_application.memory_id')=? "
                               "AND NOT (session=? AND event_id=?) LIMIT 1", (patient, mid, *excluding)).fetchone() is not None

    def next_duration_plan(self, patient):
        payload = self._next_duration_evidence(patient)
        if payload is None:
            return None
        mid = self.stage(patient, payload["source_session"], "clinician_plan", "next_training_duration", payload,
                         NEXT_DURATION_SOURCE, [payload["source_event_id"], payload["confirmation_event_id"]])
        row = self.db.execute("SELECT id,patient,status,expires,payload FROM memories WHERE patient=? AND id=?",
                              (patient, mid)).fetchone()
        if row["status"] not in ("pending", "approved") or row["expires"] <= self.clock() or self._duration_plan_used(patient, mid):
            return None
        return {"id": mid, "patient": patient, "status": row["status"], **payload}

    def _current_duration_plan(self, patient, mid):
        row = self.db.execute("SELECT * FROM memories WHERE patient=? AND id=? AND source=? AND kind='clinician_plan'",
                              (identity(patient), mid, NEXT_DURATION_SOURCE)).fetchone()
        if (row is None or row["status"] not in ("pending", "approved") or row["expires"] <= self.clock() or
                json.loads(row["payload"]) != self._next_duration_evidence(patient) or self._duration_plan_used(patient, mid)):
            raise ValueError("Next duration plan is stale, used or outside patient scope")
        return row

    def approve_next_duration(self, patient, mid):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            row = self._current_duration_plan(patient, mid)
            if row["status"] == "approved":
                return "already_approved"
            now = self.clock()
            detail = json.dumps({"actor": "clinician", "memory_id": mid,
                                 "confirmation_event_id": json.loads(row["payload"])["confirmation_event_id"]})
            self.db.execute("UPDATE memories SET status='approved',approved_by='clinician' WHERE id=?", (mid,))
            self.db.execute("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                            (patient, mid, "approved", now, detail))
            self.db.execute("INSERT INTO audit(patient,session,created,event,detail) VALUES(?,?,?,?,?)",
                            (patient, row["session"], now, "next_duration_plan_approved", detail))
        return "approved"

    def validate_next_duration(self, patient, mid, conditions):
        row = self._current_duration_plan(patient, mid)
        payload = json.loads(row["payload"])
        if (row["status"] != "approved" or not isinstance(conditions, dict) or
                any(conditions.get(k) != value for k, value in payload["conditions"].items())):
            raise ValueError("Next duration requires clinician approval and matching training conditions")
        return {"memory_id": mid, "expires": row["expires"], **payload}

    def _validate_plan_application(self, patient, session, event_id, data, recorded):
        application, state = data.get("plan_application"), data.get("state")
        if not isinstance(application, dict) or not isinstance(state, dict):
            raise ValueError("Invalid training plan application record")
        mid = application.get("memory_id")
        if not isinstance(mid, str) or self._duration_plan_used(patient, mid, excluding=(session, event_id)):
            raise ValueError("Training plan has already been used")
        row = self.db.execute("SELECT m.payload,m.expires,(SELECT status FROM memory_lifecycle l WHERE l.patient=m.patient "
                              "AND l.memory_id=m.id AND l.at<=? ORDER BY l.at DESC,l.seq DESC LIMIT 1) AS status "
                              "FROM memories m WHERE m.patient=? AND m.id=? AND m.source=?",
                              (recorded, patient, mid, NEXT_DURATION_SOURCE)).fetchone()
        if row is None or row["status"] != "approved" or row["expires"] <= recorded:
            raise ValueError("Training plan was not approved at the recorded start time")
        payload = json.loads(row["payload"])
        config = state.get("config") or {}
        conditions = config.get("comparison_context") or {}
        if (session == payload["source_session"] or any(application.get(k) != payload[k] for k in (
                "source_session", "source_event_id", "approved_summary_id", "confirmation_event_id", "source_training_version")) or
                not application.get("applied_seconds") == payload["proposed_seconds"] == state.get("target_duration_seconds") == config.get("duration_seconds") or
                not application.get("applied_training_version") == state.get("version") == 0 or
                any(conditions.get(k) != value for k, value in payload["conditions"].items())):
            raise ValueError("Training plan application does not match its approved source or start state")

    @staticmethod
    def _decode(row):
        item = dict(row)
        item["payload"] = json.loads(item["payload"])
        item["evidence"] = json.loads(item["evidence"])
        return item

    def recall(self, patient, session, trigger, budget=MAX_CONTEXT_CHARS):
        kinds = ("clinician_plan", "preference", "episode")
        rows = self.db.execute("SELECT * FROM memories WHERE patient=? AND status='approved' AND expires>? ORDER BY priority DESC,created DESC",
                               (identity(patient), self.clock())).fetchall()
        selected, used = [], 0
        quotas = {"clinician_plan": 1, "preference": 2, "episode": 2 if trigger == "patient_feedback" else 1}
        for row in rows:
            if row["source"] == NEXT_DURATION_SOURCE:
                continue  # Approval makes this available for setup, not an active clinical target.
            if row["kind"] not in kinds or quotas[row["kind"]] <= 0:
                continue
            # Session summaries are cross-session experience, never a current clinical target.
            if row["kind"] == "episode" and row["session"] == session:
                continue
            item = self._decode(row)
            size = len(json.dumps(item, ensure_ascii=False))
            if used + size > budget:
                continue
            selected.append(item)
            used += size
            quotas[row["kind"]] -= 1
        return selected

    def dialogue(self, patient, session):
        rows = self.db.execute("SELECT input_text,output_text FROM turns WHERE patient=? AND session=? ORDER BY created DESC,rowid DESC LIMIT ?",
                               (identity(patient), identity(session), MAX_DIALOGUE_TURNS)).fetchall()
        return [{"patient_report": row["input_text"], "model_proposed_action": row["output_text"],
                 "source": "validated_model_proposal_not_delivery_receipt"} for row in reversed(rows)]

    def save_turn(self, patient, session, turn, text, action):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO turns VALUES(?,?,?,?,?,?)",
                            (identity(patient), identity(session), turn, self.clock(), text[:500], action))

    def completed_turns(self, patient, session):
        return self.db.execute("SELECT COUNT(*) FROM turns WHERE patient=? AND session=?", (patient, session)).fetchone()[0]

    def has_recorded_turn(self, patient, session, turn):
        return self.db.execute("SELECT 1 FROM turns WHERE patient=? AND session=? AND turn_id=?",
                               (patient, session, turn)).fetchone() is not None

    def cached_response(self, patient, session, turn, fingerprint):
        row = self.db.execute("SELECT fingerprint,result FROM responses WHERE patient=? AND session=? AND turn_id=?",
                              (patient, session, turn)).fetchone()
        if row and row["fingerprint"] != fingerprint:
            raise ValueError("An existing turn ID cannot be reused for different evidence")
        return json.loads(row["result"]) if row else None

    def cached_facts_are_current(self, patient, result):
        """Check approved facts the answer cited or the model saw before producing it."""
        return self.facts_are_current(patient, (*result.get("model_visible_memory_ids", []),
                                                *result.get("memory_evidence_ids", [])))

    def facts_are_current(self, patient, evidence_ids):
        fact_ids = {evidence_id.removeprefix("fact:") for evidence_id in evidence_ids if evidence_id.startswith("fact:")}
        if not fact_ids:
            return True
        now = self.clock()
        placeholders = ",".join("?" for _ in fact_ids)
        count = self.db.execute(f"""SELECT COUNT(*) FROM memories
            WHERE patient=? AND status='approved' AND created<=? AND expires>? AND source<>?
              AND id IN ({placeholders})""", (identity(patient), now, now, NEXT_DURATION_SOURCE, *fact_ids)).fetchone()[0]
        return count == len(fact_ids)

    def save_response(self, patient, session, turn, fingerprint, result):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO responses VALUES(?,?,?,?,?)",
                            (patient, session, turn, fingerprint, json.dumps(result, ensure_ascii=False, allow_nan=False)))

    def set_review_pending(self, patient, session, report):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO session_flags VALUES(?,?,?,?)",
                            (identity(patient), identity(session), "review_pending", json.dumps(report, ensure_ascii=False)))
        self.audit(patient, session, "patient_review_requested", report)

    def review_pending(self, patient, session):
        row = self.db.execute("SELECT payload FROM session_flags WHERE patient=? AND session=? AND key='review_pending'",
                              (identity(patient), identity(session))).fetchone()
        return json.loads(row["payload"]) if row else None

    def acknowledge_review(self, patient, session):
        with self.db:
            self.db.execute("DELETE FROM session_flags WHERE patient=? AND session=? AND key='review_pending'",
                            (identity(patient), identity(session)))
        self.audit(patient, session, "clinician_review_acknowledged", {"actor": "clinician"})

    def sync_journal(self, patient, session, directory):
        """Import the durable UI outbox. Never truncate the historical cycle stream."""
        identity(patient); identity(session)
        path = Path(directory) / "journal" / (thread_id(patient, session) + ".jsonl")
        if not path.is_file():
            return {"imported": 0, "sequence": 0}
        imported, previous, missing_legacy = 0, 0, 0
        with self.db, path.open("rb") as source:
            # Read the offset and apply event + projections under the same write lock.
            self.db.execute("BEGIN IMMEDIATE")
            row = self.db.execute("SELECT sequence FROM journal_offsets WHERE patient=? AND session=?", (patient, session)).fetchone()
            offset = row[0] if row else 0
            initial_offset = offset
            for line in source:
                if not line.endswith(b"\n"):
                    break  # Writer has not completed this line yet; retry on the next sync.
                item = read_journal_item(line, patient, session, previous)
                sequence = item["sequence"]
                missing_legacy += max(0, sequence - max(previous, initial_offset) - 1)
                previous = sequence
                if sequence <= offset:
                    continue
                data, kind = item["data"], item["kind"]
                data = {**data, "recorded_at": item.get("recorded_at")}
                recorded = item.get("recorded_at_epoch")
                recorded = recorded if finite(recorded) else self.clock()
                payload = json.dumps(data, ensure_ascii=False, allow_nan=False)
                cursor = self.db.execute("INSERT OR IGNORE INTO training_events VALUES(?,?,?,?,?,?)",
                    (patient, session, item["event_id"], kind, payload, recorded))
                offset = sequence
                if cursor.rowcount == 0:
                    saved = self.db.execute("SELECT kind,payload,created FROM training_events WHERE patient=? AND session=? AND event_id=?",
                                            (patient, session, item["event_id"])).fetchone()
                    if (saved["kind"] != kind or json.loads(saved["payload"]) != data or
                            (finite(item.get("recorded_at_epoch")) and saved["created"] != recorded)):
                        raise ValueError("Journal event ID was reused with different content")
                    continue
                state = data.get("state", {} if kind in SESSION_STATE_KINDS else None)
                if kind == "session_started" and "plan_application" in data:
                    self._validate_plan_application(patient, session, item["event_id"], data, recorded)
                publishes_state = kind in SESSION_STATE_KINDS or (kind in SESSION_TRANSITION_KINDS and "state" in data)
                if publishes_state:
                    if not isinstance(state, dict):
                        raise ValueError("Invalid training state in journal event")
                    existing = self.db.execute("SELECT profile FROM training_sessions WHERE patient=? AND session=?", (patient, session)).fetchone()
                    profile = json.dumps(data.get("profile", {}), ensure_ascii=False) if not existing else existing[0]
                    self.db.execute("INSERT INTO training_sessions VALUES(?,?,?,?,?,?) ON CONFLICT(patient,session) DO UPDATE SET state=excluded.state,updated=excluded.updated",
                        (patient, session, profile, json.dumps(state, ensure_ascii=False), recorded, recorded))
                elif kind == "cycles":
                    stream = data.get("stream")
                    if stream not in ("observation", "finalized"):
                        raise ValueError("Invalid cycle stream")
                    for record in data.get("records", []):
                        cycle = compact_cycle(record, stream)
                        if cycle:
                            self.db.execute("INSERT INTO gait_history VALUES(?,?,?,?,?) ON CONFLICT(patient,session,stream,cycle_id) DO UPDATE SET payload=excluded.payload",
                                (patient, session, stream, cycle["cycle_id"], json.dumps(cycle, ensure_ascii=False)))
                elif kind == "clinician_note":
                    text = str(data.get("text", ""))[:4000]
                    self.db.execute("INSERT OR IGNORE INTO clinician_notes VALUES(?,?,?,?,?,?,?)",
                        (patient, session, data["note_id"], text, json.dumps(note_keywords(text), ensure_ascii=False),
                         "local_quote_extraction", recorded))
                imported += 1
            if previous < initial_offset:
                raise ValueError("Journal ends before the archived offset")
            if missing_legacy:
                self.db.execute("INSERT INTO audit(patient,session,created,event,detail) VALUES(?,?,?,?,?)",
                    (patient, session, self.clock(), "journal_legacy_sequence_gap",
                     json.dumps({"missing_sequences": missing_legacy, "previous_offset": initial_offset, "sequence": offset})))
            self.db.execute("INSERT OR REPLACE INTO journal_offsets VALUES(?,?,?)", (patient, session, offset))
        return {"imported": imported, "sequence": offset, **({"legacy_missing_sequences": missing_legacy} if missing_legacy else {})}

    def training_state(self, patient, session):
        row = self.db.execute("SELECT state FROM training_sessions WHERE patient=? AND session=?", (identity(patient), identity(session))).fetchone()
        return json.loads(row[0]) if row else {}

    def history_context(self, patient, limit=3):
        patient = identity(patient)
        sessions = self.db.execute("SELECT session,state,created FROM training_sessions WHERE patient=? ORDER BY created DESC LIMIT ?",
                                   (patient, max(1, min(5, limit)))).fetchall()
        result = []
        for row in sessions:
            counts = {r[0]: r[1] for r in self.db.execute("SELECT stream,COUNT(*) FROM gait_history WHERE patient=? AND session=? GROUP BY stream", (patient, row[0]))}
            cycles = [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM gait_history WHERE patient=? AND session=? AND stream='observation' ORDER BY rowid DESC LIMIT 500", (patient, row[0]))]
            durations = [c["duration"] for c in cycles if c["duration"]]
            state = json.loads(row[1])
            result.append({"session": row[0], "counts": counts, "cycle_statistics_window": len(durations),
                           "mean_cycle_seconds": sum(durations) / len(durations) if durations else None,
                           "fatigue_points": [{k: p.get(k) for k in ("kind", "source_seconds", "active_elapsed_seconds", "occurred_at")}
                                              for p in state.get("fatigue_points", [])[-5:]],
                           "target_duration_seconds": state.get("target_duration_seconds"),
                           "active_elapsed_seconds": state.get("active_elapsed_seconds")})
        notes = self.db.execute("SELECT note_id,extracted,extraction_status,raw FROM clinician_notes WHERE patient=? ORDER BY created DESC LIMIT 3", (patient,)).fetchall()
        observations = []
        for row in notes:
            stored = json.loads(row[1])
            try:
                keywords = contextual_note_items(row[3], stored)
                projection = "source_context_verified" if keywords == stored else "source_context_restored"
            except ValueError:
                keywords, projection = note_keywords(row[3]), "local_context_fallback"
            observations.append({"note_id": row[0], "keywords": keywords, "source": "clinician_entered",
                                 "extraction_status": row[2], "context_projection": projection})
        return {"sessions": result, "clinical_observations": observations}

    def extract_note(self, patient, session, note_id, items):
        row = self.db.execute("SELECT raw FROM clinician_notes WHERE patient=? AND session=? AND note_id=?",
                              (identity(patient), identity(session), note_id)).fetchone()
        if not row:
            raise ValueError("Clinician note not found in trusted journal")
        validated = contextual_note_items(row[0], items)
        if not validated:
            return {"extracted": 0, "status": "kept_local_extraction"}
        with self.db:
            self.db.execute("UPDATE clinician_notes SET extracted=?,extraction_status='model_quote_validated' WHERE patient=? AND session=? AND note_id=?",
                            (json.dumps(validated, ensure_ascii=False), patient, session, note_id))
        return {"extracted": len(validated), "status": "model_quote_validated", "keywords": validated}

    def close(self):
        self.db.close()


def note_context_spans(text):
    """Keep semicolons, commas and line breaks inside their source sentence."""
    spans = []
    for match in re.finditer(r"[^。！？!?]+[。！？!?]*", text):
        start, end = match.span()
        while start < end and text[start].isspace(): start += 1
        while end > start and text[end - 1].isspace(): end -= 1
        if start < end: spans.append((start, end))
    return spans


def contextual_note_items(text, items):
    """Validate exact source matches, then retain context rather than isolated words.

    Topic labels do not assert symptom presence. Ambiguous matches across source
    sentences require a more specific quote; caller-supplied spans are untrusted.
    """
    if not isinstance(items, list) or len(items) > 12:
        raise ValueError("Provide at most 12 quoted note items")
    contexts, validated, seen = note_context_spans(text), [], set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Quoted note item must be an object")
        quote, category = item.get("quote"), item.get("category")
        if not isinstance(category, str) or category not in NOTE_CATEGORIES or not isinstance(quote, str) or not quote.strip():
            raise ValueError("Extracted note must quote the clinician's original words")
        matches = set()
        for match in re.finditer(re.escape(quote), text):
            spans = [(start, end) for start, end in contexts if start < match.end() and end > match.start()]
            if spans: matches.add((spans[0][0], spans[-1][1]))
        if not matches:
            raise ValueError("Extracted note must quote the clinician's original words")
        if len(matches) != 1:
            raise ValueError("Ambiguous note quote; include distinguishing source context")
        start, end = matches.pop()
        key = (category, start, end)
        if key not in seen:
            validated.append({"category": category, "quote": text[start:end], "source_span": [start, end]})
            seen.add(key)
    return validated


def note_keywords(text):
    """Fallback keeps full source sentences, including trailing negations."""
    mapping = {"fatigue": ("疲", "累", "休息"), "pain": ("痛", "疼", "不适"),
               "balance": ("平衡", "不稳", "摇晃"), "assistance": ("扶", "助行", "搀"),
               "asymmetry": ("左右", "对称", "患侧"), "timing": ("分钟", "秒", "周期", "步频", "变慢")}
    output = []
    for start, end in note_context_spans(text):
        part = text[start:end]
        categories = [kind for kind, words in mapping.items() if any(word in part for word in words)] or ["other"]
        for kind in categories:
            output.append({"category": kind, "quote": part, "source_span": [start, end]})
    return output[:12]
