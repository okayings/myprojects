"""Local operator service shared by HTTP and MCP for live EEG jobs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import sqlite3
from threading import Lock
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field

from .asset_tools import sha256_file
from .capture import CaptureSignals, LiveRequest
from .clinician import ClinicianStore
from .contracts import ContractModel, Identifier, Role
from .delegation_store import RunBusy, TaskStore, encoded, fingerprint
from .emotion_runtime import EmotionRequest, open_emotion_runtime
from .experience import MemoryScope
from .identity_runtime import IdentityRequest, open_identity_runtime
from .literature import LiteratureStore
from .memory import RevisionConflict
from .memory_dependencies import audit_memory, configured_authority
from .memory_integration import create_memory_service
from .model_client import ModelServiceError
from .model_ledger import ModelLedger
from .model_runtime import ModelRequest, open_model_runtime
from .patient_workflow import PatientWorkflows
from .reports import ReportStore


class JobRequest(ContractModel):
    operation: Identifier
    record: Identifier
    mode: Literal["emotion","rms","quality","identity"] = "emotion"
    start_s: int = Field(default=0, ge=0)
    window_s: int | None = Field(default=None, ge=1, le=60)
    remember: bool = False


ReplayDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class ReplayFileMatch(ContractModel):
    sha256: ReplayDigest


class MatInputConfiguration(ContractModel):
    sha256: ReplayDigest
    variable: str = Field(min_length=1, max_length=64)
    layout: Literal["channels_first", "samples_first"]
    sampling_hz: int = Field(ge=1, le=8192)
    unit: Literal["uV", "mV", "V", "unknown"]
    channel_names: list[Annotated[str, Field(min_length=1, max_length=32)]] = Field(default_factory=list, max_length=512)


class ReplayRequest(ContractModel):
    operation: Identifier
    source: Identifier
    file_sha256: ReplayDigest | None = None


class JobCancelled(ModelServiceError):
    pass


class CancellableClient:
    def __init__(self, client, check):
        self.client, self.check = client, check
        self.config = client.config
        self.body = client.body
        self.redact = client.redact
        self.reserve_micro_usd = client.reserve_micro_usd

    def complete(self, messages):
        self.check()
        return self.client.complete(messages)


class ApplicationService:
    def __init__(self, folder, project, client, assets, *, identities=None, memory_config=None, captures=None,
                 literature_provider=None, patient_registry=None, replay_identities=None, replay_raw_hashes=None):
        self.folder = Path(folder)
        self.project = project
        self.client, self.assets, self.identities = client, assets, identities
        self.memory_config = memory_config
        self.captures = captures
        self.replay_identities = replay_identities or {}
        self.replay_raw_hashes = replay_raw_hashes or {}
        self.tasks = TaskStore(self.folder/"delegation")
        self.path = self.folder/"application.sqlite"
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, operation TEXT NOT NULL, request TEXT NOT NULL,
                status TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0, result TEXT,
                UNIQUE(project, operation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS capture_analysis_jobs (
                project TEXT NOT NULL, capture_id TEXT NOT NULL, version TEXT NOT NULL,
                run_id TEXT NOT NULL UNIQUE REFERENCES jobs(id), PRIMARY KEY(project, capture_id, version))""")
            db.execute("""CREATE TABLE IF NOT EXISTS replay_jobs (
                project TEXT NOT NULL, owner TEXT NOT NULL, operation TEXT NOT NULL, selection TEXT NOT NULL,
                run_id TEXT NOT NULL UNIQUE REFERENCES jobs(id), PRIMARY KEY(project, owner, operation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS replay_inputs (
                project TEXT NOT NULL, owner TEXT NOT NULL, record TEXT NOT NULL, source TEXT NOT NULL,
                PRIMARY KEY(project, record))""")
        self.clinician = ClinicianStore(self.connect, project)
        self.literature = LiteratureStore(self.connect, project, literature_provider)
        self.patients = PatientWorkflows(self, patient_registry)
        self.reports = ReportStore(self.connect, project, self.clinician, self.patients.registration_matches,
                                   self.memory_status)
        self.executor = ThreadPoolExecutor(max_workers=1,thread_name_prefix="eeg-job")
        self.job_guard = Lock()
        self.closing = False
        self.capture_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="eeg-capture") if captures else None
        self.capture_guard = Lock()
        self.scheduled_captures = set()
        if self.capture_executor:
            self.capture_executor.submit(self._recover_capture_analyses)

    def connect(self):
        db = sqlite3.connect(self.path,timeout=15,isolation_level=None)
        db.row_factory = sqlite3.Row
        return closing(db)

    def close(self):
        with self.job_guard:
            self.closing = True
        if self.capture_executor:
            with self.capture_guard:
                active = tuple(self.scheduled_captures)
            for capture_id in active:
                self.captures.stop(self.project, capture_id)
            self.capture_executor.shutdown(wait=True)
        self.executor.shutdown(wait=True)

    def _get(self, run_id):
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=? AND project=?",(run_id,self.project)).fetchone()
        if row is None:
            raise KeyError("Unknown run.")
        return row

    def _runtime_request(self, run_id, req):
        values = dict(project=self.project,thread=run_id,record=req.record, start_s=req.start_s,
                      window_s=req.window_s,remember=req.remember,max_model_calls=16,max_micro_usd=50_000)
        if req.mode == "identity":
            if req.record not in self.replay_identities and (self.identities is None or req.record not in self.identities.registered_records):
                raise ValueError("Identity query is not registered.")
            return IdentityRequest(**values)
        asset = self.assets.config.records.get(req.record)
        if req.mode in {"quality", "rms"} and asset is None and self._capture_signals(req.record):
            return ModelRequest(mode=req.mode, **values)
        if req.mode in {"quality", "rms"} and self._input_source(req.record) is not None:
            return ModelRequest(mode=req.mode, **values)
        required = "emotion" if req.mode == "emotion" else "edf"
        if not asset or asset["kind"] != required:
            raise ValueError("Recording is not registered for this operation.")
        if req.mode == "emotion":
            return EmotionRequest(**values)
        return ModelRequest(mode=req.mode,**values)

    def _capture_signals(self, record):
        if self.captures is None or not record.startswith("cap-") or record in self.assets.config.records:
            return None
        return CaptureSignals(self.captures, self.project, record)

    def capture_status(self, recording_ref):
        if self.captures is None:
            raise KeyError("No capture store is configured.")
        return self._capture_with_analysis(self.captures.status(self.project, recording_ref))

    def _capture_analysis_job(self, db, capture):
        return db.execute("""SELECT j.id,j.status,j.request FROM capture_analysis_jobs a
                             JOIN jobs j ON a.run_id=j.id
                             WHERE a.project=? AND a.capture_id=? AND a.version=?""",
                          (self.project, capture["id"], capture["version"])).fetchone()

    @staticmethod
    def _capture_window(capture):
        duration = capture["committed"] // capture["source"]["recording"]["sampling_hz"]
        length = min(10, duration)
        return {"start_s": duration - length, "window_s": length} if length else None

    def _capture_with_analysis(self, capture):
        if capture["request"].get("auto_analyze") is None:
            return capture
        if capture["recording_ref"] is None:
            status = "waiting_for_capture" if capture["state"] in {"created", "recording"} else "capture_unavailable"
            capture["analysis"] = {"status": status}
            return capture
        with self.connect() as db:
            job = self._capture_analysis_job(db, capture)
        if job is not None:
            request = json.loads(job["request"])
            capture["analysis"] = {"run_id": job["id"], "status": job["status"],
                                   "window": {key: request[key] for key in ("start_s", "window_s")}}
        else:
            window = self._capture_window(capture)
            capture["analysis"] = ({"status": "awaiting_dispatch", "window": window}
                                   if window else {"status": "insufficient_samples"})
        return capture

    def _dispatch_capture_analysis(self, capture, *, recovering=False):
        if capture["recording_ref"] is None or capture["request"].get("auto_analyze") is None:
            return
        window = self._capture_window(capture)
        if not window:
            return
        with self.connect() as db:
            job = self._capture_analysis_job(db, capture)
        if job is None:
            # Hash the sealed blocks outside the application transaction.
            try:
                self.captures.sealed(self.project, capture["id"])
            except ValueError:
                return  # The invalid capture now exposes its integrity error in capture status.
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                job = self._capture_analysis_job(db, capture)
                if job is None:
                    run_id = "run-" + uuid4().hex[:24]
                    request = JobRequest(operation=uuid4().hex, record=capture["id"], mode="rms", **window)
                    self._insert_job(db, run_id, request)
                    db.execute("INSERT INTO capture_analysis_jobs VALUES (?,?,?,?)",
                               (self.project, capture["id"], capture["version"], run_id))
                    job = {"id": run_id, "status": "queued"}
                db.commit()
        if recovering and job["status"] in {"running", "interrupted"}:
            self.resume(job["id"])
        elif job["status"] == "queued":
            self._schedule(job["id"])

    def _recover_capture_analyses(self):
        for capture_id in self.captures.completed_for_analysis(self.project):
            try:
                self._dispatch_capture_analysis(self.captures.status(self.project, capture_id), recovering=True)
            except (ValueError, sqlite3.Error):
                logging.getLogger(__name__).exception("Could not resume sealed capture analysis %s", capture_id)

    def capture_sources(self):
        return [{"source": name, "sampling_hz": spec.sampling_hz, "channel_count": len(spec.channels),
                 "input_kind": spec.input_kind} for name, spec in self.captures.config.lsl_streams.items()] if self.captures else []

    def start_live_capture(self, body):
        if self.captures is None:
            raise ValueError("No capture store is configured.")
        request = LiveRequest(project=self.project, operation=body.operation, record=body.source,
                              sample_count=body.sample_count, auto_analyze=body.auto_analyze)
        capture_id = self.captures.submit_live(request)
        with self.capture_guard:
            state = self.capture_status(capture_id)
            if state["state"] == "created" and capture_id not in self.scheduled_captures:
                self.scheduled_captures.add(capture_id)
                self.capture_executor.submit(self._capture_live, capture_id)
            elif state.get("analysis", {}).get("status") == "awaiting_dispatch":
                self.capture_executor.submit(self._dispatch_capture_analysis, state)
        return state

    def _capture_live(self, capture_id):
        try:
            capture = self.captures.live(self.project, capture_id)
            self._dispatch_capture_analysis(capture)
        except RunBusy:
            pass
        finally:
            with self.capture_guard:
                self.scheduled_captures.discard(capture_id)

    def stop_live_capture(self, capture_id):
        if self.captures is None:
            raise KeyError("No capture store is configured.")
        return self._capture_with_analysis(self.captures.stop(self.project, capture_id))

    def capture_preview(self, capture_id):
        if self.captures is None:
            raise KeyError("No capture store is configured.")
        return self.captures.preview(self.project, capture_id)

    def _runtime(self, request, client, check=None):
        fault = (lambda point, detail: check()) if check else None
        if request.mode == "identity":
            self.patients.ensure_identity_scope(request.thread)
            replay = self.replay_identities.get(request.record)
            signals = replay[1]() if replay else self.identities
            return open_identity_runtime(self.folder,signals=signals,client=client,fault=fault)
        factory = open_emotion_runtime if request.mode == "emotion" else open_model_runtime
        signals = self._capture_signals(request.record) if request.mode in {"rms", "quality"} else None
        if signals is None and request.mode in {"rms", "quality"}:
            direct = self._input_source(request.record)
            if direct is not None:
                mat = direct.get("mat")
                suffix = ".mat" if mat is not None else ".edf"
                signals = self.assets.for_input(request.record, self.input_folder / (request.record+suffix),
                                                self._replay_file_hash(direct), mat=mat)
        return factory(self.folder,signals=signals or self.assets,client=client,
                       memory_config=self.patients.memory_for_job(request),fault=fault)

    def submit(self, req):
        run_id = "run-"+uuid4().hex[:24]
        self._runtime_request(run_id,req)
        capture = self._capture_signals(req.record) if req.mode in {"rms", "quality"} else None
        if capture is not None:
            capture.inspect(req.record)
        payload = encoded(req.model_dump(mode="json"))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id, request FROM jobs WHERE project=? AND operation=?",
                             (self.project,req.operation)).fetchone()
            if row and row["request"] != payload:
                raise RevisionConflict("Operation already names a different request.")
            if row:
                run_id = row["id"]
            else:
                self._insert_job(db, run_id, req)
            db.commit()
        return self._schedule(run_id)

    def _insert_job(self, db, run_id, request):
        db.execute("INSERT INTO jobs VALUES (?,?,?,?,'queued',0,NULL)",
                   (run_id, self.project, request.operation, encoded(request.model_dump(mode="json"))))
        if request.mode != "identity":
            self.clinician.bind(db, request.record, run_id)

    def replay_sources(self):
        sources = []
        for record, spec in self.assets.config.records.items():
            mode = {"emotion": "emotion", "edf": "rms"}.get(spec["kind"])
            if mode:
                sources.append({"source": "asset-"+record, "record": record, "mode": mode, "version": spec["sha256"],
                                "kind": "native_emotion" if mode == "emotion" else "edf"})
        if self.identities:
            for record in sorted(self.identities.registered_records):
                sources.append({"source": "id-"+record, "record": record, "mode": "identity",
                                "version": self.identities.manifest_sha256, "kind": "prepared_identity"})
        for record, (version, _) in self.replay_identities.items():
            sources.append({"source": "raw-"+record, "record": record, "mode": "identity", "version": version,
                            "kind": "raw_identity"})
        return sources

    def _replay_file_hash(self, source):
        record, kind = source["record"], source["kind"]
        if kind == "raw_identity":
            return self.replay_raw_hashes.get(record)
        if kind == "prepared_identity":
            registry = self.identities.registry
            return registry["files"][registry["records"][record]["file"]]
        return source.get("file_sha256", source["version"])

    @property
    def input_folder(self):
        return self.folder/"file-inputs"

    def _input_source(self, record, owner=None):
        if not record.startswith("input-"):
            return None
        with self.connect() as db:
            row = db.execute("SELECT source, owner FROM replay_inputs WHERE project=? AND record=?",
                             (self.project, record)).fetchone()
        return json.loads(row["source"]) if row and (owner is None or owner == row["owner"]) else None

    @staticmethod
    def _publish_input_file(staged, target, checksum):
        try:
            os.link(staged, target)
        except FileExistsError:
            if sha256_file(target) != checksum:
                raise RevisionConflict("The sealed input file's digest has changed.") from None

    def _adopt_file_input(self, owner, staged, checksum, mat=None):
        version = checksum if mat is None else fingerprint([checksum, mat])
        record = "input-" + fingerprint([owner, version])[:32]
        suffix = ".edf" if mat is None else ".mat"
        target = self.input_folder / (record+suffix)
        existing = self._input_source(record, owner)
        if existing is not None and target.is_file() and sha256_file(target) == checksum:
            return existing
        details = self.assets.for_input(record, staged, checksum, mat=mat).inspect_quality(record)
        info = details["recording"]
        source = {"source": record, "record": record, "version": version, "kind": "uploaded_edf", "mode": "rms",
                  "sampling_hz": info["sampling_hz"], "channel_count": len(info["channels"]),
                  "duration_s": info["duration_s"], "quality": details["quality"]}
        if mat is not None:
            source.update(kind="uploaded_mat", file_sha256=checksum, mat=mat,
                          mode="quality" if mat["unit"] == "unknown" else "rms")
        self._publish_input_file(staged, target, checksum)
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO replay_inputs VALUES (?,?,?,?)",
                       (self.project, owner, record, encoded(source)))
        return self._input_source(record, owner)

    def ingest_edf(self, owner, staged, checksum):
        return self._adopt_file_input(owner, staged, checksum)

    def _mat_draft_path(self, owner, checksum):
        return self.input_folder / ("mat-draft-"+fingerprint([owner, checksum])+".mat")

    def ingest_mat(self, owner, staged, checksum):
        catalog = self.assets.inspect_mat(staged, checksum)
        self._publish_input_file(staged, self._mat_draft_path(owner, checksum), checksum)
        return {"sha256": checksum, **catalog}

    def configure_mat(self, owner, request):
        staged = self._mat_draft_path(owner, request.sha256)
        if not staged.is_file():
            raise KeyError("MAT has not been uploaded by this account.")
        mat = request.model_dump(exclude={"sha256"}, mode="json")
        names = [name.strip() for name in mat["channel_names"]]
        if any(not name or not name.isprintable() for name in names):
            raise ValueError("请填写有效的通道名称。")
        mat["channel_names"] = names
        return self._adopt_file_input(owner, staged, request.sha256, mat=mat)

    def match_replay_file(self, sha256):
        matches = []
        for source in self.replay_sources():
            if self._replay_file_hash(source) != sha256:
                continue
            entry = dict(source)
            if source["kind"] == "native_emotion":
                start = self.assets.config.records[source["record"]].get("sample_start")
                if type(start) is int:
                    entry["start_sample"] = start
            matches.append(entry)
        return matches

    def start_replay(self, request, owner):
        selection = self._input_source(request.source, owner)
        if selection is None:
            selection = next((item for item in self.replay_sources() if item["source"] == request.source), None)
        if selection is None:
            raise KeyError("Unknown registered EEG replay.")
        if request.file_sha256 is not None and request.file_sha256 != self._replay_file_hash(selection):
            raise RevisionConflict("The selected EEG no longer matches the registered file.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT selection,run_id FROM replay_jobs WHERE project=? AND owner=? AND operation=?",
                             (self.project, owner, request.operation)).fetchone()
            if row:
                if row["selection"] != encoded(selection):
                    raise RevisionConflict("The operation already selected a different EEG source.")
                run_id = row["run_id"]
            else:
                run_id = "run-"+uuid4().hex[:24]
                job = JobRequest(operation="replay-"+uuid4().hex, record=selection["record"], mode=selection["mode"])
                self._runtime_request(run_id, job)
                self._insert_job(db, run_id, job)
                db.execute("INSERT INTO replay_jobs VALUES (?,?,?,?,?)",
                           (self.project, owner, request.operation, encoded(selection), run_id))
            db.commit()
        self.resume(run_id)
        return self.replay_status(run_id, owner)

    def replay_status(self, run_id, owner):
        with self.connect() as db:
            row = db.execute("SELECT selection FROM replay_jobs WHERE project=? AND owner=? AND run_id=?",
                             (self.project, owner, run_id)).fetchone()
        if row is None:
            raise KeyError("Unknown EEG replay for this account.")
        state = self.status(run_id)
        roles = {task["task_id"]: task["envelope"]["agent_role"] for task in self.tasks.tasks(self.project, run_id)}
        trace = []
        for call in self.tasks.calls(self.project, run_id):
            result = json.loads(call["output"]) if call["output"] else {}
            evidence = {key: result[key] for key in ("artifact_id", "recipe", "required_recipe", "sampling_hz",
                                                      "decision", "window_s", "compatible") if key in result}
            quality = result.get("quality")
            if isinstance(quality, dict) and isinstance(quality.get("pass"), bool):
                evidence["quality_pass"] = quality["pass"]
            trace.append({"id": call["id"], "tool": call["capability"], "role": roles.get(call["task_id"]),
                          "state": call["state"], "evidence": evidence})
        result = state["result"] or {}
        return {"run_id": run_id, "status": state["status"], "source": json.loads(row["selection"]),
                "controller": "offline_policy" if self.client.config.model == "local-replay-policy" else "configured",
                "trace": trace, "result": {key: result[key] for key in ("predictions", "verifications", "measurements", "recording_checks")
                                          if key in result and state["status"] == "succeeded"}}

    def replay_history(self, owner):
        with self.connect() as db:
            rows = db.execute("""SELECT r.selection,r.run_id,j.status FROM replay_jobs r JOIN jobs j ON j.id=r.run_id
                                 WHERE r.project=? AND r.owner=? ORDER BY r.rowid DESC LIMIT 20""", (self.project, owner))
            return [{"source": json.loads(row["selection"]), "run_id": row["run_id"], "status": row["status"]}
                    for row in rows]
    def _schedule(self, run_id):
        with self.job_guard:
            if not self.closing and self._get(run_id)["status"] == "queued":
                self.executor.submit(self._execute,run_id)
        return self.status(run_id)

    def _check_cancel(self, run_id):
        if self._get(run_id)["cancelled"]:
            raise JobCancelled("Cancelled at an execution boundary.")

    @staticmethod
    def _public_result(result):
        keys = ("status","analysis_type","controller_source","provider","model","model_calls",
                "tool_calls","local_cost_micro_usd","predictions","verifications","write","review")
        public = {key:result[key] for key in keys if key in result}
        public["tasks"] = [{"task_id":row["task_id"],"role":row["envelope"]["agent_role"],"state":row["state"]}
                           for row in result.get("tasks",[])]
        return public

    def _edf_result(self, run_id, request):
        mode = request["mode"]
        measurement = mode == "rms"
        data_type, kind = ("rms", "measurement") if measurement else ("metadata", "quality_check")
        artifacts = self.tasks.objects(self.project, run_id, "artifact")
        evidence = self.tasks.objects(self.project, run_id, "evidence")
        checked = []
        for evidence_id, item in evidence.items():
            proof = item["metadata"]
            source = proof["source_ref"]
            if proof["kind"] != kind or source["kind"] != "artifact":
                continue
            artifact = artifacts.get(source["ref_id"])
            if artifact is None:
                continue
            metadata, values = artifact["metadata"], artifact["content"]
            if (metadata["data_type"] != data_type or metadata["source_record_ids"] != [request["record"]]
                    or metadata["checksum_sha256"] != fingerprint(values)
                    or (measurement and values != proof["values"])):
                continue
            entry = {"artifact_id": source["ref_id"], "evidence_id": evidence_id,
                     "record_ids": metadata["source_record_ids"], "sampling_hz": metadata["sampling_hz"],
                     "artifact_sha256": metadata["checksum_sha256"]}
            if measurement:
                entry.update(window=metadata["window"], unit=metadata["unit"], rms_uv=values)
            else:
                entry.update(inspection="metadata_only", channels=metadata["channels"], duration_s=values["duration_s"])
            checked.append(entry)
        key = "measurements" if measurement else "recording_checks"
        conclusion = "Channel RMS computed for the registered window." if measurement else "Recording metadata inspected."
        return {"analysis_type": mode, key: checked,
                "conclusion": conclusion if checked else "Registered EDF evidence is unavailable."}

    def _execute(self, run_id):
        try:
            with self.tasks.lease(self.project,"application-"+run_id):
                self._execute_locked(run_id)
        except RunBusy:
            return
        self.patients.reconcile_identity(run_id)

    def _execute_locked(self, run_id):
        with self.connect() as db:
            changed = db.execute("UPDATE jobs SET status='running' WHERE id=? AND status='queued' AND cancelled=0",
                                 (run_id,)).rowcount
        if not changed:
            return
        row = self._get(run_id)
        def check():
            self._check_cancel(run_id)
        try:
            request = self._runtime_request(run_id,JobRequest.model_validate_json(row["request"]))
            check()
            with self._runtime(request,CancellableClient(self.client,check),check) as runtime:
                result = self._public_result(runtime.run(request))
            status = result["status"]
        except Exception as exc:
            status, result = "failed", {"error_type":type(exc).__name__}
        with self.connect() as db:
            db.execute("""UPDATE jobs SET status=CASE WHEN cancelled THEN 'cancelled' ELSE ? END,
                          result=CASE WHEN cancelled THEN NULL ELSE ? END WHERE id=?""",
                       (status,encoded(result),run_id))

    def status(self, run_id):
        row = self._get(run_id)
        request = json.loads(row["request"])
        result = json.loads(row["result"]) if row["result"] else None
        # An operator can withdraw an outstanding proposal after analysis finishes.
        # Keep the analysis evidence, but no longer surface the proposal as actionable.
        if row["status"] == "cancelled" and result is not None:
            result.update(status="cancelled", review=None)
        if result is not None and result.get("status") in {"succeeded", "pending_review"}:
            if request["mode"] in {"rms", "quality"}:
                result.update(self._edf_result(run_id, request))
                manifest = self.tasks.objects(self.project, run_id, "runtime").get("asset-manifest")
                if manifest and manifest["content"].get("origin") in {"edf_replay", "lsl_stream"}:
                    result["capture_source"] = manifest["content"]
        try:
            events = self.tasks.events(self.project,run_id)
        except KeyError:
            events = []
        context = {}
        if request["mode"] != "identity":
            original, current, chain = self.clinician.for_run(request["record"], run_id)
            context = {"context": {"record": request["record"], "input_revision": original,
                                   "current_revision": current["revision"],
                                   "is_current": original == current["revision"] and chain["latest_run_id"] == run_id,
                                   **chain}}
        memory = self.memory_status(run_id)
        return {"run_id":run_id,"status":row["status"],"cancel_requested":bool(row["cancelled"]),
                "result":result, **context, **({"memory": memory} if memory["dependencies"] else {}),
                "events":[{key:event[key] for key in ("seq","task_id","kind","created_at")} for event in events]}

    def memory_status(self, run_id):
        return audit_memory(self.tasks, self.project, run_id, configured_authority(self.memory_config))

    def registered_session(self, record):
        if record not in self.assets.config.records:
            self.capture_status(record)

    def record_state(self, record):
        self.registered_session(record)
        return self.clinician.current(record)

    def update_record_state(self, record, update, actor):
        self.registered_session(record)
        return self.clinician.append(record, update, actor)

    def record_state_events(self, record, after):
        self.registered_session(record)
        return self.clinician.events(record, after)

    def change_analysis_window(self, parent_run_id, update, actor):
        parent = JobRequest.model_validate_json(self._get(parent_run_id)["request"])
        if parent.mode != "rms":
            raise ValueError("Only RMS analysis permits a new measurement window.")
        with self.connect() as db:
            previous, _ = self.clinician.existing_event(db, parent.record, update, parent_run_id)
        if previous is None:
            signals = self._capture_signals(parent.record) or self.assets
            details = signals.inspect(parent.record)
            if update.start_s + update.window_s > details.duration_s:
                raise ValueError("The requested analysis window exceeds the registered recording.")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing, _ = self.clinician.existing_event(db, parent.record, update, parent_run_id)
            if existing:
                event = existing
                run_id = db.execute("SELECT run_id FROM run_reanalysis WHERE event_id=?", (event["event_id"],)).fetchone()[0]
            else:
                chain = self.clinician.lineage(db, parent_run_id)
                if chain["latest_run_id"] != parent_run_id:
                    raise RevisionConflict("A newer analysis already exists for this window change.")
                event = self.clinician.append_event(db, parent.record, update, actor, parent_run_id)
                run_id = "run-" + uuid4().hex[:24]
                next_request = JobRequest(operation="window-" + event["event_id"], record=parent.record,
                                          mode="rms", start_s=update.start_s, window_s=update.window_s)
                self._insert_job(db, run_id, next_request)
                db.execute("""UPDATE jobs SET status='cancelled',cancelled=1 WHERE status='queued' AND id IN
                              (SELECT run_id FROM run_reanalysis WHERE root_run_id=?)""", (chain["root_run_id"],))
                db.execute("INSERT INTO run_reanalysis VALUES (?,?,?,?,?)",
                           (run_id, chain["root_run_id"], parent_run_id, event["event_id"], event["revision"]))
            db.commit()
        return {"event": event, "run": self._schedule(run_id)}

    def current_conclusion(self, run_id):
        state = self.status(run_id)
        if "context" not in state:
            record = json.loads(self._get(run_id)["request"])["record"]
            result = state["result"] or {}
            verifications = result.get("verifications") if state["status"] == "succeeded" else None
            return {"run_id": run_id, "record": record, "revision": None, "input_revision": None,
                    "analysis_status": state["status"], "observation": None,
                    "status": "ready" if verifications else "awaiting_evidence",
                    "evidence": {"verifications": verifications} if verifications else {}, "method": "registered_identity_evidence"}
        original, current, chain = self.clinician.for_run(state["context"]["record"], run_id)
        result = state["result"] or {}
        evidence = {}
        memory = state.get("memory", {"state": "not_used", "dependencies": []})
        replaced = chain["latest_run_id"] != run_id
        if state["status"] == "succeeded" and not replaced:
            evidence = {key: result[key] for key in ("measurements", "recording_checks", "predictions") if result.get(key)}
        outcome = "superseded" if replaced else "memory_review_required" if memory["state"] == "review_required" else "ready" if evidence else "awaiting_evidence"
        return {"run_id": run_id, "record": current["record"], "revision": current["revision"],
                "input_revision": original, "analysis_status": state["status"], "observation": current["event"],
                "status": outcome, "evidence": evidence, "memory": memory,
                "capture_source": result.get("capture_source"),
                "lineage": chain,
                "method": "local_observation_and_registered_tool_evidence"}

    def search_literature(self, request):
        with self.tasks.lease(self.project, "literature-" + request.operation):
            return self.literature.search(request)

    def _report_model_evidence(self, run_id, entries):
        artifacts = self.tasks.objects(self.project, run_id, "artifact")
        evidence = self.tasks.objects(self.project, run_id, "evidence")
        checked = []
        for entry in entries:
            artifact_id = entry["artifact_id"]
            artifact = artifacts.get(artifact_id)
            if (artifact is None or artifact["metadata"]["checksum_sha256"] != fingerprint(artifact["content"])
                    or entry != {"artifact_id": artifact_id, **artifact["content"]}):
                raise ValueError("Registered inference evidence is missing or invalid.")
            references = [key for key, item in evidence.items()
                          if item["metadata"]["source_ref"] == {"kind": "artifact", "ref_id": artifact_id}]
            if not references:
                raise ValueError("Registered inference result has no evidence reference.")
            checked.append({**entry, "evidence_ids": references})
        return checked

    def create_report(self, run_id, body):
        with self.connect() as db:
            previous = self.reports.existing(db, run_id, body)
        if previous is not None:
            return previous
        state = self.status(run_id)
        if state["status"] != "succeeded":
            raise ValueError("A report requires completed analysis evidence.")
        request = json.loads(self._get(run_id)["request"])
        result = state["result"]
        mode = request["mode"]
        context = self.current_conclusion(run_id) if mode != "identity" else {}
        if context.get("status") == "memory_review_required":
            raise RevisionConflict("Recalled memory changed; repeat analysis before generating a current report.")
        evidence = context.get("evidence", {})
        for key in ("predictions", "verifications"):
            if result.get(key):
                evidence[key] = self._report_model_evidence(run_id, result[key])
        binding = self.patients.report_binding(run_id, request["record"]) if mode == "emotion" else None
        if binding:
            evidence["predictions"] = [{**item, "source_run_id": run_id} for item in evidence["predictions"]]
            evidence["verifications"] = [{**binding.pop("verification"), "source_run_id": binding["identity_run_id"]}]
        if not evidence:
            raise ValueError("No checked tool evidence is available for this report.")
        conclusion = {"rms": "已计算所选时间窗的逐通道 RMS。",
                      "quality": "已检查登记记录的元数据。",
                      "emotion": "已获得冻结模型对该脑电窗口的情绪类别概率。",
                      "identity": "已依据登记模板和冻结阈值执行 EEG 身份核验。"}[mode]
        content = {"record": request["record"], "mode": mode, "context_revision": context.get("revision"),
                   "input_revision": context.get("input_revision"), "observation": context.get("observation"),
                   "capture_source": result.get("capture_source"), "conclusion": conclusion, "evidence": evidence,
                   **({"patient_workflow": binding} if binding else {}),
                   **({"memory_dependencies": context["memory"]["dependencies"]}
                      if context.get("memory", {}).get("dependencies") else {}),
                   "execution": {key: result[key] for key in ("model", "controller_source", "tool_calls") if key in result},
                   "literature": [self.literature.get(source_id) for source_id in body.literature_ids]}
        return self.reports.create(run_id, body, content)

    def cancel(self, run_id):
        self._get(run_id)
        with self.connect() as db:
            db.execute("""UPDATE jobs SET cancelled=1, status=CASE WHEN status IN ('queued','pending_review','interrupted')
                          THEN 'cancelled' ELSE status END WHERE project=? AND id=?
                          AND status IN ('queued','running','pending_review','interrupted')""",(self.project,run_id))
        if self._get(run_id)["status"] == "running":
            try:
                with (self.tasks.lease(self.project, "application-" + run_id),
                      self.tasks.lease(self.project, run_id)):
                    # A process can exit before applying the cancellation flag. Keep
                    # uncertain model charges in the ledger without restarting the job.
                    ModelLedger(self.tasks).recover(self.project, run_id)
                    with self.connect() as db:
                        db.execute("""UPDATE jobs SET status='cancelled', result=NULL
                                      WHERE project=? AND id=? AND status='running' AND cancelled=1""",
                                   (self.project, run_id))
            except RunBusy:
                pass  # The live worker applies cancellation at an execution boundary.
        return self.status(run_id)

    def resume(self, run_id):
        self._get(run_id)
        try:
            with self.tasks.lease(self.project,"application-"+run_id):
                with self.connect() as db:
                    db.execute("""UPDATE jobs SET status=CASE WHEN cancelled THEN 'cancelled' ELSE 'queued' END
                                  WHERE project=? AND id=? AND status IN ('running','reviewing','interrupted')""",
                               (self.project,run_id))
        except RunBusy:
            return self.status(run_id)
        return self._schedule(run_id)

    def review(self, run_id, approved):
        with self.tasks.lease(self.project,"application-"+run_id):
            return self._review_locked(run_id,approved)

    def _review_locked(self, run_id, approved):
        row = self._get(run_id)
        if approved and self.memory_status(run_id)["state"] == "review_required":
            raise RevisionConflict("Recalled memory changed; repeat analysis before approval.")
        with self.connect() as db:
            claimed = db.execute("UPDATE jobs SET status='reviewing' WHERE id=? AND status='pending_review'",
                                 (run_id,)).rowcount
        if not claimed:
            raise RevisionConflict("No pending review for this run.")
        try:
            request = self._runtime_request(run_id,JobRequest.model_validate_json(row["request"]))
            with self._runtime(request,self.client) as runtime:
                output = self._public_result(runtime.resume(self.project,run_id,approve=approved))
        except Exception:
            with self.connect() as db:
                db.execute("UPDATE jobs SET status='pending_review' WHERE id=?",(run_id,))
            raise
        with self.connect() as db:
            db.execute("UPDATE jobs SET status=?,result=? WHERE id=?",(output["status"],encoded(output),run_id))
        return self.status(run_id)

    def _experience(self):
        if not self.memory_config:
            raise ValueError("Experience store is not configured.")
        return create_memory_service(self.memory_config,self.tasks)

    def query_experience(self, record, role: Role, query, workflow_id=None):
        asset = self.assets.config.records.get(record,{})
        if asset.get("kind") != "emotion" or role not in {"data_processing","recognition_analysis"}:
            raise ValueError("Experience query needs a registered emotion record and compatible role.")
        self.patients.authorize_history(workflow_id, record)
        service = self._experience()
        try:
            scope = MemoryScope(project=self.project,subject_id="local-"+asset["subject_id"],
                                family="emotion",model_version=self.assets.config.model_manifest_sha256,
                                recipe="frozen8271-native10s-v1")
            return service.retrieve(scope,role,query)
        finally:
            service.backend.close()

    def review_experience(self, memory_id, operation, approved):
        service = self._experience()
        try:
            if approved:
                service.approve(self.project,memory_id,operation)
                return {"state":"active","index":service.sync(self.project)}
            service.revoke(self.project,memory_id,operation,"operator declined")
            return {"state":"revoked"}
        finally:
            service.backend.close()

    def correct_experience(self, memory_id, operation, text):
        service = self._experience()
        try:
            proposed = service.correct(self.project,memory_id,operation,text)
            return {"state":"proposed","memory_id":proposed}
        finally:
            service.backend.close()
