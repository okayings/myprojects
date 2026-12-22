from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService
from eeg_memory.signals import SignalTools
from test_model_runtime import FixtureClient


class ClinicianTest(unittest.TestCase):
    def test_input_change_creates_a_single_new_version_and_rejects_old_report(self):
        entered, release = Event(), Event()

        def hold_planner(_context, count):
            if count == 1:
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("Test did not release the planner.")

        assets = SignalTools()
        assets.config = SimpleNamespace(records={"demo-a": {"kind": "edf"}})
        token = "fixture-local-operator-token"
        with TemporaryDirectory() as directory:
            service = ApplicationService(Path(directory), "p", FixtureClient(hold_planner), assets)
            with TestClient(http_app(service, token), headers={"Authorization": "Bearer " + token}) as http:
                first = http.post("/v1/runs", json={"operation": "first", "record": "demo-a", "mode": "rms", "window_s": 10})
                first.raise_for_status()
                old_id = first.json()["run_id"]
                old_url = f"/v1/runs/{old_id}"
                update = {"operation": "new-window", "expected_revision": 0, "note": "Use the later interval.",
                          "start_s": 7, "window_s": 4}
                try:
                    self.assertTrue(entered.wait(5))
                    self.assertEqual(http.post(f"{old_url}/window", json={**update, "start_s": 125}).status_code, 422)
                    self.assertEqual(http.get("/v1/contexts/demo-a").json()["revision"], 0)
                    response = http.post(f"{old_url}/window", json=update)
                    response.raise_for_status()
                    followup = response.json()
                    new_id = followup["run"]["run_id"]
                    self.assertNotEqual(old_id, new_id)
                    self.assertEqual(followup["run"]["status"], "queued")
                    self.assertEqual(followup["run"]["context"]["parent_run_id"], old_id)
                    self.assertEqual(http.post(f"{old_url}/window", json=update).json()["run"]["run_id"], new_id)
                    self.assertEqual(http.get(f"{old_url}/conclusion").json()["status"], "superseded")
                finally:
                    release.set()
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    current = http.get(f"/v1/runs/{new_id}/conclusion").json()
                    if current["status"] == "ready":
                        break
                    sleep(0.03)
                self.assertEqual(current["evidence"]["measurements"][0]["window"], {"start_s": 7.0, "end_s": 11.0})
                self.assertEqual(current["input_revision"], 1)
                historical = http.get(old_url).json()
                self.assertEqual(historical["status"], "succeeded")
                self.assertEqual(historical["result"]["measurements"][0]["window"], {"start_s": 0.0, "end_s": 10.0})
                self.assertEqual(http.post(f"{old_url}/reports", json={"operation": "old-report"}).status_code, 422)
                new_report = http.post(f"/v1/runs/{new_id}/reports", json={"operation": "new-report"})
                new_report.raise_for_status()
                self.assertEqual(new_report.json()["context_revision"], 1)

    def test_update_during_running_task_replays_events_and_preserves_tool_evidence(self):
        entered, release = Event(), Event()

        def hold_planner(_context, count):
            if count == 1:
                entered.set()
                if not release.wait(15):
                    raise TimeoutError("Test did not release the planner.")

        assets = SignalTools()
        assets.config = SimpleNamespace(records={"demo-a": {"kind": "edf"}, "demo-b": {"kind": "edf"}})
        client = FixtureClient(hold_planner)
        token = "fixture-local-operator-token"
        headers = {"Authorization": "Bearer " + token}
        state_url = "/v1/contexts/demo-a"
        with TemporaryDirectory() as directory:
            service = ApplicationService(Path(directory), "p", client, assets)
            with TestClient(http_app(service, token)) as http:
                self.assertEqual(http.post(f"{state_url}/events", json={}).status_code, 401)
                http.headers.update(headers)
                queued = http.post("/v1/runs", json={"operation": "rms", "record": "demo-a", "mode": "rms", "window_s": 10})
                queued.raise_for_status()
                run_id = queued.json()["run_id"]
                run_url = f"/v1/runs/{run_id}"
                try:
                    self.assertTrue(entered.wait(8))
                    self.assertEqual(http.get(run_url).json()["status"], "running")
                    first = {"operation": "note-1", "expected_revision": 0, "note": "Operator reports fatigue.",
                             "occurred_at": "2026-12-05T09:00:00+08:00"}
                    written = http.post(f"{state_url}/events", json=first)
                    written.raise_for_status()
                    event = written.json()
                    self.assertEqual(event["author"], "local-operator")
                    self.assertEqual(event["occurred_at"], first["occurred_at"])
                    self.assertEqual(http.post(f"{state_url}/events", json=first).json(), event)
                    self.assertEqual(http.post(f"{state_url}/events", json={**first, "operation": "other"}).status_code, 409)
                    self.assertEqual(http.get("/v1/contexts/demo-b").json()["revision"], 0)
                    version = http.get(run_url).json()["context"]
                    self.assertEqual((version["input_revision"], version["current_revision"], version["is_current"]), (0, 1, False))
                    self.assertEqual(http.get(f"{run_url}/conclusion").json()["status"], "awaiting_evidence")
                finally:
                    release.set()
                deadline = monotonic() + 8
                while monotonic() < deadline:
                    finished = http.get(run_url).json()
                    if finished["status"] != "running":
                        break
                    sleep(0.04)
                self.assertEqual(finished["status"], "succeeded", finished)
                self.assertFalse(finished["context"]["is_current"])
                conclusion = http.get(f"{run_url}/conclusion").json()
                self.assertEqual(conclusion["status"], "ready")
                self.assertEqual(conclusion["observation"], event)
                self.assertEqual(conclusion["evidence"]["measurements"], finished["result"]["measurements"])

                correction = {"operation": "note-2", "expected_revision": 1, "note": "Operator recorded a rest break.",
                              "supersedes": event["event_id"]}
                second = http.post(f"{state_url}/events", json=correction).json()
                self.assertEqual(second["revision"], 2)
                self.assertEqual(http.get(f"{state_url}/events?after=1").json()["events"], [second])
                self.assertEqual(http.get(f"{state_url}/events").json()["events"], [event, second])
                self.assertEqual(http.get(f"{run_url}/conclusion").json()["observation"], second)
                self.assertNotIn(first["note"], str(client.calls))
                self.assertNotIn(correction["note"], str(client.calls))

            reopened = ApplicationService(Path(directory), "p", FixtureClient(), assets)
            try:
                self.assertEqual(reopened.current_conclusion(run_id)["observation"], second)
            finally:
                reopened.close()
