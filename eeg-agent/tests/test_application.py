"""Exercise execution and status through the local operator service."""

from contextlib import ExitStack
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService, JobRequest
from eeg_memory.memory import RevisionConflict
from eeg_memory.model_ledger import ModelLedger
from eeg_memory.signals import SignalTools
from test_emotion_runtime import OfflineAssets, OfflineEmotionClient
from test_model_runtime import FixtureClient


class ApplicationRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.resources = ExitStack()
        self.addCleanup(self.resources.close)
        self.root = Path(self.resources.enter_context(TemporaryDirectory()))
        self.project = "local"
        self.request = JobRequest(operation="emotion-1", record="opaque-1")

    def service(self, client=None, assets=None):
        service = ApplicationService(self.root, self.project, client or OfflineEmotionClient(),
                                     assets or OfflineAssets())
        self.resources.callback(service.close)
        return service

    def wait_for(self, service, run_id, expected):
        deadline = monotonic() + 10
        while monotonic() < deadline:
            state = service.status(run_id)
            if state["status"] not in {"queued", "running"}:
                self.assertEqual(state["status"], expected, state)
                return state
            sleep(0.025)
        self.fail(f"Run {run_id} did not reach {expected}: {service.status(run_id)}")

    def test_second_service_cannot_restart_live_run_and_cancel_stops_followup_calls(self):
        entered, release = Event(), Event()

        def pause_controller(_context, _call_count):
            entered.set()
            if not release.wait(timeout=15):
                raise TimeoutError("Test did not release the controller.")

        client, other_client = OfflineEmotionClient(pause_controller), OfflineEmotionClient()
        worker, peer = self.service(client), self.service(other_client)
        run_id = worker.submit(self.request)["run_id"]
        try:
            self.assertTrue(entered.wait(timeout=10))
            self.assertEqual(peer.submit(self.request)["run_id"], run_id)
            self.assertEqual(peer.resume(run_id)["status"], "running")
            requested = peer.cancel(run_id)
            self.assertTrue(requested["cancel_requested"])
            self.assertEqual(requested["status"], "running")
        finally:
            release.set()
        cancelled = self.wait_for(peer, run_id, "cancelled")
        self.assertIsNone(cancelled["result"])
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(other_client.calls, [])
        self.assertEqual(peer.resume(run_id)["status"], "cancelled")

    def crash_after_classifier_receipt(self):
        # Exit after the classifier receipt commits, before the job publishes its result.
        code = """
import os
from pathlib import Path
import sys

sys.path.insert(0, 'tests')
from eeg_memory.application import ApplicationService, JobRequest
from test_emotion_runtime import OfflineAssets, OfflineEmotionClient

def exit_after_receipt(context, _call_count):
    if any(item['capability'] == 'emotion_classification' for item in context.get('observations', [])):
        os._exit(73)

service = ApplicationService(Path(sys.argv[1]), 'local', OfflineEmotionClient(exit_after_receipt), OfflineAssets())
job = service.submit(JobRequest(operation='emotion-1', record='opaque-1'))
print(job['run_id'], flush=True)
service.close()
"""
        crashed = subprocess.run([sys.executable, "-c", code, str(self.root)],
                                 cwd=Path(__file__).resolve().parents[1],
                                 capture_output=True, text=True, timeout=20)
        self.assertEqual(crashed.returncode, 73, crashed.stderr)
        return crashed.stdout.strip()

    def test_explicit_resume_after_process_death_reuses_completed_tool(self):
        run_id = self.crash_after_classifier_receipt()
        assets = OfflineAssets()
        service = self.service(assets=assets)
        self.assertEqual(service.status(run_id)["status"], "running")
        self.assertEqual(service.submit(self.request)["run_id"], run_id)
        service.resume(run_id)
        completed = self.wait_for(service, run_id, "succeeded")
        self.assertEqual(completed["run_id"], run_id)
        self.assertEqual(completed["result"]["predictions"][0]["predicted_label"], "positive")
        self.assertEqual(completed["result"]["tool_calls"], 4)
        self.assertEqual(assets.classifications, 0)

    def test_cancel_orphaned_run_through_http_without_restarting_work(self):
        run_id = self.crash_after_classifier_receipt()
        client, assets = OfflineEmotionClient(), OfflineAssets()
        service = self.service(client, assets)
        ledger = ModelLedger(service.tasks)
        abandoned = next(row for row in ledger.rows(self.project, run_id) if row["state"] == "running")
        token = "fixture-operator-token-000000"
        url = f"/v1/runs/{run_id}"

        with TestClient(http_app(service, token), headers={"Authorization": f"Bearer {token}"}) as http:
            self.assertEqual(http.get(url).json()["status"], "running")
            response = http.post(f"{url}/cancel")
            response.raise_for_status()
            cancelled = response.json()
            self.assertEqual(cancelled["status"], "cancelled")
            self.assertTrue(cancelled["cancel_requested"])
            self.assertIsNone(cancelled["result"])
            self.assertEqual(http.post(f"{url}/resume").json(), cancelled)
        after = next(row for row in ledger.rows(self.project, run_id) if row["id"] == abandoned["id"])
        self.assertEqual(after["state"], "unknown")
        self.assertEqual(after["charged_micro_usd"], abandoned["reserved_micro_usd"])
        self.assertEqual(client.calls, [])
        self.assertEqual(assets.classifications, 0)

    def test_cancelled_review_withdraws_proposal(self):
        service = self.service()
        run_id = service.submit(self.request.model_copy(update={"remember": True}))["run_id"]
        pending = self.wait_for(service, run_id, "pending_review")
        self.assertIsNotNone(pending["result"]["review"])
        cancelled = service.cancel(run_id)
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNone(cancelled["result"]["review"])
        self.assertEqual(cancelled["result"]["status"], "cancelled")
        self.assertEqual(cancelled["result"]["tasks"], pending["result"]["tasks"])
        calls = service.tasks.calls(self.project, run_id)
        classifier = next(call for call in calls if call["capability"] == "emotion_classification")
        self.assertEqual(classifier["state"], "succeeded")
        with self.assertRaises(RevisionConflict):
            service.review(run_id, approved=True)
        self.assertEqual(service.resume(run_id), cancelled)

    def test_edf_status_reads_structured_tool_results_after_restart(self):
        assets = SignalTools()
        assets.config = SimpleNamespace(records={"demo-a": {"kind": "edf"}})
        service = self.service(FixtureClient(), assets)
        jobs = {}
        for mode in ("rms", "quality"):
            request = JobRequest(operation=mode, mode=mode, record="demo-a", start_s=5, window_s=10)
            run_id = service.submit(request)["run_id"]
            jobs[mode] = self.wait_for(service, run_id, "succeeded")
        service.close()

        controller = FixtureClient()
        transport = self.service(controller, assets)
        rms = transport.status(jobs["rms"]["run_id"])["result"]
        self.assertEqual(rms["analysis_type"], "rms")
        measurement, = rms["measurements"]
        self.assertEqual(measurement["window"], {"start_s": 5.0, "end_s": 15.0})
        self.assertEqual(measurement["unit"], "uV")
        self.assertEqual(measurement["record_ids"], ["demo-a"])
        self.assertEqual(measurement["rms_uv"], assets.measure("demo-a", assets.inspect("demo-a"), 5, 15))

        quality = transport.status(jobs["quality"]["run_id"])["result"]
        self.assertEqual(quality["analysis_type"], "quality")
        check, = quality["recording_checks"]
        self.assertEqual(check["inspection"], "metadata_only")
        self.assertEqual(check["sampling_hz"], 64)
        self.assertEqual(check["channels"], ["FP1-F7", "F7-T3"])
        self.assertNotIn("rms_uv", check)
        self.assertTrue(measurement["evidence_id"])
        self.assertTrue(check["evidence_id"])
        self.assertEqual(controller.calls, [])
