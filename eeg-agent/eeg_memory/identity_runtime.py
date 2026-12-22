"""Identity tool in the same fixed-window LangGraph harness as emotion."""

from typing import Literal

from pydantic import Field, model_validator

from .contracts import InputRef, ScopeContext, TimeWindow
from .emotion_runtime import EmotionRuntime, open_emotion_runtime, EMOTION_PLAN
from .model_runtime import ModelRequest
from .orchestrator import parsed


class IdentityRequest(ModelRequest):
    schema_version: Literal["i06-1"] = "i06-1"
    mode: Literal["identity"] = "identity"
    max_model_calls: int = Field(default=12, ge=1, le=16)

    @model_validator(mode="after")
    def fixed_input(self):
        if self.windows or self.start_s or self.window_s not in (None,4) or self.remember or self.case_note:
            raise ValueError("Identity verification uses one fixed four-second anonymous query.")
        return self


class IdentityRuntime(EmotionRuntime):
    window_seconds = 4
    recognition_tool = "subject_verification"
    prediction_type = "identity_verification"
    prediction_key = "verifications"
    numeric_prediction_required = False
    capabilities = frozenset({"inspect_recording","read_protocol","prepare_eeg","subject_verification"})
    plan_instruction = EMOTION_PLAN.replace("emotion", "identity").replace("ten-second", "four-second")
    action_instruction = """You are a professional subagent with a fixed EEG verification workflow.
Output exactly one JSON object with one of these shapes:
{"kind":"tool","capability":"inspect_recording","arguments":{"record":"copy inputs.record"},"reason":"inspect input"}
{"kind":"complete","summary":"summarize the executed tool evidence","reason":"evidence ready"}
{"kind":"needs_input","summary":"state the missing condition","reason":"insufficient input"}
Use the exact assigned capability. Data: inspect_recording, read_protocol, prepare_eeg, complete.
All three take {"record":"actual inputs.record"}. Stop if quality fails or the recipe is incompatible.
Recognition: call subject_verification({"artifact_id":"actual ID from inputs.artifact_ids"}) then
complete with the returned decision (verified, rejected or unregistered). Rejected and unregistered
are completed tool results. Do not guess a subject or use any other template. No additional keys."""

    def _request(self, p, t):
        return parsed(IdentityRequest,self.store.run(p,t)["request"])

    def _scope(self, request):
        if request.record not in self.signals.registered_records:
            raise ValueError("Identity query is not registered.")
        return ScopeContext(project_id=request.project,record_ids=(request.record,),
                            source="local_identity_registry")

    def _prediction_summary(self, predictions):
        if not predictions:
            return "Identity verification evidence is unavailable."
        return f"Frozen claimed-template decision: {predictions[0]['decision']}."

    def _emotion_tool(self, request, task, cap, args):
        p,t,name = request.project,request.thread,task.task_id
        if cap == "inspect_recording":
            observation = self.signals.inspect_quality(args.record)
            output = {**observation,"protocol_scope":f"{observation['recipe']}/18ch/300Hz"}
            self._register_artifact(request,task,self._id(name,"metadata"),output,"metadata",observation)
            return {key:value for key,value in output.items() if key != "input_sha256"}
        if cap == "read_protocol":
            meta = self._checked_artifact(p,t,self._id(name,"metadata"),"metadata")["content"]
            return {"scope":meta["protocol_scope"],"expected_revision":0,"window_s":4,
                    "window_source":"fixed_model","required_recipe":meta["recipe"],"compatible":True}
        if cap == "prepare_eeg":
            meta = self._checked_artifact(p,t,self._id(name,"metadata"),"metadata")["content"]
            prepare_query = getattr(self.signals, "prepare_query", None)
            if prepare_query is not None:
                meta = prepare_query(args.record)
            ref = self._id(name,"eeg")
            self._register_artifact(request,task,ref,meta,"eeg_window",meta,TimeWindow(start_s=0.,end_s=4.))
            self._register_evidence(request,task,self._id(name,"quality"),InputRef(kind="artifact",ref_id=ref),
                                    "quality_check",excerpt="Verified immutable native 18-channel query window.")
            return {"artifact_id":ref,"shape":meta["shape"],"sampling_hz":meta["sampling_hz"]}
        artifact = self._checked_artifact(p,t,args.artifact_id,"eeg_window")
        checksum = artifact["content"]["input_sha256"]
        output = self.signals.verify(request.record,checksum)
        score, decision = output["score"],output["decision"]
        if output["input_sha256"] != checksum or output["record_id"] != request.record:
            raise ValueError("Identity output does not bind the current query.")
        threshold = self.signals.registry["threshold"]
        if output["threshold_version"] != self.signals.registry["threshold_version"] or output["threshold"] != threshold:
            raise ValueError("Identity decision does not use the pinned threshold.")
        if score is None:
            if decision != "unregistered":
                raise ValueError("Unscored identity result is inconsistent.")
        elif not -1.000001 <= score <= 1.000001 or decision != ("verified" if score>=threshold else "rejected"):
            raise ValueError("Identity decision does not match the measured score.")
        ref = self._id(name,"prediction")
        self._register_artifact(request,task,ref,{**output,**self.signals.public()},self.prediction_type)
        self._register_evidence(request,task,self._id(name,"prediction-evidence"),InputRef(kind="artifact",ref_id=ref),
                                "model_output",values={} if score is None else {"similarity":score},
                                excerpt=f"Fixed claimed-template decision: {decision}.")
        return {"artifact_id":ref,"decision":decision}


def open_identity_runtime(db_dir, *, client, signals, fault=None):
    return open_emotion_runtime(db_dir,client=client,signals=signals,fault=fault,runtime_class=IdentityRuntime)
