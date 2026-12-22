from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService, JobRequest
from eeg_memory.delegation_store import fingerprint
from eeg_memory.emotion_runtime import open_emotion_runtime
from eeg_memory.experience import Experience, ExperienceStore, MemoryScope, MemoryService
from eeg_memory.model_client import DeepSeekConfig
from eeg_memory.patient_workflow import PatientBinding, PatientRegistry
from scripts.verify_i06 import OfflineFixedWindowController
from test_emotion_runtime import OfflineAssets
from test_experience import OfflineIndex


class SyntheticIdentity:
    def __init__(self):
        self.registry = {"records": {"claim-ok": {"file": "a.npy", "template": "claimed"},
                                     "claim-denied": {"file": "b.npy", "template": "claimed"}},
                         "files": {"a.npy": "1" * 64, "b.npy": "2" * 64}, "templates": {"claimed": 0},
                         "threshold": .8, "threshold_version": "fixture-threshold"}
        self.config = self

    @property
    def registered_records(self):
        return frozenset(self.registry["records"])

    def public(self):
        return {"identity_manifest_sha256": fingerprint(self.registry), "threshold_version": "fixture-threshold"}

    def inspect_quality(self, record):
        value = self.registry["records"][record]
        return {"record_id": record, "shape": [18, 1200], "sampling_hz": 300,
                "input_sha256": self.registry["files"][value["file"]], "quality": {"pass": True}, "recipe": "identity-car-v1"}

    def verify(self, record, input_sha256):
        score = .95 if record == "claim-ok" else .35
        return {**self.inspect_quality(record), "input_sha256": input_sha256, "score": score,
                "threshold": .8, "threshold_version": "fixture-threshold",
                "decision": "verified" if score >= .8 else "rejected"}


class PatientWorkflowTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.assets = OfflineAssets()
        self.assets.config.records["opaque-1"]["sha256"] = "3" * 64
        self.identities = SyntheticIdentity()
        config = dict(project="p", subject="S1", emotion_record="opaque-1", template="claimed",
                      registration_ref="fixture-registration", provenance="synthetic_fixture")
        self.registry = PatientRegistry(bindings={
            "match": PatientBinding(identity_record="claim-ok", **config),
            "impostor": PatientBinding(identity_record="claim-denied", **config),
            "mismatched": PatientBinding(identity_record="claim-ok", **{**config, "subject": "S2"}),
        })
        self.token = "fixture-local-operator-token"
        self.headers = {"Authorization": "Bearer " + self.token}

    def service(self, **options):
        controller = OfflineFixedWindowController(DeepSeekConfig(api_key="fixture-joint", model="offline-joint"))
        return ApplicationService(self.root, "p", controller, self.assets, identities=self.identities, **options)

    def await_state(self, http, url, target):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            response = http.get(url)
            response.raise_for_status()
            result = response.json()
            if result.get("state", result.get("status")) == target:
                return result
            sleep(.05)
        self.fail(f"Expected {target}, observed {result}")

    def test_verified_binding_releases_history_and_combines_registered_evidence(self):
        history = self.root / "history.sqlite"
        memory_config = self.root / "memory.json"
        memory_config.write_text(json.dumps({"experience_db": str(history)}), encoding="utf-8")
        service = self.service(patient_registry=self.registry, memory_config=memory_config)
        memory = MemoryService(ExperienceStore(history), OfflineIndex(), service.tasks)
        fixture = {"sampling_hz": 250}
        service.tasks.create("p", "previous", {})
        service.tasks.put_object("p", "previous", "artifact", "sample", {
            "checksum_sha256": fingerprint(fixture), "scope": {"project_id": "p", "subject_id": "local-S1"}}, fixture)
        memory.add(Experience(memory_id="history-fixture", operation_id="seed", scope=MemoryScope(
            project="p", subject_id="local-S1", family="emotion", model_version="a"*64, recipe="frozen8271-native10s-v1"),
            roles=("data_processing",), kind="event", text="Check the fixed input window protocol.",
            sources=(memory.source("p", "previous", "artifact", "sample"),), event_time=datetime.now(timezone.utc),
            source_kind="tool_event"))
        memory.sync("p")

        @contextmanager
        def emotion_fixture(db_dir, **kwargs):
            memory_config = kwargs.pop("memory_config")
            with open_emotion_runtime(db_dir, **kwargs, memory_service=memory if memory_config else None) as runtime:
                yield runtime

        with (patch("eeg_memory.application.open_emotion_runtime", side_effect=emotion_fixture),
              patch("eeg_memory.application.create_memory_service", return_value=memory),
              TestClient(http_app(service, self.token), headers=self.headers) as http):
            before = http.get("/v1/experience", params={"record":"opaque-1","role":"data_processing","query":"protocol"})
            self.assertEqual(before.status_code, 422)
            self.assertEqual(http.post("/v1/patient-workflows", json={"operation":"bad","binding":"mismatched"}).status_code, 422)
            start = http.post("/v1/patient-workflows", json={"operation":"valid","binding":"match"})
            start.raise_for_status()
            workflow = start.json()["workflow_id"]
            url = f"/v1/patient-workflows/{workflow}"
            finished = self.await_state(http, url, "completed")
            memory_reads = [event["detail"] for event in service.tasks.events("p", finished["emotion_run_id"])
                            if event["kind"] == "memory_read"]
            self.assertTrue(any("history-fixture" in event["memory_ids"] for event in memory_reads))
            self.assertTrue(finished["history_enabled"])
            self.assertEqual(http.post("/v1/patient-workflows", json={"operation":"valid","binding":"match"}).json(), finished)
            receipt = http.get("/v1/experience", params={"record":"opaque-1","role":"data_processing",
                                                       "query":"protocol","workflow_id": workflow}).json()
            self.assertIn("history-fixture", {item["memory_id"] for item in receipt["items"]})
            response = http.post(f"/v1/runs/{finished['emotion_run_id']}/reports", json={"operation":"report"})
            response.raise_for_status()
            report = response.json()
            self.assertEqual(report["content"]["patient_workflow"]["identity_run_id"], finished["identity_run_id"])
            self.assertEqual(report["content"]["evidence"]["verifications"][0]["decision"], "verified")
            self.assertEqual(report["content"]["evidence"]["predictions"][0]["positive_probability"], .7)
            self.assertEqual(report["content"]["evidence"]["verifications"][0]["source_run_id"], finished["identity_run_id"])
            self.assertEqual(report["content"]["evidence"]["predictions"][0]["source_run_id"], finished["emotion_run_id"])
            dependency = next(item for item in report["content"]["memory_dependencies"] if item["memory_id"] == "history-fixture")
            self.assertEqual(dependency["state"], "active")
            self.assertEqual(dependency["recorded_checksum"], memory.store.get("history-fixture")["checksum"])

            standalone = service.submit(JobRequest(operation="standalone", record="opaque-1"))
            plain = self.await_state(http, f"/v1/runs/{standalone['run_id']}", "succeeded")
            self.assertFalse(any(event["kind"] == "memory_read" for event in plain["events"]))
            corrected = http.post("/v1/experience/history-fixture/correct", json={
                "operation": "fix-history", "text": "Verify the revised fixed input protocol before measuring.",
            })
            corrected.raise_for_status()
            self.assertEqual(corrected.json()["state"], "proposed")
            primary_path = f"/v1/runs/{finished['emotion_run_id']}"
            stale = http.get(primary_path + "/conclusion").json()
            self.assertEqual(stale["status"], "memory_review_required")
            self.assertEqual(stale["evidence"]["predictions"][0]["positive_probability"], .7)
            self.assertEqual(next(item for item in stale["memory"]["dependencies"]
                                  if item["memory_id"] == "history-fixture")["state"], "revoked")
            self.assertEqual(http.post(primary_path + "/reports", json={"operation":"blocked"}).status_code, 409)
            report_path = f"/v1/reports/{report['report_id']}"
            self.assertEqual(http.get(report_path).json()["status"], "superseded")
            self.assertEqual(http.post(report_path + "/review", json={"operation":"stale-review","approved":True}).status_code, 409)
            self.assertEqual(http.get(f"/v1/runs/{plain['run_id']}/conclusion").json()["status"], "ready")

        restarted = self.service(memory_config=memory_config)
        try:
            with self.assertRaises(ValueError):
                restarted.query_experience("opaque-1", "data_processing", "protocol")
            self.assertEqual(restarted.patients.status(workflow)["state"], "registration_changed")
            self.assertEqual(restarted.reports.get(report["report_id"])["status"], "superseded")
        finally:
            restarted.close()

    def test_status_does_not_restart_and_rejected_claim_stays_blocked_after_recovery(self):
        service = self.service(patient_registry=self.registry)
        with (patch.object(service.patients, "reconcile_identity"),
              TestClient(http_app(service, self.token), headers=self.headers) as http):
            started = http.post("/v1/patient-workflows", json={"operation":"claim","binding":"impostor"})
            started.raise_for_status()
            url = f"/v1/patient-workflows/{started.json()['workflow_id']}"
            pending = self.await_state(http, url, "awaiting_reconciliation")
            self.assertIsNone(pending["emotion_run_id"])
            self.assertEqual(http.get(url).json(), pending)
        service = self.service(patient_registry=self.registry)
        with TestClient(http_app(service, self.token), headers=self.headers) as http:
            blocked = http.post(url + "/resume").json()
            self.assertEqual(blocked["state"], "identity_blocked")
            self.assertEqual(blocked["identity_decision"], "rejected")
            self.assertIsNone(blocked["emotion_run_id"])
            self.assertFalse(blocked["history_enabled"])
            self.assertEqual(self.assets.classifications, 0)

    def test_restart_after_verified_job_creates_exactly_one_emotion_child(self):
        service = self.service(patient_registry=self.registry)
        with (patch.object(service.patients, "reconcile_identity"),
              TestClient(http_app(service, self.token), headers=self.headers) as http):
            response = http.post("/v1/patient-workflows", json={"operation":"recover","binding":"match"})
            response.raise_for_status()
            url = f"/v1/patient-workflows/{response.json()['workflow_id']}"
            pending = self.await_state(http, url, "awaiting_reconciliation")
            self.assertIsNone(pending["emotion_run_id"])
        service = self.service(patient_registry=self.registry)
        with TestClient(http_app(service, self.token), headers=self.headers) as http:
            self.assertEqual(http.get(url).json(), pending)
            http.post(url + "/resume").raise_for_status()
            result = self.await_state(http, url, "completed")
            self.assertEqual(http.post(url + "/resume").json(), result)
            self.assertEqual(result["identity_run_id"], pending["identity_run_id"])
            self.assertEqual(self.assets.classifications, 1)
