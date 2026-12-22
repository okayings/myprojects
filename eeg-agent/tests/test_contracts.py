from datetime import datetime, timedelta, timezone
import unittest

from pydantic import ValidationError

from eeg_memory.contracts import (
    ArtifactRef, Budget, CompletionCriteria, ContractValidator, ContractViolation,
    ControllerSource, DEFAULT_AVAILABLE_CAPABILITIES, EvidenceRef, InputRef,
    KNOWN_CAPABILITIES, MemoryCandidate, ScopeContext, SourceRef, TaskEnvelope,
    TaskError, TaskResult, TimeWindow, Usage, validate_transition,
)


NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


def revise(model, **changes):
    return type(model).model_validate({**model.model_dump(), **changes})


def scope(**changes):
    return ScopeContext(
        **{"project_id": "p", "record_ids": ("demo-a",), "source": "record_registry", **changes}
    )


def task(task_id="root", **changes):
    values = {
        "root_task_id": "root", "task_id": task_id,
        "parent_task_id": None if task_id == "root" else "root",
        "agent_role": "coordinator", "objective": "Summarize the requested EEG evidence.",
        "scope": scope(), "allowed_capabilities": ("read_protocol",),
        "budget": Budget(max_tool_calls=8, max_model_calls=6, max_attempts=2, max_tokens=1000),
        "completion_criteria": CompletionCriteria(),
        "trace_id": "trace1", "operation_id": f"op-{task_id}",
    }
    return TaskEnvelope(**{**values, **changes})


def plan():
    return (
        task(),
        task("context", agent_role="case_context", allowed_capabilities=(),
             input_refs=(InputRef(kind="provided", ref_id="brief"),)),
        task("process", agent_role="data_processing",
             allowed_capabilities=("inspect_recording", "measure_rms"),
             input_refs=(InputRef(kind="record", ref_id="demo-a"),)),
        task("analysis", agent_role="recognition_analysis", allowed_capabilities=(),
             depends_on=("process",),
             input_refs=(InputRef(kind="artifact", ref_id="rms1"),
                         InputRef(kind="evidence", ref_id="measurement1")),
             completion_criteria=CompletionCriteria(
                 required_artifact_types=("rms",), required_evidence_types=("measurement",),
                 minimum_evidence=1, requires_numeric_evidence=True)),
    )


def artifact(**changes):
    values = {
        "artifact_id": "rms1", "scope": scope(), "source_task_id": "process",
        "source_record_ids": ("demo-a",), "data_type": "rms", "created_at": NOW,
        "checksum_sha256": "a" * 64, "tool_version": "synth-v1",
        "window": TimeWindow(start_s=0.0, end_s=20.0),
        "channels": ("FP1-F7",), "sampling_hz": 64.0, "unit": "uV",
        "processing_steps": ("RMS of selected window",),
    }
    return ArtifactRef(**{**values, **changes})


def measurement(**changes):
    values = {
        "evidence_id": "measurement1", "scope": scope(), "source_task_id": "process",
        "source_ref": InputRef(kind="artifact", ref_id="rms1"),
        "kind": "measurement", "created_at": NOW, "values": {"FP1-F7": 8.4853},
    }
    return EvidenceRef(**{**values, **changes})


def validator(**changes):
    values = {
        "trusted_scope": scope(), "granted_capabilities": KNOWN_CAPABILITIES,
        "artifacts": (artifact(),), "evidence": (measurement(),),
        "sources": (SourceRef(kind="provided", ref_id="brief", scope=scope()),),
    }
    return ContractValidator(**{**values, **changes})


def result(**changes):
    values = {
        "task_id": "analysis", "attempt_id": "attempt1", "result_status": "completed",
        "summary": "RMS was measured; no emotion model was executed.",
        "artifact_refs": ("rms1",), "evidence_refs": ("measurement1",),
        "usage": Usage(), "controller_source": ControllerSource(kind="scripted"),
    }
    return TaskResult(**{**values, **changes})


