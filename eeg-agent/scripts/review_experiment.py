"""Recheck registered research windows without training or public-test inference.

Run from the lab directory. --live uses the existing bounded DeepSeek transport;
--memory-config optionally exercises the existing MemOS integration.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from eeg_memory.asset_tools import AssetConfig, AssetTools, sha256_file


def offline_client():
    """Scripted protocol driver, explicitly NOT a live LLM or clinical model."""
    from eeg_memory.agents import DataProcessingAgent
    from eeg_memory.model_client import DeepSeekClient, DeepSeekConfig

    class ScriptedProtocolClient(DeepSeekClient):
        def __init__(self):
            super().__init__(DeepSeekConfig(api_key="offline-never-sent", model="offline-scripted-protocol"))
            self.calls = 0

        def complete(self, messages):
            self.calls += 1
            ctx = json.loads(messages[-1]["content"])["context"]
            role = ctx.get("role")
            if role is None:
                steps = [{"task_id": "data", "role": "data_processing", "objective": "Prepare current input", "window_index": 0}]
                if ctx["case_note_available"]:
                    steps.append({"task_id": "case", "role": "case_context", "objective": "Summarize given note"})
                steps.append({"task_id": "analysis", "role": "recognition_analysis", "objective": "Use numeric evidence",
                              "depends_on": [s["task_id"] for s in steps]})
                action = {"steps": steps}
            else:
                outputs = {o["capability"]: o["output"] for o in ctx["observations"]}
                if role == "case_context":
                    action = {"kind": "complete", "reason": "Supplied context only", "summary": ctx["inputs"]["case_note"]}
                elif role == "data_processing" and "mode" in ctx["inputs"]:
                    action = DataProcessingAgent().decide({"context": ctx["inputs"], "observations": ctx["observations"]}).model_dump(mode="json")
                elif role == "data_processing":
                    missing = next((c for c in ("inspect_recording", "read_protocol", "prepare_eeg") if c not in outputs), None)
                    action = {"kind": "tool", "reason": "Collect current evidence", "capability": missing,
                              "arguments": {"record": ctx["inputs"]["record"]}} if missing else None
                else:
                    emotion = "fixed model" in messages[0]["content"].lower()
                    cap = "emotion_classification" if emotion else "feature_summary"
                    key = "artifact_id" if emotion else "artifact_ids"
                    value = ctx["inputs"]["artifact_ids"][0] if emotion else ctx["inputs"]["artifact_ids"]
                    action = {"kind": "tool", "reason": "Use bound artifact", "capability": cap,
                              "arguments": {key: value}} if cap not in outputs else None
                if action is None:
                    action = {"kind": "complete", "reason": "Tool evidence exists", "summary": "Scripted driver; values come from registered real EEG tools."}
            return {"id": f"offline-{self.calls}", "model": self.config.model, "finish_reason": "stop",
                    "content": json.dumps(action), "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    return ScriptedProtocolClient()


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(args):
    args.output.mkdir(parents=True, exist_ok=True)
    signals = AssetTools(AssetConfig.load(args.assets))
    evidence = {"started_utc": datetime.now(timezone.utc).isoformat(),
                "purpose": "engineering workflow recheck; no training or accuracy benchmark",
                "assets": signals.config.public(), "direct": {}, "agent": {}}
    summary_path = args.output / "EVIDENCE.json"
    if args.reuse_direct and summary_path.is_file():
        evidence["direct"] = json.loads(summary_path.read_text(encoding="utf-8"))["direct"]
    for record, spec in signals.config.records.items():
        if args.reuse_direct and record in evidence["direct"]:
            continue
        started = time.monotonic()
        source_before = sha256_file(spec["path"])
        result = {"inspection": signals.inspect_quality(record)}
        if spec["kind"] == "emotion":
            artifact = signals.prepare(record, args.output / f"{record}.npy")
            result["prediction"] = signals.classify(record, artifact)
        else:
            result["rms_uv"] = signals.measure(record, signals.inspect(record), 0, 10)
        result.update(elapsed_s=round(time.monotonic() - started, 3),
                      source_unchanged=source_before == sha256_file(spec["path"]))
        evidence["direct"][record] = result
        save(summary_path, evidence)
        print(f"direct {record}: complete, source_unchanged={result['source_unchanged']}", flush=True)

    if args.live or args.offline_controller:
        from eeg_memory.emotion_runtime import EmotionRequest, open_emotion_runtime
        from eeg_memory.model_client import DeepSeekClient, DeepSeekConfig
        from eeg_memory.model_runtime import ModelRequest, open_model_runtime
        client = offline_client() if args.offline_controller else DeepSeekClient(DeepSeekConfig.load(Path(__file__).resolve().parents[1]))
        track = "offline-scripted" if args.offline_controller else "live"
        for thread, record, factory, request in (
            ("review-emotion", "emo-002", open_emotion_runtime, EmotionRequest),
            ("review-rms", "raw-eeg-001", open_model_runtime, ModelRequest),
        ):
            started = time.monotonic()
            memory = args.memory_config if record == "emo-002" and not args.offline_controller else None
            with factory(args.output / track, client=client, signals=signals, memory_config=memory) as runtime:
                req = request(project="i03-live", thread=thread, record=record,
                              case_note="Offline research workflow recheck. No patient observations supplied.",
                              window_s=10, max_model_calls=16, max_micro_usd=50000)
                try:
                    status = runtime.run(req)
                    repeated = runtime.run(req) if status["status"] == "succeeded" else runtime.status(req.project, thread)
                    check = {"status": status["status"], "model_calls": status["model_calls"],
                             "tool_calls": status["tool_calls"],
                             "local_cost_micro_usd": status["local_cost_micro_usd"],
                             "roles": [{"role": r["envelope"]["agent_role"], "state": r["state"]} for r in status["tasks"]],
                             "completed_replay_no_new_calls": status["status"] == "succeeded" and
                                 (status["model_calls"], status["tool_calls"]) ==
                                 (repeated["model_calls"], repeated["tool_calls"]),
                             "memory_enabled": memory is not None}
                    if record == "emo-002" and status.get("predictions"):
                        check["max_absolute_difference"] = abs(status["predictions"][0]["positive_probability"] -
                            evidence["direct"][record]["prediction"]["positive_probability"])
                    elif record == "raw-eeg-001":
                        rms = [a["content"] for a in status["artifacts"].values() if a["metadata"]["data_type"] == "rms"]
                        if rms:
                            direct = evidence["direct"][record]["rms_uv"]
                            check["rms_artifact"] = rms[0]
                            values = rms[0].get("rms_uv", rms[0])
                            check["max_absolute_difference"] = max(abs(values[k] - direct[k]) for k in direct)
                    save(args.output / f"{track}-{thread}.json", status)
                except Exception as exc:
                    # Transport redacts credentials; avoid general exception repr/path dumps.
                    status = runtime.status(req.project, thread)
                    save(args.output / f"{track}-{thread}.json", status)
                    check = {"status": "experiment_error", "error_type": type(exc).__name__,
                             "model_calls": status["model_calls"], "tool_calls": status["tool_calls"],
                             "local_cost_micro_usd": status["local_cost_micro_usd"]}
                check["elapsed_s"] = round(time.monotonic() - started, 3)
                check["controller"] = "scripted_protocol_not_live_llm" if args.offline_controller else "live_deepseek"
                check["failure"] = status.get("result", {}).get("error")
                evidence["agent"][thread] = check
                save(summary_path, evidence)
                print(f"agent {thread}: {json.dumps(check, ensure_ascii=False)}", flush=True)
    evidence["finished_utc"] = datetime.now(timezone.utc).isoformat()
    save(summary_path, evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, default=Path(".run/i03/assets.json"))
    parser.add_argument("--output", type=Path, default=Path(".run/review-20261203"))
    parser.add_argument("--memory-config", type=Path)
    controller = parser.add_mutually_exclusive_group()
    controller.add_argument("--live", action="store_true")
    controller.add_argument("--offline-controller", action="store_true")
    parser.add_argument("--reuse-direct", action="store_true", help="Reuse saved direct evidence; completed Agent runs are idempotent")
    run(parser.parse_args())
