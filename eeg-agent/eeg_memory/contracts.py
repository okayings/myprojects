"""I01 contracts only: no scheduling, tool execution, authentication or storage."""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime, timezone
from types import MappingProxyType
from typing import Annotated, Literal, TypeAlias

from pydantic import (
    AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator,
)


Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Role: TypeAlias = Literal[
    "coordinator", "case_context", "data_processing", "recognition_analysis",
]
Capability: TypeAlias = Literal[
    "inspect_recording", "measure_rms", "read_protocol", "read_case_context",
    "read_experience", "feature_summary", "emotion_classification", "subject_verification", "prepare_eeg",
]
TaskStatus: TypeAlias = Literal[
    "planned", "ready", "running", "succeeded", "waiting_input",
    "failed", "blocked", "cancelled",
]
ReferenceKind: TypeAlias = Literal["record", "artifact", "evidence", "provided", "memory"]

ROLE_CAPABILITIES: Mapping[str, frozenset[str]] = MappingProxyType({
    "coordinator": frozenset({"read_protocol", "read_experience"}),
    "case_context": frozenset({"read_case_context", "read_experience"}),
    "data_processing": frozenset({"inspect_recording", "measure_rms", "read_protocol", "prepare_eeg", "read_experience"}),
    "recognition_analysis": frozenset({
        "feature_summary", "emotion_classification", "subject_verification", "read_experience",
    }),
})
KNOWN_CAPABILITIES = frozenset().union(*ROLE_CAPABILITIES.values())
# Existing callable tools, not a claim that Agent runtimes have been implemented.
DEFAULT_AVAILABLE_CAPABILITIES = frozenset({
    "inspect_recording", "measure_rms", "read_protocol",
})


class ContractViolation(ValueError):
    """A contextual rejection callers can map to a structured task outcome."""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _unique(values: Sequence, label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"{label} must not contain duplicates")


class ContractModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, frozen=True, validate_default=True,
        revalidate_instances="always", allow_inf_nan=False,
    )


class ScopeContext(ContractModel):
    project_id: Identifier
    record_ids: tuple[Identifier, ...] = ()
    subject_id: Identifier | None = None
    session_id: Identifier | None = None
    source: Text

    @model_validator(mode="after")
    def distinct_records(self):
        _unique(self.record_ids, "record_ids")
        return self


class InputRef(ContractModel):
    kind: ReferenceKind
    ref_id: Identifier


class Budget(ContractModel):
    max_tool_calls: int = Field(ge=0)
    max_model_calls: int = Field(ge=0)
    max_attempts: int = Field(default=1, ge=1)
    max_tokens: int | None = Field(default=None, ge=0)
    deadline_at: AwareDatetime | None = None


class CompletionCriteria(ContractModel):
    required_artifact_types: tuple[Text, ...] = ()
    required_evidence_types: tuple[Text, ...] = ()
    minimum_evidence: int = Field(default=0, ge=0)
    requires_numeric_evidence: bool = False
    numeric_evidence_kind: Literal["measurement", "model_output"] = "measurement"

    @model_validator(mode="after")
    def distinct_requirements(self):
        _unique(self.required_artifact_types, "required_artifact_types")
        _unique(self.required_evidence_types, "required_evidence_types")
        return self


class TaskEnvelope(ContractModel):
    schema_version: Literal["1.0"] = "1.0"
    root_task_id: Identifier
    task_id: Identifier
    parent_task_id: Identifier | None
    agent_role: Role
    objective: Text
    scope: ScopeContext
    input_refs: tuple[InputRef, ...] = ()
    depends_on: tuple[Identifier, ...] = ()
    allowed_capabilities: tuple[Capability, ...] = ()
    budget: Budget
    completion_criteria: CompletionCriteria
    trace_id: Identifier
    operation_id: Identifier

    @model_validator(mode="after")
    def local_invariants(self):
        _unique(self.depends_on, "depends_on")
        _unique(self.allowed_capabilities, "allowed_capabilities")
        _unique(tuple((ref.kind, ref.ref_id) for ref in self.input_refs), "input_refs")
        if self.task_id in self.depends_on or self.task_id == self.parent_task_id:
            raise ValueError("a task cannot depend on or parent itself")
        if self.parent_task_id is None:
            if self.task_id != self.root_task_id or self.agent_role != "coordinator":
                raise ValueError("the root must be a coordinator with task_id=root_task_id")
        elif self.task_id == self.root_task_id:
            raise ValueError("a child cannot use the root task ID")
        return self


