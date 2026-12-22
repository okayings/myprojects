"""Verify the real LSL transport with a separate synthetic EEG outlet process."""

from argparse import ArgumentParser
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

from eeg_memory.capture import CaptureConfig, CaptureService, LiveRequest


OUTLET_PROGRAM = """
import sys
from time import monotonic, sleep
from pylsl import StreamInfo, StreamOutlet, cf_double64, local_clock

source, mode = sys.argv[1:]
info = StreamInfo('EEGAgent synthetic test', 'EEG', 2, 64, cf_double64, source)
channels = info.desc().append_child('channels')
for name in ('C3','C4'):
    channel = channels.append_child('channel')
    channel.append_child_value('label',name)
    channel.append_child_value('unit','mV')
outlet = StreamOutlet(info)
print('listening', flush=True)
deadline = monotonic() + 15
while not outlet.have_consumers() and monotonic() < deadline:
    sleep(.025)
base = local_clock()
start = monotonic()
for offset in range(0, 1600, 8):
    delay = start + (offset+7)/64 - monotonic()
    if delay > 0:
        sleep(delay)
    gap = .35 if mode == 'gap' and offset >= 128 else 0.0
    outlet.push_chunk([[.003,.004]]*8, timestamp=base+(offset+7)/64+gap)
"""


def await_state(service, capture, predicate, timeout=15):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        status = service.status("transport", capture)
        if predicate(status) or status["state"] in {"completed", "failed", "interrupted"}:
            return status
        sleep(.05)
    raise TimeoutError("Capture did not reach the expected state.")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--assets", type=Path, default=Path(".run/i03/assets.json"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    streams = {}
    for case in ("bounded", "stop", "gap", "lost", "receiver_lost"):
        streams[case] = {"source_id": "eegagent-qa-" + uuid4().hex, "sampling_hz": 64, "channels": ["C3", "C4"],
                         "unit": "mV", "input_kind": "synthetic", "idle_timeout_s": 1.5}
    config_path = args.output / "capture.json"
    config_path.write_text(json.dumps({"database": "capture.sqlite", "signal_dir": "signals", "lsl_streams": streams}),
                           encoding="utf-8")
    config = CaptureConfig.load(config_path)
    service = CaptureService(config, None)
    cli = [sys.executable, "-m", "eeg_memory", "--capture-config", str(config_path), "--db-dir", str(args.output / "agent")]
    results = {}
    for name, spec in streams.items():
        samples = 128 if name == "bounded" else 1280
        request = LiveRequest(project="transport", operation=name, record=name, sample_count=samples)
        capture = service.submit_live(request)
        emitter = subprocess.Popen([sys.executable, "-c", OUTLET_PROGRAM, spec["source_id"], name],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        reader = subprocess.Popen(cli + ["capture-live", "transport", name, name, "--samples", str(samples)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        try:
            if name in {"stop", "lost", "receiver_lost"}:
                progress = await_state(service, capture, lambda state: state["committed"] >= 64)
                assert progress["state"] == "recording" and progress["committed"] >= 64, progress
                if name == "stop":
                    stopped = subprocess.check_output(cli + ["capture-stop", "transport", capture], encoding="utf-8", timeout=10)
                    assert json.loads(stopped)["stop_requested"]
                elif name == "lost":
                    emitter.terminate()
                    emitter.wait(timeout=5)
                else:
                    reader.terminate()
                    reader.wait(timeout=5)
                    result = service.status("transport", capture)
                    assert result["state"] == "interrupted" and result["recording_ref"] is None
                    assert result["committed"] >= progress["committed"] and "receiver process stopped" in result["error"]
                    assert result["committed"] == sum(block["sample_count"] for block in result["chunks"])
                    results[name] = result
                    continue
            output, errors = reader.communicate(timeout=20)
            assert reader.returncode == (1 if name in {"gap", "lost"} else 0), (output, errors)
            result = json.loads(output)
            assert result["origin"] == "lsl_stream" and result["source"]["input_kind"] == "synthetic"
            assert result["clock"]["metadata"] == "advertised" and result["clock"]["clock"] == "lsl_source_monotonic"
            assert result["committed"] >= 64 and all(chunk["timing_sha256"] for chunk in result["chunks"])
            if name == "gap":
                assert result["fault"]["kind"] == "timestamp_gap" and result["recording_ref"] is None
            if name == "lost":
                assert result["state"] == "interrupted" and result["recording_ref"] is None
            if name == "stop":
                assert result["state"] == "completed" and result["committed"] < samples
            results[name] = result
        finally:
            for process in (reader, emitter):
                if process.poll() is None:
                    process.terminate()
                process.wait(timeout=5)

    capture = results["bounded"]["id"]
    with sqlite3.connect(config.database) as db:
        observed = sum(len(json.loads(row[0])) for row in db.execute(
            "SELECT timestamps FROM capture_timing WHERE capture_id=?", (capture,)))
    assert observed == results["bounded"]["committed"] == 128
    analysis = subprocess.check_output(cli + ["--assets", str(args.assets), "capture-analyze", "transport", capture,
                                              "--window", "2"], encoding="utf-8", timeout=25)
    analysis = json.loads(analysis)
    values = analysis["artifacts"]["rms"]["content"]
    assert analysis["status"] == "succeeded" and values.keys() == {"C3", "C4"}
    assert abs(values["C3"] - 3) < 1e-9 and abs(values["C4"] - 4) < 1e-9
    evidence = {"source": "independent synthetic LSL publisher", "captures": results, "sample_timestamps": observed,
                "rms_uv": values, "analysis": analysis["capture_source"], "real_device_verified": False}
    (args.output / "result.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    print(json.dumps({"states": {name: result["state"] for name, result in results.items()},
                      "persisted_timestamps": observed, "rms_uv": values}))


if __name__ == "__main__":
    main()
