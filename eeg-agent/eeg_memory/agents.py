"""Separate role controllers for I02-A. All decisions are explicitly scripted."""

from typing import Literal
from pydantic import Field, model_validator

from .analysis_policy import select_window

from .contracts import Capability, ContractModel, Text


class Action(ContractModel):
    kind: Literal["tool", "complete", "needs_input"]
    reason: Text
    capability: Capability | None = None
    arguments: dict = Field(default_factory=dict)
    summary: Text | None = None

    @model_validator(mode="after")
    def shape(self):
        if self.kind == "tool" and self.capability is None:
            raise ValueError("tool actions require a capability")
        if self.kind != "tool" and (self.capability is not None or self.arguments or self.summary is None):
            raise ValueError("terminal actions require a summary and no tool request")
        return self


def observed(state, capability):
    return next((item["output"] for item in state.get("observations", ())
                 if item["capability"] == capability), None)


class Coordinator:
    def roles(self, mode, has_note):
        if mode in {"emotion", "identity"}:
            return ()
        roles = ["data_processing"]
        if mode == "rms":
            roles += ["recognition_analysis"]
            if has_note:
                roles.insert(0, "case_context")
        return tuple(roles)


class CaseContextAgent:
    def decide(self, state):
        note = state["context"].get("case_note")
        return Action(kind="complete", reason="Summarize only the supplied information.",
                      summary=note if note else "No additional subject information was supplied.")


class DataProcessingAgent:
    def decide(self, state):
        ctx = state["context"]
        metadata = observed(state, "inspect_recording")
        if metadata is None:
            return Action(kind="tool", capability="inspect_recording",
                          arguments={"record": ctx["record"]}, reason="Check the registered recording.")
        available = metadata["duration_s"] - ctx["start_s"]
        if available <= 0 or (ctx["window_s"] is not None and ctx["window_s"] > available):
            return Action(kind="needs_input", reason="The requested window is outside the recording.",
                          summary="Provide a time window within the recording.")
        if ctx["mode"] == "quality":
            return Action(kind="complete", reason="Metadata checks are complete.",
                          summary="Recording metadata and requested bounds were checked; signal artifact quality was not measured.")
        protocol = observed(state, "read_protocol")
        if protocol is None:
            return Action(kind="tool", capability="read_protocol", arguments={"record": ctx["record"]},
                          reason="Read the current compatible window protocol.")
        measurement = observed(state, "measure_rms")
        if measurement is None:
            window = select_window(ctx["start_s"], ctx["window_s"],
                                   metadata["duration_s"], protocol.get("window_s"))
            return Action(kind="tool", capability="measure_rms",
                          arguments={"record": ctx["record"], "start_s": window.start_s,
                                     "end_s": window.end_s},
                          reason="Measure the validated window with the numeric tool.")
        return Action(kind="complete", reason="The requested measurement has evidence.",
                      summary="Computed channel RMS in microvolts.")


class RecognitionAnalysisAgent:
    def decide(self, state):
        summary = observed(state, "feature_summary")
        if summary is None:
            return Action(kind="tool", capability="feature_summary",
                          arguments={"artifact_id": state["context"]["rms_artifact"]},
                          reason="Summarize the registered numeric artifact.")
        return Action(kind="complete", reason="The feature result is supported by registered evidence.",
                      summary=summary["summary"])


CONTROLLERS = {
    "case_context": CaseContextAgent,
    "data_processing": DataProcessingAgent,
    "recognition_analysis": RecognitionAnalysisAgent,
}