class TimeWindow(ContractModel):
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)

    @model_validator(mode="after")
    def ordered(self):
        if self.end_s <= self.start_s:
            raise ValueError("end_s must be greater than start_s")
        return self


class ArtifactRef(ContractModel):
    artifact_id: Identifier
    scope: ScopeContext
    source_task_id: Identifier
    source_record_ids: tuple[Identifier, ...] = ()
    data_type: Text
    created_at: AwareDatetime
    checksum_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    tool_version: Text
    model_version: Text | None = None
    window: TimeWindow | None = None
    channels: tuple[Text, ...] = ()
    sampling_hz: float | None = Field(default=None, gt=0)
    unit: Text | None = None
    processing_steps: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def lineage(self):
        _unique(self.source_record_ids, "source_record_ids")
        _unique(self.channels, "channels")
        if not set(self.source_record_ids) <= set(self.scope.record_ids):
            raise ValueError("artifact records must belong to its scope")
        if self.data_type in {"eeg_signal", "rms"} and (
            not self.source_record_ids or self.window is None or not self.channels
            or self.sampling_hz is None or self.unit is None
        ):
            raise ValueError("EEG/RMS artifacts require recording, window, channels, rate and unit")
        return self


class EvidenceRef(ContractModel):
    evidence_id: Identifier
    scope: ScopeContext
    source_task_id: Identifier
    source_ref: InputRef
    kind: Literal["measurement", "provided_information", "model_output", "quality_check"]
    created_at: AwareDatetime
    values: dict[Text, float] = Field(default_factory=dict)
    excerpt: Text | None = None

    @model_validator(mode="after")
    def content(self):
        if self.source_ref.kind == "evidence":
            raise ValueError("evidence must reference an original source or artifact")
        if not self.values and self.excerpt is None:
            raise ValueError("evidence requires values or a source excerpt")
        if self.kind == "measurement" and (
            not self.values or self.source_ref.kind != "artifact"
        ):
            raise ValueError("measurement evidence requires values and an artifact")
        return self


class SourceRef(ContractModel):
    """A backend-registered provided-information or stored-memory reference."""

    kind: Literal["provided", "memory"]
    ref_id: Identifier
    scope: ScopeContext
    status: Literal["active", "revoked"] = "active"
    valid_until: AwareDatetime | None = None


class MemoryCandidate(ContractModel):
    candidate_id: Identifier
    scope: ScopeContext
    memory_type: Literal["protocol", "event", "strategy"]
    content: Text
    evidence_refs: tuple[Identifier, ...] = Field(min_length=1)
    applicability: dict[Text, Text] = Field(default_factory=dict)
    valid_from: AwareDatetime | None = None
    valid_until: AwareDatetime | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    source_status: Literal["observed", "user_reported", "confirmed"] = "observed"
    status: Literal["proposed"] = "proposed"
    supersedes_revision: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validity(self):
        _unique(self.evidence_refs, "candidate evidence_refs")
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("candidate validity must have a positive interval")
        return self

    @property
    def requires_approval(self) -> bool:
        return self.memory_type in {"protocol", "strategy"}


class TaskError(ContractModel):
    category: Literal[
        "contract", "missing_information", "unavailable_capability", "data_quality",
        "tool_failure", "timeout", "budget", "conflict",
    ]
    message: Text
    source: Text
    retryable: bool = False


class Usage(ContractModel):
    """One attempt's consumption; aggregate accounting belongs to I02."""

    tool_calls: int = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0)
    cached_model_calls: int = Field(default=0, ge=0)
    input_tokens: int | None = Field(default=0, ge=0)
    output_tokens: int | None = Field(default=0, ge=0)
    capability_calls: tuple[Capability, ...] = ()

    @model_validator(mode="after")
    def call_count(self):
        if self.tool_calls != len(self.capability_calls):
            raise ValueError("tool_calls must match capability_calls")
        return self


