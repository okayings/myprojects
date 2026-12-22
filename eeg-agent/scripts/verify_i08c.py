"""Verify revocation propagation using an isolated real local MemOS index."""

from argparse import ArgumentParser
from contextlib import closing
from dataclasses import replace
import json
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService
from eeg_memory.asset_tools import AssetConfig, AssetTools
from eeg_memory.experience import Experience
from eeg_memory.memos_backend import MemosConfig
from eeg_memory.memory_integration import create_memory_service
from eeg_memory.model_client import DeepSeekConfig
from scripts.verify_i06 import OfflineFixedWindowController, await_http


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--memory-config", type=Path, default=Path(".run/i06-stdio-live-read/memory.json"))
    parser.add_argument("--assets", type=Path, default=Path(".run/i03/assets.json"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    original = MemosConfig.load(args.memory_config)
    with closing(sqlite3.connect(original.experience_db.as_uri() + "?mode=ro", uri=True)) as source:
        seed = Experience.model_validate_json(source.execute("SELECT payload FROM experiences WHERE memory_id='i05-source'").fetchone()[0])
    memory = replace(original, home=(args.output / "memos").resolve(),
                     experience_db=(args.output / "memory.sqlite").resolve())
    assets = AssetTools(AssetConfig.load(args.assets))
    record = next(name for name, item in assets.config.records.items()
                  if item["kind"] == "emotion" and "local-" + item["subject_id"] == seed.scope.subject_id)
    controller = OfflineFixedWindowController(DeepSeekConfig(api_key="offline-memory-fixture", model="offline-i08c"))
    service = ApplicationService(args.output / "operator", seed.scope.project, controller, assets, memory_config=memory)
    index = create_memory_service(memory, service.tasks)
    try:
        index.add(seed)
        assert any(item["status"] == "indexed" for item in index.sync(seed.scope.project))
    finally:
        index.backend.close()

    token = "fixture-local-operator-token"
    with TestClient(http_app(service, token), headers={"Authorization": "Bearer " + token}) as client:
        submitted = client.post("/v1/runs", json={"operation": "memory-audit", "record": record, "mode": "emotion"})
        submitted.raise_for_status()
        run = await_http(client, submitted.json())
        assert run["status"] == "succeeded", run
        assert run["memory"]["state"] == "current", run.get("memory")
        assert any(item["memory_id"] == seed.memory_id and item["recorded_checksum"] for item in run["memory"]["dependencies"])
        path = f"/v1/runs/{run['run_id']}"
        version = client.post(path + "/reports", json={"operation": "before-correction"})
        version.raise_for_status()
        report = version.json()
        approved = client.post(f"/v1/reports/{report['report_id']}/review",
                               json={"operation": "initial-review", "approved": True})
        approved.raise_for_status()
        assert approved.json()["status"] == "reviewed"

        correction = client.post(f"/v1/experience/{seed.memory_id}/correct", json={
            "operation": "memory-correction-demo", "text": "Check the revised protocol version before reading EEG input.",
        })
        correction.raise_for_status()
        assert correction.json()["state"] == "proposed"
        updated = client.get(path + "/conclusion").json()
        assert updated["status"] == "memory_review_required"
        assert updated["evidence"]["predictions"] == run["result"]["predictions"]
        assert client.post(path + "/reports", json={"operation": "stale-draft"}).status_code == 409
        archived = client.get(f"/v1/reports/{report['report_id']}").json()
        assert archived["status"] == "superseded" and archived["content_sha256"] == report["content_sha256"]
        download = client.get(f"/v1/reports/{report['report_id']}/html")
        download.raise_for_status()
        assert "已失效" in download.text and seed.memory_id in download.text
        (args.output / "historical-report.html").write_bytes(download.content)
        again = client.get(path).json()
        assert again["result"]["model_calls"] == run["result"]["model_calls"]

    result = {"backend": "real local MemOS", "controller": "offline fixture", "run_id": run["run_id"],
              "memory": updated["memory"], "current_conclusion": updated["status"], "archived_report": archived["status"],
              "inference_evidence_preserved": True, "stale_draft_conflict": True, "implicit_model_calls": 0}
    (args.output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
