"""Verify MCP automatic analysis with LSL, including a crash after sealing."""

from argparse import ArgumentParser
import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from eeg_memory.agent_service import mcp_server
from eeg_memory.application import ApplicationService
from eeg_memory.asset_tools import AssetConfig, AssetTools
from eeg_memory.capture import CaptureConfig, CaptureService, LiveCaptureStart
from eeg_memory.model_client import DeepSeekConfig
from scripts.verify_i06 import OfflineFixedWindowController
from scripts.verify_i07b import OUTLET_PROGRAM


class ExitAfterSeal(ApplicationService):
    def _dispatch_capture_analysis(self, capture, *, recovering=False):
        if capture["recording_ref"] and not recovering:
            os._exit(73)
        return super()._dispatch_capture_analysis(capture, recovering=recovering)


@contextmanager
def outlet(source):
    arguments = [sys.executable, "-c", OUTLET_PROGRAM, source, "bounded"]
    with subprocess.Popen(arguments, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            yield
        finally:
            process.terminate()
            process.wait(timeout=10)


def child_command(output, assets, mode):
    return ["-m", "scripts.verify_i07c", "--output", str(output), "--assets", str(assets), "--child", mode]


async def check_mcp(output, assets, request, recovered_id=None):
    params = StdioServerParameters(command=sys.executable, args=child_command(output, assets, "mcp"))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()

        async def call(name, **kwargs):
            reply = await session.call_tool(name, kwargs)
            assert not reply.isError, reply
            return reply.structuredContent

        if recovered_id is None:
            first = await call("start_capture", body=request)
            capture_id = first["id"]
            assert (await call("start_capture", body=request))["id"] == capture_id
        else:
            capture_id = recovered_id
        while True:
            capture = await call("capture_status", capture_id=capture_id)
            phase = capture["analysis"]["status"]
            if phase == "succeeded":
                break
            assert phase in {"waiting_for_capture", "awaiting_dispatch", "queued", "running"}, capture
            await asyncio.sleep(.1)
        assert capture["state"] == "completed" and capture["committed"] == request["sample_count"]
        analysis = capture["analysis"]
        assert analysis["window"] == {"start_s": 0, "window_s": 2}
        run_id = analysis["run_id"]
        conclusion = await call("current_conclusion", run_id=run_id)
        assert conclusion["status"] == "ready" and conclusion["capture_source"]["version"] == capture["version"]
        measurement, = conclusion["evidence"]["measurements"]
        assert measurement["rms_uv"] == {"C3": 3, "C4": 4}, measurement
        report = await call("generate_report", run_id=run_id, body={"operation": "mcp-auto-report"})
        assert report["run_id"] == run_id and report["status"] == "draft"
        repeated = await call("start_capture", body=request)
        assert repeated["id"] == capture_id and repeated["analysis"]["run_id"] == run_id
        return {"capture_id": capture_id, "version": capture["version"], "committed": capture["committed"],
                "analysis": analysis, "measurement": measurement, "report": report}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=Path(".run/i03/assets.json"))
    parser.add_argument("--child", choices=("mcp", "crash-after-seal"))
    args = parser.parse_args()
    output = args.output.resolve()
    if args.child:
        assets = AssetTools(AssetConfig.load(args.assets))
        captures = CaptureService(CaptureConfig.load(output/"capture.json"), assets)
        client = OfflineFixedWindowController(DeepSeekConfig(api_key="offline-fixture"))
        factory = ExitAfterSeal if args.child == "crash-after-seal" else ApplicationService
        service = factory(output/"operator", "i07c-check", client, assets, captures=captures)
        try:
            if args.child == "mcp":
                mcp_server(service).run()
            else:
                request = LiveCaptureStart.model_validate_json((output/"request.json").read_text(encoding="utf-8"))
                service.start_live_capture(request)
                Event().wait(15)
                raise TimeoutError("Receiver did not reach the injected exit after sealing.")
        finally:
            service.close()
        return

    output.mkdir(parents=True, exist_ok=False)
    evidence = {"sender": "independent synthetic LSL outlet", "controller": "offline fixture", "cases": {}}
    request = {"operation": "eeg-capture", "source": "fixture", "sample_count": 128, "auto_analyze": "rms"}
    for case in ("natural_end", "crash_after_seal"):
        case_dir = output/case
        case_dir.mkdir()
        source = "i07c-qa-" + uuid4().hex
        config = {"database": "capture.sqlite", "signal_dir": "signals",
                  "lsl_streams": {"fixture": {"source_id": source, "channels": ["C3", "C4"],
                                              "unit": "mV", "sampling_hz": 64, "input_kind": "synthetic"}}}
        (case_dir/"capture.json").write_text(json.dumps(config), encoding="utf-8")
        (case_dir/"request.json").write_text(json.dumps(request), encoding="utf-8")
        recovered_id = None
        with outlet(source):
            if case == "crash_after_seal":
                command = child_command(case_dir, args.assets, "crash-after-seal")
                process = subprocess.run([sys.executable, *command], capture_output=True, timeout=20)
                assert process.returncode == 73, process.stderr.decode(errors="replace")
                with closing(sqlite3.connect(case_dir/"capture.sqlite")) as db:
                    recovered_id, state = db.execute("SELECT id,state FROM captures").fetchone()
                    assert state == "completed"
                with closing(sqlite3.connect(case_dir/"operator"/"application.sqlite")) as db:
                    assert db.execute("SELECT COUNT(*) FROM jobs").fetchone() == (0,)
            result = asyncio.run(asyncio.wait_for(check_mcp(case_dir, args.assets, request, recovered_id), 25))
        with closing(sqlite3.connect(case_dir/"operator"/"application.sqlite")) as db:
            assert db.execute("SELECT COUNT(*) FROM capture_analysis_jobs").fetchone() == (1,)
            assert db.execute("SELECT COUNT(*) FROM jobs").fetchone() == (1,)
        evidence["cases"][case] = result
    (output/"result.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({case: value["analysis"] for case, value in evidence["cases"].items()}))


if __name__ == "__main__":
    main()