class ControllerSource(ContractModel):
    kind: Literal["scripted", "model"]
    provider: Text | None = None
    model_id: Text | None = None

    @model_validator(mode="after")
    def attribution(self):
        if self.kind == "model" and (self.provider is None or self.model_id is None):
            raise ValueError("model controllers require provider and model_id")
        if self.kind == "scripted" and (self.provider is not None or self.model_id is not None):
            raise ValueError("scripted controllers cannot claim a model identity")
        return self


class TaskResult(ContractModel):
    task_id: Identifier
    attempt_id: Identifier
    attempt_number: int = Field(default=1, ge=1)
    result_status: Literal["completed", "needs_input", "failed"]
    summary: Text
    artifact_refs: tuple[Identifier, ...] = ()
    evidence_refs: tuple[Identifier, ...] = ()
    missing_information: tuple[Text, ...] = ()
    error: TaskError | None = None
    suggested_next_step: Text | None = None
    memory_candidates: tuple[MemoryCandidate, ...] = ()
    usage: Usage
    controller_source: ControllerSource

    @model_validator(mode="after")
    def outcome(self):
        _unique(self.artifact_refs, "result artifact_refs")
        _unique(self.evidence_refs, "result evidence_refs")
        _unique(tuple(item.candidate_id for item in self.memory_candidates), "candidate_ids")
        if self.result_status == "completed" and (self.error or self.missing_information):
            raise ValueError("completed results cannot contain errors or missing information")
        if self.result_status == "needs_input" and (not self.missing_information or self.error):
            raise ValueError("needs_input requires missing information and no error")
        if self.result_status == "failed" and (self.error is None or self.missing_information):
            raise ValueError("failed results require an error and no missing-information outcome")
        if self.result_status != "completed" and self.memory_candidates:
            raise ValueError("incomplete attempts cannot propose memory updates")
        if self.controller_source.kind == "scripted" and (
            self.usage.model_calls or self.usage.cached_model_calls
            or self.usage.input_tokens != 0 or self.usage.output_tokens != 0
        ):
            raise ValueError("scripted controllers cannot claim model consumption")
        if (
            self.controller_source.kind == "model" and self.result_status == "completed"
            and self.usage.model_calls + self.usage.cached_model_calls == 0
        ):
            raise ValueError("model-completed results require a model call")
        return self


_TRANSITIONS = {
    "planned": {"ready", "blocked", "cancelled"},
    "ready": {"running", "blocked", "cancelled"},
    "running": {"ready", "succeeded", "waiting_input", "failed", "cancelled"},
    "waiting_input": {"ready", "cancelled"},
    "blocked": {"ready", "cancelled"},
    "succeeded": set(), "failed": set(), "cancelled": set(),
}


def validate_transition(current: TaskStatus, target: TaskStatus) -> TaskStatus:
    if current not in _TRANSITIONS or target not in _TRANSITIONS:
        raise ContractViolation("state", "unknown task status")
    if current != target and target not in _TRANSITIONS[current]:
        raise ContractViolation("state", f"invalid transition: {current} -> {target}")
    return target


def _within(scope: ScopeContext, authority: ScopeContext) -> None:
    if (
        scope.project_id != authority.project_id
        or scope.subject_id != authority.subject_id
        or scope.session_id != authority.session_id
        or scope.source != authority.source
        or not set(scope.record_ids) <= set(authority.record_ids)
    ):
        raise ContractViolation("scope", "scope differs from or exceeds the issued authority")


def _index(items: Sequence, key: str) -> dict:
    indexed = {getattr(item, key): item for item in items}
    if len(indexed) != len(items):
        raise ContractViolation("reference", f"duplicate registered {key}")
    return indexed


