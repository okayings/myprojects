"""Run the real literature provider and export versioned reports from frozen tools."""

from argparse import ArgumentParser
import json
from pathlib import Path

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService
from eeg_memory.asset_tools import AssetConfig, AssetTools
from eeg_memory.capture import CaptureConfig, CaptureService
from eeg_memory.identity_tools import IdentityTools
from eeg_memory.model_client import DeepSeekConfig
from scripts.verify_i06 import OfflineFixedWindowController, await_http


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture-dir", type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=Path(".run/i03/assets.json"))
    parser.add_argument("--identity", type=Path, default=Path(".run/i06-identity-v2/manifest.json"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    assets = AssetTools(AssetConfig.load(args.assets))
    captures = CaptureService(CaptureConfig.load(args.capture_dir / "capture.json"), assets)
    capture_id = json.loads((args.capture_dir / "result.json").read_text(encoding="utf-8"))["normal"]["id"]
    controller = OfflineFixedWindowController(DeepSeekConfig(api_key="offline-i09", model="offline-i09"))
    service = ApplicationService(args.output / "operator", "i07", controller, assets,
                                 identities=IdentityTools(args.identity), captures=captures)
    token = "fixture-local-operator-token"
    with TestClient(http_app(service, token), headers={"Authorization": "Bearer " + token}) as http:
        def post(path, payload):
            response = http.post(path, json=payload)
            response.raise_for_status()
            return response.json()

        citation = post("/v1/literature", {"operation": "real-literature", "topic": "eeg-artifacts", "limit": 2})
        (args.output / "literature.json").write_text(json.dumps(citation, ensure_ascii=False, indent=2), encoding="utf-8")
        assert citation["status"] == "found" and citation["sources"], citation
        reports = {}
        for mode, record in (("rms", capture_id), ("emotion", "emo-001"), ("identity", "id-q03")):
            job = await_http(http, post("/v1/runs", {"operation": mode, "record": record, "mode": mode, "window_s": 10
                                                    if mode != "identity" else 4}))
            assert job["status"] == "succeeded", job
            path = f"/v1/runs/{job['run_id']}/reports"
            request = {"operation": f"report-{mode}", "literature_ids": [citation["search_id"]] if mode == "rms" else []}
            report = post(path, request)
            initial_id = report["report_id"]
            if mode == "rms":
                assert len(report["content"]["evidence"]["measurements"][0]["rms_uv"]) == 64
                post(f"/v1/contexts/{capture_id}/events", {"operation": "note-rms", "expected_revision": 0,
                                                            "note": "Synthetic review example: operator recorded a rest break."})
                report = post(path, {**request, "operation": "report-rms-v2"})
                assert (report["version"], report["context_revision"]) == (2, 1)
                assert http.get(f"/v1/reports/{initial_id}").json()["status"] == "superseded"
            elif mode == "emotion":
                assert report["content"]["evidence"]["predictions"][0]["evidence_ids"]
            else:
                assert report["content"]["evidence"]["verifications"][0]["decision"] == "rejected"
            report_url = f"/v1/reports/{report['report_id']}"
            report = post(f"{report_url}/review", {"operation": "reviewed", "approved": True})
            assert report["status"] == "reviewed"
            html = http.get(report_url + "/html")
            html.raise_for_status()
            assert report["run_id"] in html.text
            if mode == "rms":
                assert "RMS" in html.text
            (args.output / f"{mode}.html").write_bytes(html.content)
            (args.output / f"{mode}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            reports[mode] = {"report_id": report["report_id"], "version": report["version"], "status": report["status"]}
    result = {"search_id": citation["search_id"], "provider": citation["provider"], "sources": len(citation["sources"]),
              "reports": reports, "controller": "offline-fixture", "numeric_tools": "registered frozen local assets"}
    (args.output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
