"""Deterministic window policy shared by controllers and the execution harness."""

from dataclasses import dataclass
import json
from typing import Literal

from .model_client import DeepSeekClient, DeepSeekConfig


@dataclass(frozen=True)
class SelectedWindow:
    start_s: int
    end_s: int
    source: Literal["request", "memory", "default"]

    @property
    def window_s(self) -> int:
        return self.end_s - self.start_s


def select_window(start_s: int, requested_s: int | None, duration_s: int,
                  remembered_s: int | None) -> SelectedWindow:
    available = duration_s - start_s
    if start_s < 0 or available <= 0:
        raise ValueError("Requested time window is outside the recording.")
    if requested_s is not None:
        if not 1 <= requested_s <= min(60, available):
            raise ValueError("Requested time window is outside the recording.")
        return SelectedWindow(start_s, start_s + requested_s, "request")
    if remembered_s is not None and 1 <= remembered_s <= min(60, available):
        return SelectedWindow(start_s, start_s + remembered_s, "memory")
    return SelectedWindow(start_s, start_s + min(10, available), "default")


class LocalReplayController(DeepSeekClient):
    """Offline policy controller for the real tool workflow in the local demonstration."""

    def __init__(self):
        super().__init__(DeepSeekConfig(api_key="local-replay-no-network", model="local-replay-policy"))

    def complete(self, messages):
        from .agents import DataProcessingAgent

        context = json.loads(messages[-1]["content"])["context"]
        if "authorized_windows" in context:
            steps = [{"task_id": "prepare", "role": "data_processing", "objective": "Validate and prepare selected EEG",
                      "window_index": 0, "depends_on": []}]
            if context["mode"] != "quality":
                steps.append({"task_id": "analyze", "role": "recognition_analysis", "objective": "Run the compatible EEG tool",
                              "window_index": None, "depends_on": ["prepare"]})
            action = {"steps": steps}
        else:
            inputs, observations = context["inputs"], context["observations"]
            seen = {entry["capability"]: entry["output"] for entry in observations}
            if any(output.get("tool_error") or output.get("quality", {}).get("pass") is False
                   or output.get("compatible") is False for output in seen.values()):
                action = {"kind": "needs_input", "reason": "Input or tool validation failed.",
                          "summary": "Check the recording, required recipe and tool observations."}
            elif inputs.get("mode") in {"rms", "quality"}:
                action = DataProcessingAgent().decide({"context": inputs, "observations": observations}).model_dump(mode="json")
            elif capability := next((cap for cap in context["allowed_capabilities"] if cap not in seen), None):
                if capability == "feature_summary":
                    arguments = {"artifact_ids": inputs["artifact_ids"]}
                elif capability in {"emotion_classification", "subject_verification"}:
                    arguments = {"artifact_id": inputs["artifact_ids"][0]}
                else:
                    arguments = {"record": inputs["record"]}
                action = {"kind": "tool", "capability": capability, "arguments": arguments,
                          "reason": "Run the next authorized tool using the current evidence."}
            else:
                action = {"kind": "complete", "reason": "All required tool evidence is recorded.",
                          "summary": "The selected EEG workflow completed with tool evidence."}
        return {"id": "local-replay-policy", "model": self.config.model, "finish_reason": "stop",
                "content": json.dumps(action), "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
