"""Bind an identity check to one registered analysis, without inferring patient identity."""

import json
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field

from .contracts import ContractModel, Identifier
from .delegation_store import RunBusy, encoded, fingerprint, timestamp
from .memory import RevisionConflict


class PatientBinding(ContractModel):
    project: Identifier
    subject: Identifier
    emotion_record: Identifier
    identity_record: Identifier
    template: Identifier
    registration_ref: Identifier
    provenance: Literal["synthetic_fixture", "registered_research"]


class PatientRegistry(ContractModel):
    schema_version: Literal["patient-bindings-v1"] = "patient-bindings-v1"
    bindings: dict[Identifier, PatientBinding] = Field(default_factory=dict)

    @classmethod
    def load(cls, path):
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8-sig"))


class PatientWorkflowRequest(ContractModel):
    operation: Identifier
    binding: Identifier


class PatientWorkflows:
    def __init__(self, service, registry=None):
        self.service = service
        self.registry = registry
        with service.connect() as db:
            db.executescript("""CREATE TABLE IF NOT EXISTS patient_workflows (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, operation TEXT NOT NULL, binding TEXT NOT NULL,
                snapshot TEXT NOT NULL, identity_run TEXT NOT NULL UNIQUE REFERENCES jobs(id),
                emotion_run TEXT UNIQUE REFERENCES jobs(id), verification TEXT, created_at TEXT NOT NULL,
                UNIQUE(project,operation));
                CREATE TABLE IF NOT EXISTS patient_history_policy (project TEXT PRIMARY KEY);""")
            if registry is not None:
                db.execute("INSERT OR IGNORE INTO patient_history_policy VALUES (?)", (service.project,))

    def requires_history_verification(self):
        with self.service.connect() as db:
            return db.execute("SELECT 1 FROM patient_history_policy WHERE project=?",
                              (self.service.project,)).fetchone() is not None

    def _snapshot(self, binding_id):
        binding = self.registry.bindings.get(binding_id) if self.registry else None
        if binding is None or binding.project != self.service.project:
            raise KeyError("Patient session binding is not registered in this project.")
        asset = self.service.assets.config.records.get(binding.emotion_record, {})
        if asset.get("kind") != "emotion" or asset.get("subject_id") != binding.subject or not asset.get("sha256"):
            raise ValueError("The emotion record does not match the registered participant.")
        identities = self.service.identities
        if identities is None:
            raise ValueError("Patient workflows require a frozen identity registry.")
        query = identities.registry["records"].get(binding.identity_record, {})
        if query.get("template") != binding.template or binding.template not in identities.registry["templates"]:
            raise ValueError("Identity query does not match a registered claimed template.")
        return {"binding": binding.model_dump(mode="json"), "emotion_sha256": asset["sha256"],
                "emotion_model_sha256": self.service.assets.config.model_manifest_sha256,
                "identity_sha256": identities.registry["files"][query["file"]], **identities.public()}

    def available(self):
        if not self.registry:
            return []
        return [{"binding": name, "registration_ref": item.registration_ref, "provenance": item.provenance}
                for name, item in self.registry.bindings.items() if item.project == self.service.project]

    def _get(self, workflow_id):
        with self.service.connect() as db:
            row = db.execute("SELECT * FROM patient_workflows WHERE project=? AND id=?",
                             (self.service.project, workflow_id)).fetchone()
        if row is None:
            raise KeyError("Patient workflow was not found in this project.")
        return row

    def _by_run(self, column, run_id):
        with self.service.connect() as db:
            return db.execute(f"SELECT * FROM patient_workflows WHERE project=? AND {column}=?",
                              (self.service.project, run_id)).fetchone()

    def _is_current(self, row):
        try:
            return encoded(self._snapshot(row["binding"])) == row["snapshot"]
        except (KeyError, ValueError):
            return False

    def start(self, request):
        from .application import JobRequest

        service = self.service
        with service.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM patient_workflows WHERE project=? AND operation=?",
                                  (service.project, request.operation)).fetchone()
            if existing:
                if existing["binding"] != request.binding:
                    raise RevisionConflict("Operation already names a different patient workflow.")
                workflow_id = existing["id"]
            else:
                snapshot = self._snapshot(request.binding)
                workflow_id = "patient-" + uuid4().hex
                run_id = "run-" + uuid4().hex[:24]
                check = JobRequest(operation="id-" + workflow_id, mode="identity",
                                   record=snapshot["binding"]["identity_record"])
                service._insert_job(db, run_id, check)
                db.execute("INSERT INTO patient_workflows VALUES (?,?,?,?,?,?,NULL,NULL,?)",
                           (workflow_id, service.project, request.operation, request.binding, encoded(snapshot), run_id, timestamp()))
            db.commit()
        return self.resume(workflow_id)

    def _checked_identity(self, row):
        identity = self.service.status(row["identity_run"])
        if identity["status"] != "succeeded":
            return None
        outputs = (identity["result"] or {}).get("verifications", [])
        if len(outputs) != 1:
            return None
        try:
            observed, = self.service._report_model_evidence(row["identity_run"], outputs)
        except ValueError:
            return None
        snapshot = json.loads(row["snapshot"])
        if (observed.get("record_id") != snapshot["binding"]["identity_record"]
                or observed.get("input_sha256") != snapshot["identity_sha256"]
                or observed.get("identity_manifest_sha256") != snapshot["identity_manifest_sha256"]
                or observed.get("threshold_version") != snapshot["threshold_version"]):
            return None
        return observed

    def reconcile_identity(self, run_id):
        row = self._by_run("identity_run", run_id)
        if row is not None:
            self._advance(row["id"])

    def ensure_identity_scope(self, run_id):
        row = self._by_run("identity_run", run_id)
        if row is not None and not self._is_current(row):
            raise ValueError("The identity job no longer matches the current patient registration.")

    def _advance(self, workflow_id):
        from .application import JobRequest

        service = self.service
        try:
            with service.tasks.lease(service.project, "workflow-" + workflow_id):
                row = self._get(workflow_id)
                if row["verification"] is not None or not self._is_current(row):
                    return
                verified = self._checked_identity(row)
                if verified is None:
                    return
                followup = None
                with service.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    if verified["decision"] == "verified":
                        followup = "run-" + uuid4().hex[:24]
                        binding = json.loads(row["snapshot"])["binding"]
                        service._insert_job(db, followup, JobRequest(operation="emo-" + workflow_id, mode="emotion",
                                                                    record=binding["emotion_record"]))
                    db.execute("UPDATE patient_workflows SET verification=?,emotion_run=? WHERE id=?",
                               (encoded(verified), followup, workflow_id))
                    db.commit()
                if followup:
                    service._schedule(followup)
        except RunBusy:
            pass

    def resume(self, workflow_id):
        row = self._get(workflow_id)
        if self._is_current(row):
            self.service.resume(row["identity_run"])
            self._advance(workflow_id)
            row = self._get(workflow_id)
            if row["emotion_run"]:
                self.service.resume(row["emotion_run"])
        return self.status(workflow_id)

    def _authorized_identity(self, row, record):
        if (row is None or row["emotion_run"] is None or not self._is_current(row)
                or json.loads(row["snapshot"])["binding"]["emotion_record"] != record):
            raise ValueError("An active verified patient workflow is required for this recording.")
        registered = json.loads(row["verification"])
        measured = self._checked_identity(row)
        if measured is None or measured != registered or measured["decision"] != "verified":
            raise ValueError("Identity evidence no longer validates the registered workflow.")
        return measured

    def memory_for_job(self, request):
        row = self._by_run("emotion_run", request.thread)
        if row is not None:
            self._authorized_identity(row, request.record)
            return self.service.memory_config
        return None if self.requires_history_verification() else self.service.memory_config

    def authorize_history(self, workflow_id, record):
        if self.requires_history_verification():
            if not workflow_id:
                raise ValueError("Provide the verified patient workflow before querying history.")
            self._authorized_identity(self._get(workflow_id), record)

    def report_binding(self, run_id, record):
        row = self._by_run("emotion_run", run_id)
        if row is None:
            return None
        proof = self._authorized_identity(row, record)
        binding = json.loads(row["snapshot"])["binding"]
        return {"workflow_id": row["id"], "registration_ref": binding["registration_ref"],
                "provenance": binding["provenance"], "registration_sha256": fingerprint(json.loads(row["snapshot"])),
                "identity_run_id": row["identity_run"], "verification": proof}

    def registration_matches(self, workflow_id):
        return self._is_current(self._get(workflow_id))

    def status(self, workflow_id):
        row = self._get(workflow_id)
        identity = self.service._get(row["identity_run"])["status"]
        emotion = self.service._get(row["emotion_run"])["status"] if row["emotion_run"] else None
        evidence = json.loads(row["verification"]) if row["verification"] else None
        enabled = False
        if not self._is_current(row):
            phase = "registration_changed"
        elif identity in {"queued", "running"}:
            phase = "verifying"
        elif identity != "succeeded":
            phase = "verification_failed"
        elif evidence is None:
            phase = "awaiting_reconciliation"
        elif evidence["decision"] != "verified":
            phase = "identity_blocked"
        else:
            try:
                record = json.loads(row["snapshot"])["binding"]["emotion_record"]
                self._authorized_identity(row, record)
                enabled = self.service.memory_config is not None
                phase = {"succeeded": "completed", "queued": "analyzing", "running": "analyzing"}.get(emotion, "analysis_failed")
            except ValueError:
                phase = "invalid_verification"
        return {"workflow_id": workflow_id, "binding": row["binding"], "state": phase,
                "identity_run_id": row["identity_run"], "identity_decision": evidence["decision"] if evidence else None,
                "emotion_run_id": row["emotion_run"], "history_enabled": enabled,
                "emotion_record": json.loads(row["snapshot"])["binding"]["emotion_record"]}
