"""I02-A local multi-role runtime, with explicit scripted control provenance."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import Field, ValidationError

from .agents import Action, CONTROLLERS, Coordinator
from .analysis_policy import select_window
from .contracts import (
    ArtifactRef, Budget, CompletionCriteria, ContractModel, ContractValidator,
    ContractViolation, ControllerSource, EvidenceRef, Identifier, InputRef,
    MemoryCandidate, ROLE_CAPABILITIES, ScopeContext, SourceRef, TaskEnvelope,
    TaskError, TaskResult, TimeWindow, Usage,
)
from .delegation_store import BudgetExceeded, TaskStore, fingerprint
from .memory import ProtocolMemory, RevisionConflict
from .signals import Recording, SignalTools


AVAILABLE = frozenset({"inspect_recording", "measure_rms", "read_protocol", "feature_summary"})


def parsed(cls, value):
    from .delegation_store import encoded
    return cls.model_validate_json(encoded(value))


class DelegationRequest(ContractModel):
    schema_version: Literal["i02-a-1"] = "i02-a-1"
    project: Identifier
    thread: Identifier
    record: Identifier
    mode: Literal["rms", "quality", "emotion", "identity"] = "rms"
    start_s: int = Field(default=0, ge=0)
    window_s: int | None = Field(default=None, ge=1, le=60)
    case_note: str | None = Field(default=None, max_length=12000)
    remember: bool = False
    max_tool_calls: int = Field(default=20, ge=0, le=100)
    max_attempts: int = Field(default=2, ge=1, le=2)
    max_parallel: int = Field(default=2, ge=1, le=2)


class RecordArgs(ContractModel):
    record: Identifier


class MeasureArgs(RecordArgs):
    start_s: int = Field(ge=0)
    end_s: int = Field(gt=0)


class SummaryArgs(ContractModel):
    artifact_id: Identifier


class ChildState(TypedDict, total=False):
    task: dict
    attempt_id: str
    attempt_number: int
    context: dict
    observations: list[dict]
    action: dict
    result: dict


class ParentState(TypedDict, total=False):
    project: str
    thread: str
    approved: bool
    write: dict


class DelegationRuntime:
    def __init__(self, db_dir, saver, *, signals=None, fault=None, controllers=None):
        self.db_dir = Path(db_dir)
        self.store = TaskStore(self.db_dir / "delegation")
        self.memory = ProtocolMemory(self.db_dir / "memory.sqlite")
        self.signals = signals or SignalTools()
        self.fault = fault
        self.controllers = controllers or CONTROLLERS
        self.coordinator = Coordinator()
        self.child_graphs = {
            role: self._child_graph(role, saver) for role in self.controllers
        }
        self.graph = self._parent_graph(saver)

    @staticmethod
    def config(p, t):
        return {"configurable": {"thread_id": f"delegate/{p}/{t}/root"}, "recursion_limit": 50}

    def _hook(self, point, **detail):
        if self.fault:
            self.fault(point, detail)

    def _request(self, p, t):
        return parsed(DelegationRequest, self.store.run(p, t)["request"])

    def _scope(self, request):
        if request.record not in self.signals.registered_records:
            raise ValueError("Recording is not registered in the backend.")
        return ScopeContext(project_id=request.project, record_ids=(request.record,),
                            source="local_record_registry")

    def _objects(self, p, t, kind, cls):
        return tuple(parsed(cls, row["metadata"])
                     for row in self.store.objects(p, t, kind).values())

    def _validator(self, request):
        p, t = request.project, request.thread
        return ContractValidator(
            trusted_scope=self._scope(request), granted_capabilities=AVAILABLE,
            available_capabilities=AVAILABLE,
            artifacts=self._objects(p, t, "artifact", ArtifactRef),
            evidence=self._objects(p, t, "evidence", EvidenceRef),
            sources=self._objects(p, t, "source", SourceRef),
        )

    def _tasks(self, p, t):
        return tuple(parsed(TaskEnvelope, row["envelope"]) for row in self.store.tasks(p, t))

    def _task(self, p, t, task_id):
        return next(item for item in self._tasks(p, t) if item.task_id == task_id)

    def _plan(self, state):
        p, t = state["project"], state["thread"]
        request = self._request(p, t)
        budget = Budget(max_tool_calls=request.max_tool_calls, max_model_calls=0,
                        max_attempts=request.max_attempts, max_tokens=0)
        common = dict(root_task_id="root", scope=self._scope(request), trace_id="trace",
                      budget=budget, completion_criteria=CompletionCriteria())
        root = TaskEnvelope(**common, task_id="root", parent_task_id=None,
                            agent_role="coordinator", objective=f"Complete {request.mode} request.",
                            operation_id="root-operation")
        roles = self.coordinator.roles(request.mode, bool(request.case_note))
        tasks = [root]
        for role in roles:
            task_id = {"case_context": "case", "data_processing": "data",
                       "recognition_analysis": "analysis"}[role]
            capabilities = {
                "case_context": (),
                "data_processing": ("inspect_recording",) if request.mode == "quality"
                    else ("inspect_recording", "read_protocol", "measure_rms"),
                "recognition_analysis": ("feature_summary",),
            }[role]
            criteria = CompletionCriteria()
            if role == "data_processing":
                criteria = CompletionCriteria(
                    required_artifact_types=("metadata",) if request.mode == "quality" else ("rms",),
                    required_evidence_types=("quality_check",) if request.mode == "quality" else ("measurement",),
                    minimum_evidence=1, requires_numeric_evidence=request.mode == "rms",
                )
            if role == "recognition_analysis":
                criteria = CompletionCriteria(
                    required_artifact_types=("rms",), required_evidence_types=("measurement",),
                    minimum_evidence=1, requires_numeric_evidence=True,
                )
            refs = (InputRef(kind="record", ref_id=request.record),) if role == "data_processing" else ()
            if role == "case_context":
                refs = (InputRef(kind="provided", ref_id="case-note"),)
            child = TaskEnvelope(
                **{**common, "completion_criteria": criteria}, task_id=task_id,
                parent_task_id="root", agent_role=role, objective=f"Perform {role} work.",
                operation_id=f"op-{task_id}", allowed_capabilities=capabilities,
                depends_on=("data",) if role == "recognition_analysis" else (), input_refs=refs,
            )
            tasks.append(child)
        self._validator(request).validate_plan(tasks)
        existing = {row["task_id"] for row in self.store.tasks(p, t)}
        for task in tasks:
            if task.task_id not in existing:
                self.store.add_task(p, t, task)
        root_row = next(row for row in self.store.tasks(p, t) if row["task_id"] == "root")
        if root_row["state"] == "planned":
            self.store.transition(p, t, "root", "ready")
            self._hook("after_root_ready", task_id="root")
        if root_row["state"] in {"planned", "ready"}:
            self.store.transition(p, t, "root", "running")
        return {}

    def _parent_graph(self, saver):
        def review(state):
            p, t = state["project"], state["thread"]
            window = self._selected_window(p, t)
            return {"approved": interrupt({
                "action": "remember_analysis_window", **window,
                "project": p, "thread": t,
            })}

        def commit(state):
            p, t = state["project"], state["thread"]
            if state["approved"] is not True:
                return {"write": {"status": "declined"}}
            window = self._selected_window(p, t)
            try:
                revision = self.memory.write(
                    p, window["scope"], window["window_s"], window["expected_revision"],
                    f"delegation/{t}",
                )
                self._hook("after_memory_commit", task_id="root")
                return {"write": {"status": "saved", "revision": asdict(revision)}}
            except RevisionConflict as exc:
                return {"write": {"status": "conflict", "detail": str(exc)}}

        def after_dispatch(state):
            p, t = state["project"], state["thread"]
            request = self._request(p, t)
            children = [row for row in self.store.tasks(p, t) if row["task_id"] != "root"]
            return "review" if (
                children and all(row["state"] == "succeeded" for row in children)
                and request.remember and self._review_mode(request)
            ) else "finalize"

        graph = StateGraph(ParentState)
        graph.add_node("plan", self._plan)
        graph.add_node("dispatch", self._dispatch)
        graph.add_node("review", review)
        graph.add_node("commit", commit)
        graph.add_node("finalize", self._finalize)
        graph.add_edge(START, "plan")
        graph.add_edge("plan", "dispatch")
        graph.add_conditional_edges("dispatch", after_dispatch)
        graph.add_edge("review", "commit")
        graph.add_edge("commit", "finalize")
        graph.add_edge("finalize", END)
        return graph.compile(checkpointer=saver)

    def _review_mode(self, request):
        return request.mode == "rms"

    def _child_graph(self, role, saver):
        def reason(state):
            task = parsed(TaskEnvelope, state["task"])
            # All local decision state is checkpointed, never kept on a shared controller.
            action = self.controllers[role]().decide(state)
            if not isinstance(action, Action):
                action = parsed(Action, action)
            p, t = state["context"]["project"], state["context"]["thread"]
            self.store.event(p, t, task.task_id, "decision", {
                "kind": action.kind, "reason": action.reason, "controller": "scripted",
            })
            return {"action": action.model_dump(mode="json")}

        def act(state):
            action = parsed(Action, state["action"])
            output = self._call(state, action)
            return {"observations": [
                *state.get("observations", []),
                {"capability": action.capability, "output": output},
            ]}

        def finish(state):
            return {"result": self._result(state).model_dump(mode="json")}

        graph = StateGraph(ChildState)
        graph.add_node("reason", reason)
        graph.add_node("act", act)
        graph.add_node("finish", finish)
        graph.add_edge(START, "reason")
        graph.add_conditional_edges("reason", lambda s: "act" if s["action"]["kind"] == "tool" else "finish")
        graph.add_edge("act", "reason")
        graph.add_edge("finish", END)
        return graph.compile(checkpointer=saver)

    def _context(self, request, task):
        base = {"project": request.project, "thread": request.thread}
        if task.agent_role == "case_context":
            return {**base, "case_note": request.case_note}
        if task.agent_role == "data_processing":
            return {**base, "record": request.record, "mode": request.mode,
                    "start_s": request.start_s, "window_s": request.window_s}
        if task.agent_role == "recognition_analysis":
            return {**base, "rms_artifact": "rms"}
        raise ValueError("Unknown role context.")

    def _register_artifact(self, request, task, ref_id, content, data_type, metadata=None, window=None):
        details = metadata or {}
        artifact = ArtifactRef(
            artifact_id=ref_id, scope=task.scope, source_task_id=task.task_id,
            source_record_ids=(request.record,), data_type=data_type,
            created_at=datetime.now(timezone.utc), checksum_sha256=fingerprint(content),
            tool_version=details.get("implementation", "delegation-v1"),
            window=window, channels=tuple(details.get("channels", ())),
            sampling_hz=float(details["sampling_hz"]) if "sampling_hz" in details else None,
            unit="uV" if data_type == "rms" else None,
            processing_steps=(data_type,),
        )
        return self.store.put_object(request.project, request.thread, "artifact", ref_id,
                                     artifact.model_dump(mode="json"), content)

    def _register_evidence(self, request, task, ref_id, source, kind, *, values=None, excerpt=None):
        evidence = EvidenceRef(
            evidence_id=ref_id, scope=task.scope, source_task_id=task.task_id,
            source_ref=source, kind=kind, created_at=datetime.now(timezone.utc),
            values=values or {}, excerpt=excerpt,
        )
        return self.store.put_object(request.project, request.thread, "evidence", ref_id,
                                     evidence.model_dump(mode="json"),
                                     {"values": values or {}, "excerpt": excerpt})

    def _call(self, state, action):
        task = parsed(TaskEnvelope, state["task"])
        p, t = state["context"]["project"], state["context"]["thread"]
        request = self._request(p, t)
        capability = action.capability
        if capability not in task.allowed_capabilities or capability not in ROLE_CAPABILITIES[task.agent_role]:
            raise ContractViolation("permission", "Action exceeds role or task capabilities.")
        arg_type = {"inspect_recording": RecordArgs, "read_protocol": RecordArgs,
                    "measure_rms": MeasureArgs, "feature_summary": SummaryArgs}.get(capability)
        if arg_type is None:
            raise ContractViolation("unavailable_capability", "Tool is not implemented.")
        args = parsed(arg_type, action.arguments)
        if hasattr(args, "record") and args.record not in task.scope.record_ids:
            raise ContractViolation("scope", "Tool record exceeds task scope.")
        if capability == "feature_summary" and InputRef(kind="artifact", ref_id=args.artifact_id) not in task.input_refs:
            raise ContractViolation("reference", "Summary artifact is not a bound input.")
        if capability == "measure_rms":
            window, _ = self._measurement_policy(request, task.task_id, check_current=True)
            if (args.start_s, args.end_s) != (window.start_s, window.end_s):
                raise ContractViolation("contract", "Tool arguments violate the selected window policy.")
        operation = fingerprint(["i02-tools-v1", capability, args.model_dump(mode="json")])
        call_id, cached = self.store.reserve_call(
            p, t, task, state["attempt_id"], capability, args.model_dump(mode="json"),
            operation, request.max_tool_calls,
        )
        if cached is not None:
            if capability == "read_protocol":
                head = self.memory.head(p, cached["scope"])
                current = head.revision if head else 0
                if current != cached["expected_revision"]:
                    raise RevisionConflict("Protocol changed during recovery; create a new run.")
            self.store.event(p, t, task.task_id, "tool_reused", {"capability": capability})
            return cached
        try:
            self._hook("after_reserve", task_id=task.task_id, capability=capability)
            output = self._tool(request, task, capability, args)
            self._hook("after_artifact", task_id=task.task_id, capability=capability)
            self.store.finish_call(p, t, task.task_id, call_id, output=output)
            self._hook("after_tool", task_id=task.task_id, capability=capability)
            return output
        except Exception as exc:
            self.store.finish_call(p, t, task.task_id, call_id, error=str(exc))
            raise

    def _tool(self, request, task, capability, args):
        p, t = request.project, request.thread
        if capability == "inspect_recording":
            details = asdict(self.signals.inspect(args.record))
            details["channels"] = list(details["channels"])
            self._register_artifact(request, task, "metadata", details, "metadata", details)
            self._register_evidence(
                request, task, "quality", InputRef(kind="artifact", ref_id="metadata"),
                "quality_check", excerpt="Registered recording metadata inspected; artifact quality not measured.",
            )
            return details
        metadata = self.store.objects(p, t, "artifact").get("metadata")
        if capability in {"read_protocol", "measure_rms"} and metadata is None:
            raise ContractViolation("reference", "Recording metadata must be inspected first.")
        if capability == "read_protocol":
            details = metadata["content"]
            head = self.memory.head(p, Recording(**details).scope)
            return {"scope": Recording(**details).scope,
                    "expected_revision": head.revision if head else 0,
                    "window_s": head.window_s if head else None}
        if capability == "measure_rms":
            details = metadata["content"]
            values = self.signals.measure(args.record, Recording(**details), args.start_s, args.end_s)
            self._register_artifact(
                request, task, "rms", values, "rms", details,
                TimeWindow(start_s=float(args.start_s), end_s=float(args.end_s)),
            )
            self._register_evidence(
                request, task, "measurement", InputRef(kind="artifact", ref_id="rms"),
                "measurement", values=values,
            )
            return {"artifact_id": "rms", "evidence_id": "measurement",
                    "start_s": args.start_s, "end_s": args.end_s}
        if capability == "feature_summary":
            entry = self.store.objects(p, t, "artifact")[args.artifact_id]
            if fingerprint(entry["content"]) != entry["metadata"]["checksum_sha256"]:
                raise ContractViolation("reference", "Artifact checksum mismatch.")
            values = entry["content"]
            summary = "Channel RMS (uV): " + ", ".join(f"{key}={value:.4f}" for key, value in values.items())
            content = {"summary": summary, "analysis_type": "RMS feature summary"}
            self._register_artifact(request, task, "summary", content, "feature_summary")
            self._register_evidence(
                request, task, "summary-evidence", InputRef(kind="artifact", ref_id="summary"),
                "quality_check", excerpt=summary,
            )
            return content
        raise ValueError("Unknown capability.")

    def _usage(self, p, t, attempt):
        calls = self.store.calls(p, t, attempt)
        return Usage(tool_calls=len(calls), capability_calls=tuple(row["capability"] for row in calls))

    def _controller_source(self):
        return ControllerSource(kind="scripted")

    def _result(self, state):
        task = parsed(TaskEnvelope, state["task"])
        p, t = state["context"]["project"], state["context"]["thread"]
        request = self._request(p, t)
        action = parsed(Action, state["action"])
        refs, evidence, candidates = (), (), ()
        if action.kind == "complete":
            if task.agent_role == "case_context":
                self._register_evidence(
                    request, task, "case-evidence", InputRef(kind="provided", ref_id="case-note"),
                    "provided_information", excerpt=action.summary,
                )
                evidence = ("case-evidence",)
            elif task.agent_role == "data_processing":
                refs, evidence = (("metadata",), ("quality",)) if request.mode == "quality" else (("rms",), ("measurement",))
                if request.remember and request.mode == "rms":
                    window = self._selected_window(p, t)
                    candidates = (MemoryCandidate(
                        candidate_id="window-candidate", scope=task.scope, memory_type="protocol",
                        content=f"Use a reviewed {window['window_s']} second window.",
                        evidence_refs=("measurement",), applicability={"scope": window["scope"]},
                    ),)
            else:
                refs, evidence = ("rms", "summary"), ("measurement", "summary-evidence")
        return TaskResult(
            task_id=task.task_id, attempt_id=state["attempt_id"],
            attempt_number=state["attempt_number"],
            result_status="needs_input" if action.kind == "needs_input" else "completed",
            summary=action.summary, artifact_refs=refs, evidence_refs=evidence,
            missing_information=(action.summary,) if action.kind == "needs_input" else (),
            memory_candidates=candidates, usage=self._usage(p, t, state["attempt_id"]),
            controller_source=ControllerSource(kind="scripted"),
        )

    def _measurement_policy(self, request, task_id, *, check_current=False):
        p, t = request.project, request.thread
        metadata = self.store.objects(p, t, "artifact").get("metadata")
        if metadata is None or metadata["metadata"]["source_task_id"] != task_id:
            raise ContractViolation("reference", "Recording metadata must be produced by this task.")
        if fingerprint(metadata["content"]) != metadata["metadata"]["checksum_sha256"]:
            raise ContractViolation("reference", "Recording metadata checksum mismatch.")
        calls = [row for row in self.store.calls(p, t)
                 if row["task_id"] == task_id and row["capability"] == "read_protocol"
                 and row["state"] == "succeeded"]
        if not calls:
            raise ContractViolation("reference", "A registered protocol observation is required.")
        protocol = json.loads(calls[-1]["output"])
        details = metadata["content"]
        if protocol["scope"] != Recording(**details).scope:
            raise ContractViolation("reference", "Protocol is incompatible with recording metadata.")
        if check_current:
            head = self.memory.head(p, protocol["scope"])
            if (head.revision if head else 0) != protocol["expected_revision"]:
                raise RevisionConflict("Protocol changed before measurement; create a new run.")
        selected = select_window(request.start_s, request.window_s, details["duration_s"],
                                 protocol["window_s"])
        return selected, protocol

    def _selected_window(self, p, t):
        artifact = self.store.objects(p, t, "artifact")["rms"]["metadata"]
        selected, protocol = self._measurement_policy(
            self._request(p, t), artifact["source_task_id"],
        )
        if (artifact["window"]["start_s"], artifact["window"]["end_s"]) != (
            selected.start_s, selected.end_s,
        ):
            raise ContractViolation("completion", "Registered measurement violates the window policy.")
        return {"scope": protocol["scope"], "expected_revision": protocol["expected_revision"],
                "window_s": selected.window_s, "window_source": selected.source}

    def _execute(self, p, t, task_id):
        request = self._request(p, t)
        while True:
            task = self._task(p, t, task_id)
            rows = self.store.tasks(p, t)
            states = {row["task_id"]: row["state"] for row in rows}
            self._validator(request).validate_dispatch(task, tasks=self._tasks(p, t), dependency_states=states)
            if states[task_id] in {"planned", "blocked"}:
                self.store.transition(p, t, task_id, "ready")
            attempt, number, namespace = self.store.claim(p, t, task)
            context = self._context(request, task)
            self.store.event(p, t, task_id, "context_bound", {"keys": sorted(context), "role": task.agent_role})
            try:
                self._hook("child_start", task_id=task_id, role=task.agent_role)
                state = self.child_graphs[task.agent_role].invoke(
                    {"task": task.model_dump(mode="json"), "attempt_id": attempt,
                     "attempt_number": number, "context": context, "observations": []},
                    {"configurable": {"thread_id": namespace}, "recursion_limit": 32},
                )
                result = parsed(TaskResult, state["result"])
                target = self._validator(request).validate_result(task, result)
                self._hook("before_task_finish", task_id=task_id)
                self.store.finish(p, t, task_id, attempt, target, result.model_dump(mode="json"))
                return
            except Exception as exc:
                retryable = isinstance(exc, TimeoutError)
                category = "timeout" if retryable else "budget" if isinstance(exc, BudgetExceeded) else "contract" if isinstance(exc, (ContractViolation, ValidationError)) else "tool_failure"
                message = str(exc) or type(exc).__name__
                result = TaskResult(
                    task_id=task_id, attempt_id=attempt, attempt_number=number, result_status="failed",
                    summary=message, error=TaskError(category=category, message=message,
                                                     source=task.agent_role, retryable=retryable),
                    usage=self._usage(p, t, attempt), controller_source=self._controller_source(),
                )
                self._validator(request).validate_result(task, result)
                target = "ready" if retryable and number < task.budget.max_attempts else "failed"
                self.store.finish(p, t, task_id, attempt, target, result.model_dump(mode="json"))
                if target == "failed":
                    return

    def _dispatch(self, state):
        p, t = state["project"], state["thread"]
        request = self._request(p, t)
        while True:
            rows = self.store.tasks(p, t)
            states = {row["task_id"]: row["state"] for row in rows}
            ready = []
            for row in rows:
                if row["task_id"] == "root" or row["state"] in {"succeeded", "failed", "waiting_input", "cancelled"}:
                    continue
                task = parsed(TaskEnvelope, row["envelope"])
                if any(states[key] in {"failed", "waiting_input", "cancelled"} for key in task.depends_on):
                    if row["state"] != "blocked":
                        self.store.transition(p, t, task.task_id, "blocked")
                    continue
                if not all(states[key] == "succeeded" for key in task.depends_on):
                    continue
                if task.agent_role == "recognition_analysis" and not task.input_refs:
                    task = parsed(TaskEnvelope, {**task.model_dump(mode="json"), "input_refs": [
                        {"kind": "artifact", "ref_id": "rms"}, {"kind": "evidence", "ref_id": "measurement"},
                    ]})
                    self.store.bind_inputs(p, t, task)
                ready.append(task.task_id)
            if not ready:
                return {}
            with ThreadPoolExecutor(max_workers=request.max_parallel) as pool:
                futures = [pool.submit(self._execute, p, t, task_id) for task_id in ready[:request.max_parallel]]
                for future in futures:
                    future.result()

    def _finalize(self, state):
        p, t = state["project"], state["thread"]
        request = self._request(p, t)
        rows = [row for row in self.store.tasks(p, t) if row["task_id"] != "root"]
        unsupported = request.mode in {"emotion", "identity"}
        waiting = unsupported or any(row["state"] == "waiting_input" for row in rows)
        failed = any(row["state"] in {"failed", "cancelled"} for row in rows) or (
            not waiting and any(row["state"] == "blocked" for row in rows)
        )
        root_state = "failed" if failed else "waiting_input" if waiting else "succeeded"
        artifacts = self.store.objects(p, t, "artifact")
        evidence = self.store.objects(p, t, "evidence")
        summary = artifacts.get("summary", {}).get("content", {}).get("summary")
        summary = summary or ("Requested capability is not implemented." if unsupported else
                              "Task needs attention." if failed or waiting else "Recording metadata checked.")
        error = TaskError(category="tool_failure", message="A required child did not complete.",
                          source="coordinator") if failed else None
        missing = tuple(
            item for row in rows if row["result"]
            for item in row["result"].get("missing_information", ())
        )
        result = TaskResult(
            task_id="root", attempt_id="root-attempt", result_status="failed" if failed else "needs_input" if waiting else "completed",
            summary=summary, artifact_refs=tuple(artifacts), evidence_refs=tuple(evidence),
            missing_information=(missing or ("Provide a validated model and compatible data.",)) if waiting and not failed else (),
            error=error, usage=Usage(), controller_source=ControllerSource(kind="scripted"),
        )
        self._validator(request).validate_result(self._task(p, t, "root"), result)
        self.store.finish(p, t, "root", None, root_state, result.model_dump(mode="json"))
        report = {
            "project": p, "thread": t, "status": root_state, "controller_source": "scripted",
            "analysis_type": None if unsupported else "metadata_check" if request.mode == "quality" else "RMS",
            "conclusion": summary, "result": result.model_dump(mode="json"),
            "tool_calls": self.store.run(p, t)["tool_calls"], "model_calls": 0,
            "write": state.get("write"), "window": self._selected_window(p, t) if "rms" in artifacts else None,
            "capabilities_missing": [request.mode] if unsupported else [],
        }
        self.store.set_report(p, t, report)
        return {}

    def _register_note(self, request):
        if request.case_note:
            source = SourceRef(kind="provided", ref_id="case-note", scope=self._scope(request))
            self.store.put_object(request.project, request.thread, "source", source.ref_id,
                                  source.model_dump(mode="json"), request.case_note)

    def run(self, request: DelegationRequest):
        p, t = request.project, request.thread
        self._scope(request)
        with self.store.lease(p, t):
            self.store.create(p, t, request.model_dump(mode="json"), controller=self._controller_source().kind)
            if self.store.run(p, t)["report"] is not None:
                return self.status(p, t)
            self._register_note(request)
            config = self.config(p, t)
            snapshot = self.graph.get_state(config)
            if any(task.interrupts for task in snapshot.tasks):
                return self.status(p, t)
            self.store.recover(p, t)
            self.graph.invoke(None if snapshot.values else {"project": p, "thread": t}, config)
            return self.status(p, t)

    def resume(self, project, thread, approve=None):
        request = self._request(project, thread)
        if approve is None:
            return self.run(request)
        if not isinstance(approve, bool):
            raise ValueError("Approval must be an explicit boolean.")
        with self.store.lease(project, thread):
            config = self.config(project, thread)
            snapshot = self.graph.get_state(config)
            if not any(task.interrupts for task in snapshot.tasks):
                raise RevisionConflict("No pending protocol review.")
            self.graph.invoke(Command(resume=approve), config)
            return self.status(project, thread)

    def status(self, p, t):
        run = self.store.run(p, t)
        snapshot = self.graph.get_state(self.config(p, t))
        pending = next((i.value for task in snapshot.tasks for i in task.interrupts), None)
        return {
            **(run["report"] or {"project": p, "thread": t, "status": "running"}),
            "status": "pending_review" if pending else (run["report"] or {}).get("status", "running"),
            "review": pending, "tool_calls": run["tool_calls"],
            "tasks": self.store.tasks(p, t), "events": self.store.events(p, t),
            "calls": self.store.calls(p, t),
            "artifacts": self.store.objects(p, t, "artifact"),
        }


@contextmanager
def open_runtime(db_dir: Path, *, signals=None, fault=None, controllers=None):
    db_dir = Path(db_dir)
    runtime_dir = db_dir / "delegation"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with SqliteSaver.from_conn_string(str(runtime_dir / "checkpoints.sqlite")) as saver:
        yield DelegationRuntime(db_dir, saver, signals=signals, fault=fault, controllers=controllers)
