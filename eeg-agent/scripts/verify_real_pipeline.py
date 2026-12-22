"""Exercise deterministic sealed input, scientific preparation, and local frozen models."""

from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eeg_memory.emotion_preprocessing import SealedEmotionTools
from eeg_memory.emotion_runtime import EmotionRequest, open_emotion_runtime
from eeg_memory.identity_runtime import IdentityRequest, open_identity_runtime
from eeg_memory.identity_tools import SealedIdentityTools
from eeg_memory.model_assets import load_model_profiles
from eeg_memory.model_client import DeepSeekConfig
from eeg_memory.simulated_capture import simulate_recording
from scripts.verify_i06 import OfflineFixedWindowController


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config_path, output = args.config.resolve(), args.output.resolve()
    profiles = load_model_profiles(config_path)
    output.mkdir(parents=True, exist_ok=False)
    store, artifacts = output/"sealed", output/"prepared"

    def analyze(family):
        profile = profiles[family]
        record = f"i11-synthetic-{family}"
        snapshot = simulate_recording(store, profile, project="i11", recording_ref=record, seed=11)
        database = output/family
        controller = OfflineFixedWindowController(DeepSeekConfig(api_key="offline-fixture", model="i11-offline-fixture"))
        if family == "emotion":
            tools = SealedEmotionTools(store, snapshot, profile)
            request = EmotionRequest(project="i11", thread=record, record=record)
            with open_emotion_runtime(database, client=controller, signals=tools) as runtime:
                run = runtime.run(request)
            assert run["status"] == "succeeded", run
            prediction, = run["predictions"]
            assert prediction["inference_policy"] == "unseen-independent-window" and not prediction["batch_prior_applied"]
            artifact = next(row["content"] for row in run["artifacts"].values()
                            if row["metadata"]["data_type"] == "eeg_window")
        else:
            tools = SealedIdentityTools(config_path, store, snapshot, profile, artifacts, "template-1")
            request = IdentityRequest(project="i11", thread=record, record=record)
            with open_identity_runtime(database, client=controller, signals=tools) as runtime:
                run = runtime.run(request)
            assert run["status"] == "succeeded", run
            prediction, = run["verifications"]
            assert prediction["decision"] in {"rejected", "verified"} and prediction["score"] is not None
            missing = tools.verify_prepared(record, tools.prepared, "unregistered")
            assert missing["decision"] == "unregistered" and missing["score"] is None
            prediction["unregistered_path"] = missing["decision"]
            artifact = asdict(tools.prepared)
        assert prediction["input_sha256"] == artifact["sha256"] and prediction["capture_version"] == snapshot.version
        return family, {"snapshot": asdict(snapshot), "version": snapshot.version,
                        "artifact": {**artifact, "path": Path(artifact["path"]).name}, "result": prediction,
                        "controller": "offline fixture", "tool_calls": run["tool_calls"]}

    with ThreadPoolExecutor(max_workers=2) as executor:
        evidence = dict(executor.map(analyze, ("emotion", "identity")))
    result = {"application_python": sys.executable, "input": "synthetic", "scientific_models": evidence}
    (output/"result.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({family: value["result"] for family, value in evidence.items()}, allow_nan=False))


if __name__ == "__main__":
    main()
