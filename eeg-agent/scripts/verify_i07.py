"""Verify EDF capture, crash recovery and local Agent RMS with a registered asset."""

from argparse import ArgumentParser
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient

from eeg_memory.agent_service import http_app
from eeg_memory.application import ApplicationService
from eeg_memory.asset_tools import AssetConfig, AssetTools
from eeg_memory.capture import CaptureConfig, CaptureService, ReplayRequest
from eeg_memory.model_client import DeepSeekConfig
from scripts.verify_i06 import OfflineFixedWindowController, await_http


CRASH_WRITER = """
import os
import sys
from eeg_memory.asset_tools import AssetConfig, AssetTools
from eeg_memory.capture import CaptureConfig, CaptureService

def kill_at_boundary(point, seq):
    if point == sys.argv[4] and seq == 0:
        os._exit(73)

service = CaptureService(CaptureConfig.load(sys.argv[1]), AssetTools(AssetConfig.load(sys.argv[2])),
                         fault=kill_at_boundary)
service.replay('i07', sys.argv[3])
"""


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, default=Path(".run/i03/assets.json"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    config_path = args.output / "capture.json"
    config_path.write_text(json.dumps({"database": "capture.sqlite", "signal_dir": "signals"}), encoding="utf-8")
    assets = AssetTools(AssetConfig.load(args.assets))
    config = CaptureConfig.load(config_path)
    service = CaptureService(config, assets)
    cli = [sys.executable, "-m", "eeg_memory", "--db-dir", str(args.output / "agent"),
           "--capture-config", str(config_path), "--assets", str(args.assets)]

    def invoke(arguments, expected=0):
        completed = subprocess.run(cli + arguments, capture_output=True, encoding="utf-8", timeout=60)
        assert completed.returncode == expected, completed.stderr or completed.stdout
        return json.loads(completed.stdout) if expected == 0 else completed.stderr

    normal_request = ReplayRequest(project="i07", operation="normal", record="raw-eeg-001", sample_count=1600)
    normal = invoke(["capture-replay", "i07", "normal", "raw-eeg-001", "--samples", "1600"])
    capture_id = normal["id"]
    assert normal["state"] == "completed" and normal["committed"] == 1600 and len(normal["chunks"]) == 10
    assert service.submit(normal_request) == capture_id
    assert invoke(["capture-status", "i07", capture_id]) == normal
    conflict = invoke(["capture-replay", "i07", "normal", "raw-eeg-001", "--samples", "1599"], expected=2)
    assert "another capture request" in conflict

    analysis = invoke(["capture-analyze", "i07", capture_id, "--window", "10"])
    assert analysis["status"] == "succeeded" and analysis["model_calls"] == 0
    assert analysis["capture_source"]["version"] == normal["version"]
    artifact = analysis["artifacts"]["rms"]
    assert artifact["metadata"]["source_record_ids"] == [capture_id]
    raw = assets.measure("raw-eeg-001", assets.inspect("raw-eeg-001"), 0, 10)
    assert len(raw) == 64 and raw.keys() == artifact["content"].keys()
    max_error = max(abs(raw[name] - artifact["content"][name]) for name in raw)
    assert max_error <= 1e-6
    assert "250 Hz" in invoke(["capture-analyze", "i07", capture_id, "--mode", "emotion"], expected=2)
    assert "300 Hz" in invoke(["capture-analyze", "i07", capture_id, "--mode", "identity"], expected=2)

    app = ApplicationService(args.output / "operator", "i07",
                             OfflineFixedWindowController(DeepSeekConfig(api_key="fixture")), assets, captures=service)
    token = "fixture-local-operator-token"
    with TestClient(http_app(app, token), headers={"Authorization": "Bearer " + token}) as http:
        manifest = http.get(f"/v1/captures/{capture_id}")
        manifest.raise_for_status()
        assert manifest.json() == normal
        queued = http.post("/v1/runs", json={"operation": "http-rms", "mode": "rms", "record": capture_id, "window_s": 10})
        queued.raise_for_status()
        operator = await_http(http, queued.json())
        assert operator["status"] == "succeeded", operator
        assert operator["result"]["capture_source"] == analysis["capture_source"]
        assert operator["result"]["measurements"][0]["rms_uv"] == artifact["content"]

    recovered = {}
    for boundary, committed in (("file_published", 0), ("block_committed", 160)):
        request = ReplayRequest(project="i07", operation=boundary, record="raw-eeg-001", first_sample=7, sample_count=321)
        run_id = service.submit(request)
        child = subprocess.run([sys.executable, "-c", CRASH_WRITER, str(config_path), str(args.assets),
                                run_id, boundary], capture_output=True, encoding="utf-8", timeout=40)
        assert child.returncode == 73, child.stderr
        before = service.status("i07", run_id)
        assert before["state"] == "replaying" and before["committed"] == committed
        assert (config.signal_dir / run_id / "00000000.npy").is_file()
        after = invoke(["capture-resume", "i07", run_id])
        assert after["id"] == run_id and after["state"] == "completed"
        assert [block["first_sample"] for block in after["chunks"]] == [7, 167, 327]
        assert [block["sample_count"] for block in after["chunks"]] == [160, 160, 1]
        recovered[boundary] = {"before": before, "after": after}
    assert recovered["file_published"]["after"]["version"] == recovered["block_committed"]["after"]["version"]

    damaged = recovered["file_published"]["after"]["id"]
    (config.signal_dir / damaged / "00000001.npy").write_bytes(b"corrupted")
    failure = invoke(["capture-analyze", "i07", damaged, "--window", "1"], expected=2)
    assert "checksum validation" in failure and service.status("i07", damaged)["state"] == "failed"
    result = {"normal": normal, "analysis": {"thread": analysis["thread"], "status": analysis["status"],
              "model_calls": analysis["model_calls"], "tool_calls": analysis["tool_calls"],
              "capture_source": analysis["capture_source"], "artifact_id": artifact["metadata"]["artifact_id"],
              "channels": len(raw), "rms_max_difference_uv": max_error}, "crash_recovery": recovered,
              "invalid_chunk_rejected": True, "model_preflight_rejected": ["emotion", "identity"],
              "operator": {"run_id": operator["run_id"], "status": operator["status"],
                           "capture_source": operator["result"]["capture_source"], "controller": "offline"}}
    (args.output / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["analysis"], ensure_ascii=False))


if __name__ == "__main__":
    main()