class ContractValidator:
    """Validate against service-issued authority and registered metadata.

    This class does not establish the trust of its inputs, read files, inspect
    EEG values or execute a task. The caller must supply canonical registries,
    not accept them from an Agent's request.
    """

    def __init__(
        self, *, trusted_scope: ScopeContext, granted_capabilities: Collection[str],
        available_capabilities: Collection[str] = DEFAULT_AVAILABLE_CAPABILITIES,
        artifacts: Sequence[ArtifactRef] = (), evidence: Sequence[EvidenceRef] = (),
        sources: Sequence[SourceRef] = (),
    ):
        self.scope = trusted_scope
        self.granted = frozenset(granted_capabilities)
        self.available = frozenset(available_capabilities)
        if (self.granted | self.available) - KNOWN_CAPABILITIES:
            raise ContractViolation("capability", "unknown capability in service configuration")
        self.artifacts = _index(artifacts, "artifact_id")
        self.evidence = _index(evidence, "evidence_id")
        self.sources = _index(sources, "ref_id")

    def _authority(self, task: TaskEnvelope, *, require_available: bool = True) -> None:
        _within(task.scope, self.scope)
        requested = set(task.allowed_capabilities)
        if not requested <= self.granted or not requested <= ROLE_CAPABILITIES[task.agent_role]:
            raise ContractViolation("permission", "task capabilities exceed entry or role grants")
        if require_available and not requested <= self.available:
            unavailable = ", ".join(sorted(requested - self.available))
            raise ContractViolation("unavailable_capability", f"capability unavailable: {unavailable}")

    def validate_plan(self, tasks: Sequence[TaskEnvelope]) -> None:
        plan = _index(tasks, "task_id")
        roots = [task for task in tasks if task.parent_task_id is None]
        if len(roots) != 1:
            raise ContractViolation("dependency", "a plan must contain exactly one root")
        root = roots[0]
        _index(tasks, "operation_id")
        parent_chains: dict[str, set[str]] = {}
        for task in tasks:
            self._authority(task)
            if task.root_task_id != root.task_id or task.trace_id != root.trace_id:
                raise ContractViolation("dependency", "task root or trace differs from the plan")
            if set(task.depends_on) - plan.keys():
                raise ContractViolation("dependency", "dependency not registered in this plan")
            if task.parent_task_id is not None:
                parent = plan.get(task.parent_task_id)
                if parent is None or parent.agent_role != "coordinator":
                    raise ContractViolation("dependency", "parent must be a registered coordinator")
                _within(task.scope, parent.scope)
                for field in ("max_tool_calls", "max_model_calls", "max_attempts", "max_tokens"):
                    limit, child = getattr(parent.budget, field), getattr(task.budget, field)
                    if limit is not None and (child is None or child > limit):
                        raise ContractViolation("budget", f"child exceeds parent {field}")
                if parent.budget.deadline_at is not None and (
                    task.budget.deadline_at is None
                    or task.budget.deadline_at > parent.budget.deadline_at
                ):
                    raise ContractViolation("budget", "child exceeds parent deadline")
            ancestors = {task.task_id}
            current = task
            while current.parent_task_id is not None:
                if current.parent_task_id in ancestors:
                    raise ContractViolation("dependency", "cycle in parent relationships")
                ancestors.add(current.parent_task_id)
                parent = plan.get(current.parent_task_id)
                if parent is None:
                    raise ContractViolation("dependency", "ancestor not registered in this plan")
                current = parent
            if current.task_id != root.task_id:
                raise ContractViolation("dependency", "parent chain does not reach the root")
            parent_chains[task.task_id] = ancestors - {task.task_id}
        for task in tasks:
            for dependency in task.depends_on:
                if (
                    dependency in parent_chains[task.task_id]
                    or task.task_id in parent_chains[dependency]
                ):
                    raise ContractViolation(
                        "dependency", "completion dependencies cannot connect ancestors and descendants",
                    )
        remaining = {task.task_id: set(task.depends_on) for task in tasks}
        while remaining:
            ready = {key for key, dependencies in remaining.items() if not dependencies}
            if not ready:
                raise ContractViolation("dependency", "cycle in task dependencies")
            remaining = {
                key: dependencies - ready for key, dependencies in remaining.items() if key not in ready
            }

    def _resolve(self, ref: InputRef, scope: ScopeContext, now: datetime) -> str | None:
        if ref.kind == "record":
            if ref.ref_id not in scope.record_ids:
                raise ContractViolation("reference", "record not registered in task scope")
            return None
        registry = (
            self.artifacts if ref.kind == "artifact"
            else self.evidence if ref.kind == "evidence" else self.sources
        )
        value = registry.get(ref.ref_id)
        if value is None:
            raise ContractViolation("reference", f"unregistered {ref.kind}: {ref.ref_id}")
        _within(value.scope, scope)
        if ref.kind in {"provided", "memory"}:
            if value.kind != ref.kind or value.status != "active":
                raise ContractViolation("reference", "source kind is incorrect or revoked")
            if value.valid_until is not None and value.valid_until <= now:
                raise ContractViolation("reference", "source has expired")
            return None
        if ref.kind == "evidence":
            self._resolve(value.source_ref, value.scope, now)
            if value.kind == "measurement":
                artifact = self.artifacts[value.source_ref.ref_id]
                if artifact.source_task_id != value.source_task_id:
                    raise ContractViolation("reference", "measurement and artifact producers differ")
        return value.source_task_id

    def validate_dispatch(
        self, task: TaskEnvelope, *, tasks: Sequence[TaskEnvelope],
        dependency_states: Mapping[str, TaskStatus], now: datetime | None = None,
    ) -> None:
        self.validate_plan(tasks)
        plan = _index(tasks, "task_id")
        if plan.get(task.task_id) != task:
            raise ContractViolation("dependency", "dispatch task differs from its registered plan")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ContractViolation("contract", "now must include a timezone")
        if task.budget.deadline_at is not None and instant >= task.budget.deadline_at:
            raise ContractViolation("budget", "task deadline has expired")
        ancestors = set(task.depends_on)
        queue = list(task.depends_on)
        while queue:
            for dependency in plan[queue.pop()].depends_on:
                if dependency not in ancestors:
                    ancestors.add(dependency)
                    queue.append(dependency)
        if any(dependency_states.get(key) != "succeeded" for key in ancestors):
            raise ContractViolation("dependency", "task dependencies have not succeeded")
        for ref in task.input_refs:
            producer = self._resolve(ref, task.scope, instant)
            if producer in plan and (
                producer not in ancestors or dependency_states.get(producer) != "succeeded"
            ):
                raise ContractViolation("dependency", "input producer is not a completed dependency")

    def validate_result(
        self, task: TaskEnvelope, result: TaskResult, *, now: datetime | None = None,
    ) -> TaskStatus:
        self._authority(task, require_available=result.result_status == "completed")
        if task.task_id != result.task_id:
            raise ContractViolation("result", "result belongs to a different task")
        usage, budget = result.usage, task.budget
        if (
            usage.tool_calls > budget.max_tool_calls
            or usage.model_calls > budget.max_model_calls
            or result.attempt_number > budget.max_attempts
            or budget.max_tokens is not None and (
                usage.input_tokens is None or usage.output_tokens is None
                or usage.input_tokens + usage.output_tokens > budget.max_tokens
            )
        ):
            raise ContractViolation("budget", "attempt exceeds its task budget")
        if not set(usage.capability_calls) <= set(task.allowed_capabilities):
            raise ContractViolation("permission", "result claims calls outside task grants")
        instant = now or datetime.now(timezone.utc)
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise ContractViolation("contract", "now must include a timezone")
        artifacts = []
        for ref_id in result.artifact_refs:
            self._resolve(InputRef(kind="artifact", ref_id=ref_id), task.scope, instant)
            artifacts.append(self.artifacts[ref_id])
        evidence = []
        for ref_id in result.evidence_refs:
            self._resolve(InputRef(kind="evidence", ref_id=ref_id), task.scope, instant)
            evidence.append(self.evidence[ref_id])
        for candidate in result.memory_candidates:
            _within(candidate.scope, task.scope)
            if not set(candidate.evidence_refs) <= set(result.evidence_refs):
                raise ContractViolation("reference", "candidate must cite returned registered evidence")
            for ref_id in candidate.evidence_refs:
                self._resolve(InputRef(kind="evidence", ref_id=ref_id), candidate.scope, instant)
        if result.result_status != "completed":
            return "waiting_input" if result.result_status == "needs_input" else "failed"
        criteria = task.completion_criteria
        if not set(criteria.required_artifact_types) <= {item.data_type for item in artifacts}:
            raise ContractViolation("completion", "required artifact types are missing")
        if (
            len(evidence) < criteria.minimum_evidence
            or not set(criteria.required_evidence_types) <= {item.kind for item in evidence}
        ):
            raise ContractViolation("completion", "required evidence is missing")
        numeric = criteria.requires_numeric_evidence or "measure_rms" in usage.capability_calls
        numeric_kind = "measurement" if "measure_rms" in usage.capability_calls else criteria.numeric_evidence_kind
        if numeric and not any(item.kind == numeric_kind and item.values and item.source_ref.kind == "artifact" for item in evidence):
            raise ContractViolation("completion", f"numeric completion requires registered {numeric_kind} artifact evidence")
        return "succeeded"