class ContractTest(unittest.TestCase):
    def rejected(self, code, action):
        with self.assertRaises(ContractViolation) as raised:
            action()
        self.assertEqual(raised.exception.code, code)

    def test_valid_plan_dispatch_and_evidence_backed_result(self):
        tasks = plan()
        check = validator()
        check.validate_plan(tasks)
        check.validate_dispatch(tasks[1], tasks=tasks, dependency_states={}, now=NOW)
        check.validate_dispatch(
            tasks[3], tasks=tasks, dependency_states={"process": "succeeded"}, now=NOW,
        )
        self.assertEqual(check.validate_result(tasks[3], result(), now=NOW), "succeeded")
        self.assertIsNone(tasks[0].scope.subject_id)

    def test_json_can_cross_future_controller_boundary(self):
        original = plan()[3]
        parsed = TaskEnvelope.model_validate_json(original.model_dump_json())
        self.assertEqual(parsed, original)
        with self.assertRaises(ValidationError):
            TaskEnvelope.model_validate({**original.model_dump(), "agent_role": "emotion_agent"})
        with self.assertRaises(ValidationError):
            TaskEnvelope.model_validate({**original.model_dump(), "allowed_capabilities": ("shell",)})

    def test_strict_fields_and_timezone_prevent_ambiguous_inputs(self):
        with self.assertRaises(ValidationError):
            Budget(max_tool_calls="8", max_model_calls=2)
        with self.assertRaises(ValidationError):
            task(extra_permission=True)
        with self.assertRaises(ValidationError):
            Budget(max_tool_calls=1, max_model_calls=1, deadline_at=datetime(2026, 12, 2))
        with self.assertRaises(ValidationError):
            scope(record_ids=("demo-a", "demo-a"))

    def test_role_and_entry_grants_are_both_required(self):
        root, _, processing, _ = plan()
        bad_role = revise(processing, agent_role="case_context")
        self.rejected("permission", lambda: validator().validate_plan((root, bad_role)))
        limited = validator(granted_capabilities={"read_protocol", "inspect_recording"})
        self.rejected("permission", lambda: limited.validate_plan((root, processing)))

    def test_emotion_and_identity_are_known_but_not_available(self):
        for capability in ("emotion_classification", "subject_verification"):
            with self.subTest(capability=capability):
                request = task("recognize", agent_role="recognition_analysis",
                               allowed_capabilities=(capability,))
                self.rejected(
                    "unavailable_capability",
                    lambda: validator().validate_plan((task(), request)),
                )
        self.assertNotIn("emotion_classification", DEFAULT_AVAILABLE_CAPABILITIES)

    def test_service_configuration_rejects_unknown_capabilities(self):
        self.rejected("capability", lambda: validator(granted_capabilities={"read_secret"}))

    def test_scope_cannot_expand_or_invent_a_subject(self):
        mutations = (
            {"project_id": "other"}, {"record_ids": ("unregistered",)},
            {"subject_id": "guessed-person"}, {"session_id": "guessed-session"},
            {"source": "model_claim"},
        )
        for changes in mutations:
            with self.subTest(changes=changes):
                child = task("child", scope=scope(**changes))
                self.rejected("scope", lambda: validator().validate_plan((task(), child)))

    def test_narrower_child_records_are_allowed(self):
        broad = scope(record_ids=("demo-a", "demo-b"))
        check = validator(trusted_scope=broad)
        check.validate_plan((task(scope=broad), task("child", scope=scope())))

    def test_missing_duplicate_and_wrong_root_are_rejected(self):
        root, context, processing, analysis = plan()
        cases = (
            (context,), (root, root),
            (root, revise(context, root_task_id="other")),
            (root, revise(context, trace_id="other")),
            (root, revise(context, operation_id=root.operation_id)),
            (root, revise(context, parent_task_id="missing")),
            (root, revise(context, depends_on=("missing",))),
        )
        for tasks in cases:
            with self.subTest(ids=[item.task_id for item in tasks]):
                with self.assertRaises(ContractViolation):
                    validator().validate_plan(tasks)
        with self.assertRaises(ValidationError):
            revise(context, depends_on=("context",))
        with self.assertRaises(ValidationError):
            revise(root, agent_role="case_context")

    def test_dependency_cycle_is_rejected(self):
        root, context, processing, _ = plan()
        tasks = (root, revise(context, depends_on=("process",)),
                 revise(processing, depends_on=("context",)))
        self.rejected("dependency", lambda: validator().validate_plan(tasks))

    def test_parent_child_completion_dependencies_cannot_deadlock_dispatch(self):
        root, _, processing, _ = plan()
        self.rejected("dependency", lambda: validator().validate_plan(
            (revise(root, depends_on=("process",)), processing),
        ))
        self.rejected("dependency", lambda: validator().validate_plan(
            (root, revise(processing, depends_on=("root",))),
        ))

    def test_parent_cycle_and_missing_ancestor_are_rejected_cleanly(self):
        first = task("first", parent_task_id="second")
        second = task("second", parent_task_id="first")
        self.rejected("dependency", lambda: validator().validate_plan((task(), first, second)))
        missing = revise(second, parent_task_id="missing")
        self.rejected("dependency", lambda: validator().validate_plan((task(), first, missing)))

    def test_child_budget_cannot_exceed_parent(self):
        for changes in (
            {"max_tool_calls": 9}, {"max_model_calls": 7}, {"max_attempts": 3},
            {"max_tokens": None}, {"max_tokens": 1001},
        ):
            with self.subTest(changes=changes):
                child = task("child", budget=revise(task().budget, **changes))
                self.rejected("budget", lambda: validator().validate_plan((task(), child)))
        root = task(budget=revise(task().budget, deadline_at=NOW))
        self.rejected("budget", lambda: validator().validate_plan((root, task("child"))))

    def test_dispatch_waits_for_completed_dependencies(self):
        tasks = plan()
        for state in (None, "running", "failed", "waiting_input"):
            with self.subTest(state=state):
                states = {} if state is None else {"process": state}
                self.rejected("dependency", lambda: validator().validate_dispatch(
                    tasks[3], tasks=tasks, dependency_states=states, now=NOW,
                ))

    def test_artifact_producer_must_be_a_completed_dependency(self):
        tasks = plan()
        changed = revise(tasks[3], depends_on=())
        self.rejected("dependency", lambda: validator().validate_dispatch(
            changed, tasks=(*tasks[:3], changed),
            dependency_states={"process": "succeeded"}, now=NOW,
        ))

    def test_dispatch_checks_registered_task_and_deadline(self):
        tasks = plan()
        changed = revise(tasks[2], objective="Another task")
        self.rejected("dependency", lambda: validator().validate_dispatch(
            changed, tasks=tasks, dependency_states={}, now=NOW,
        ))
        expired = revise(tasks[2], budget=revise(tasks[2].budget, deadline_at=NOW))
        self.rejected("budget", lambda: validator().validate_dispatch(
            expired, tasks=(tasks[0], expired), dependency_states={}, now=NOW,
        ))

    def test_unregistered_or_cross_project_artifact_is_rejected(self):
        tasks = plan()
        unknown = revise(tasks[3], input_refs=(InputRef(kind="artifact", ref_id="invented"),))
        self.rejected("reference", lambda: validator().validate_dispatch(
            unknown, tasks=(*tasks[:3], unknown), dependency_states={"process": "succeeded"},
            now=NOW,
        ))
        cross_project = validator(artifacts=(artifact(scope=scope(project_id="other")),))
        self.rejected("scope", lambda: cross_project.validate_result(tasks[3], result(), now=NOW))

    def test_revoked_expired_and_wrong_kind_sources_are_rejected(self):
        for source in (
            SourceRef(kind="provided", ref_id="brief", scope=scope(), status="revoked"),
            SourceRef(kind="provided", ref_id="brief", scope=scope(), valid_until=NOW),
            SourceRef(kind="memory", ref_id="brief", scope=scope()),
        ):
            with self.subTest(source=source):
                self.rejected("reference", lambda: validator(sources=(source,)).validate_dispatch(
                    plan()[1], tasks=plan(), dependency_states={}, now=NOW,
                ))

    def test_unknown_record_is_not_accepted_from_reference_text(self):
        tasks = plan()
        changed = revise(tasks[2], input_refs=(InputRef(kind="record", ref_id="unknown"),))
        self.rejected("reference", lambda: validator().validate_dispatch(
            changed, tasks=(*tasks[:2], changed, tasks[3]), dependency_states={}, now=NOW,
        ))

    def test_summary_alone_cannot_complete_numeric_analysis(self):
        self.rejected("completion", lambda: validator().validate_result(
            plan()[3], result(artifact_refs=(), evidence_refs=()), now=NOW,
        ))
        self.rejected("completion", lambda: validator().validate_result(
            plan()[3], result(evidence_refs=()), now=NOW,
        ))

    def test_rms_call_requires_measurement_even_if_criteria_are_weak(self):
        processing = plan()[2]
        attempted = result(task_id="process", artifact_refs=(), evidence_refs=(),
                           usage=Usage(tool_calls=1, capability_calls=("measure_rms",)))
        self.rejected("completion", lambda: validator().validate_result(
            processing, attempted, now=NOW,
        ))

    def test_fabricated_evidence_id_is_not_a_source(self):
        self.rejected("reference", lambda: validator().validate_result(
            plan()[3], result(evidence_refs=("invented",)), now=NOW,
        ))

    def test_evidence_cannot_relabel_an_artifact_scope_or_producer(self):
        broad = scope(record_ids=("demo-a", "demo-b"))
        broad_task = revise(plan()[3], scope=broad)
        wrong_scope_artifact = artifact(
            scope=scope(record_ids=("demo-b",)), source_record_ids=("demo-b",),
        )
        check = validator(trusted_scope=broad, artifacts=(wrong_scope_artifact,))
        self.rejected("scope", lambda: check.validate_result(broad_task, result(), now=NOW))
        check = validator(evidence=(measurement(source_task_id="other"),))
        self.rejected("reference", lambda: check.validate_result(plan()[3], result(), now=NOW))

    def test_needs_input_and_failure_do_not_need_success_evidence(self):
        missing = result(result_status="needs_input", artifact_refs=(), evidence_refs=(),
                         missing_information=("Usable EEG is required.",))
        self.assertEqual(
            validator().validate_result(plan()[3], missing, now=NOW), "waiting_input",
        )
        failure = result(
            result_status="failed", artifact_refs=(), evidence_refs=(),
            error=TaskError(category="timeout", source="worker", message="Timed out",
                            retryable=True),
        )
        self.assertEqual(validator().validate_result(plan()[3], failure, now=NOW), "failed")

    def test_contradictory_outcome_shapes_are_rejected(self):
        for changes in (
            {"missing_information": ("Missing data",)},
            {"error": TaskError(category="tool_failure", message="Failed", source="worker")},
            {"result_status": "needs_input"},
            {"result_status": "failed"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                result(**changes)

    def test_result_task_permission_and_budget_are_checked(self):
        current = plan()[2]
        self.rejected("result", lambda: validator().validate_result(current, result(), now=NOW))
        ungranted = result(
            task_id="process", usage=Usage(tool_calls=1, capability_calls=("read_experience",)),
        )
        self.rejected("permission", lambda: validator().validate_result(current, ungranted, now=NOW))
        small = revise(current, budget=Budget(
            max_tool_calls=0, max_model_calls=0, max_attempts=1, max_tokens=0,
        ))
        overages = (
            {"usage": Usage(tool_calls=1, capability_calls=("measure_rms",))},
            {"attempt_number": 2},
            {"usage": Usage(model_calls=1, input_tokens=1),
             "controller_source": ControllerSource(kind="model", provider="fixture", model_id="fake")},
        )
        for changes in overages:
            with self.subTest(changes=changes):
                self.rejected("budget", lambda: validator().validate_result(
                    small, result(task_id="process", **changes), now=NOW,
                ))

    def test_controller_attribution_and_usage_are_explicit(self):
        with self.assertRaises(ValidationError):
            ControllerSource(kind="model")
        with self.assertRaises(ValidationError):
            ControllerSource(kind="scripted", model_id="claimed")
        with self.assertRaises(ValidationError):
            result(usage=Usage(model_calls=1))
        with self.assertRaises(ValidationError):
            result(controller_source=ControllerSource(kind="model", provider="fixture", model_id="fake"))
        with self.assertRaises(ValidationError):
            Usage(tool_calls=2, capability_calls=("measure_rms",))
        # Metadata validation only, not evidence of a real model invocation.
        claimed_model = result(
            usage=Usage(model_calls=1, input_tokens=20, output_tokens=10),
            controller_source=ControllerSource(kind="model", provider="fixture", model_id="fake"),
        )
        self.assertEqual(
            validator().validate_result(plan()[3], claimed_model, now=NOW), "succeeded",
        )

    def test_protocol_candidate_remains_proposed_and_requires_approval(self):
        candidate = MemoryCandidate(
            candidate_id="candidate1", scope=scope(), memory_type="protocol",
            content="Use a reviewed window.", evidence_refs=("measurement1",),
        )
        checked = result(memory_candidates=(candidate,))
        self.assertEqual(validator().validate_result(plan()[3], checked, now=NOW), "succeeded")
        self.assertEqual(candidate.status, "proposed")
        self.assertTrue(candidate.requires_approval)
        with self.assertRaises(ValidationError):
            revise(candidate, status="approved")
        with self.assertRaises(ValidationError):
            revise(candidate, requires_approval=False)

    def test_candidate_requires_returned_evidence_and_compatible_scope(self):
        candidate = MemoryCandidate(
            candidate_id="candidate1", scope=scope(), memory_type="event",
            content="Measured EEG window.", evidence_refs=("missing",),
        )
        self.rejected("reference", lambda: validator().validate_result(
            plan()[3], result(memory_candidates=(candidate,)), now=NOW,
        ))
        with self.assertRaises(ValidationError):
            result(result_status="needs_input", missing_information=("More data",),
                   memory_candidates=(candidate,))
        broad = scope(record_ids=("demo-a", "demo-b"))
        wrong_record = revise(candidate, scope=scope(record_ids=("demo-b",)),
                              evidence_refs=("measurement1",))
        self.rejected("scope", lambda: validator(trusted_scope=broad).validate_result(
            revise(plan()[3], scope=broad), result(memory_candidates=(wrong_record,)), now=NOW,
        ))

    def test_measurements_require_lineage_and_finite_values(self):
        with self.assertRaises(ValidationError):
            artifact(unit=None)
        with self.assertRaises(ValidationError):
            artifact(source_record_ids=("other",))
        with self.assertRaises(ValidationError):
            TimeWindow(start_s=20.0, end_s=10.0)
        with self.assertRaises(ValidationError):
            measurement(values={"FP1-F7": float("nan")})
        with self.assertRaises(ValidationError):
            measurement(values={}, excerpt="A number was probably measured.")
        with self.assertRaises(ValidationError):
            MemoryCandidate(candidate_id="c", scope=scope(), memory_type="event",
                            content="event", evidence_refs=("measurement1",),
                            valid_from=NOW, valid_until=NOW - timedelta(seconds=1))

    def test_state_transitions_preserve_terminal_and_waiting_states(self):
        self.assertEqual(validate_transition("running", "waiting_input"), "waiting_input")
        self.assertEqual(validate_transition("waiting_input", "ready"), "ready")
        self.assertEqual(validate_transition("succeeded", "succeeded"), "succeeded")
        for current, target in (
            ("planned", "succeeded"), ("succeeded", "running"),
            ("failed", "ready"), ("unknown", "ready"),
        ):
            with self.subTest(current=current, target=target):
                self.rejected("state", lambda: validate_transition(current, target))


if __name__ == "__main__":
    unittest.main()
