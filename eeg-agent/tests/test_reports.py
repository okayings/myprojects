from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService
from eeg_memory.signals import SignalTools
from scripts.verify_i06 import await_http
from test_model_runtime import FixtureClient


class PublicLiteratureFixture:
    def __init__(self):
        self.queries = []

    def search(self, query, _limit):
        self.queries.append(query)
        if "Alzheimer" in query:
            raise TimeoutError("Fixture provider unavailable.")
        if "authentication" in query:
            return []
        return [{"source_id": "10.1000/test", "title": "A <research> paper", "year": "2026",
                 "journal": "Fixture", "url": "https://doi.org/10.1000/test"}]


class ReportsTest(unittest.TestCase):
    def test_search_receipt_and_report_versions_across_context_change(self):
        assets = SignalTools()
        assets.config = SimpleNamespace(records={"demo-a": {"kind": "edf"}})
        provider = PublicLiteratureFixture()
        token = "fixture-local-operator-token"
        with TemporaryDirectory() as directory:
            service = ApplicationService(Path(directory), "p", FixtureClient(), assets, literature_provider=provider)
            with TestClient(http_app(service, token), headers={"Authorization": "Bearer " + token}) as http:
                search = {"operation": "sources", "topic": "eeg-artifacts"}
                citation = http.post("/v1/literature", json=search).json()
                self.assertEqual(citation["status"], "found")
                self.assertEqual(http.post("/v1/literature", json=search).json(), citation)
                self.assertEqual(provider.queries, ["EEG artifact rejection"])
                for topic, status in (("alzheimer-eeg", "provider_unavailable"), ("eeg-identity", "no_results")):
                    trial = http.post("/v1/literature", json={"operation": topic, "topic": topic}).json()
                    self.assertEqual((trial["status"], trial["sources"]), (status, []))
                denied = http.post("/v1/literature", json={"operation": "invalid", "topic": "patient-id"})
                self.assertEqual(denied.status_code, 422)

                queued = http.post("/v1/runs", json={"operation": "analyze", "mode": "rms", "record": "demo-a", "window_s": 5})
                queued.raise_for_status()
                job = await_http(http, queued.json())
                self.assertEqual(job["status"], "succeeded")
                generate = f"/v1/runs/{job['run_id']}/reports"
                payload = {"operation": "report-old", "literature_ids": [citation["search_id"]]}
                first = http.post(generate, json=payload).json()
                self.assertEqual(first["content"]["evidence"]["measurements"], job["result"]["measurements"])
                self.assertEqual(http.post(generate, json=payload).json(), first)
                first_url = f"/v1/reports/{first['report_id']}"
                review = {"operation": "review-initial", "approved": True}
                approved = http.post(f"{first_url}/review", json=review).json()
                self.assertEqual(approved["status"], "reviewed")
                self.assertEqual(http.post(f"{first_url}/review", json=review).json(), approved)

                http.post("/v1/contexts/demo-a/events", json={"operation": "note", "expected_revision": 0,
                                                               "note": "Rest break <recorded>"}).raise_for_status()
                old = http.get(first_url).json()
                self.assertEqual(old["status"], "superseded")
                self.assertEqual(old["content_sha256"], first["content_sha256"])
                self.assertEqual(http.post(f"{first_url}/review", json={**review, "operation": "again"}).status_code, 409)
                latest = http.post(generate, json={**payload, "operation": "report-next"}).json()
                self.assertEqual((latest["version"], latest["context_revision"], latest["status"]), (2, 1, "draft"))
                html = http.get(f"/v1/reports/{latest['report_id']}/html")
                html.raise_for_status()
                self.assertIn("Rest break &lt;recorded&gt;", html.text)
                self.assertIn("https://doi.org/10.1000/test", html.text)
                self.assertIn("A &lt;research&gt; paper", html.text)
                self.assertIn("attachment", html.headers["content-disposition"])
                self.assertNotIn("Rest break", " ".join(provider.queries))
