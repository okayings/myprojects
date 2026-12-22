from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Lock
import unittest

from eeg_memory.agents import Action, CONTROLLERS, DataProcessingAgent
from eeg_memory.delegation_store import RunBusy, fingerprint
from eeg_memory.memory import RevisionConflict
from eeg_memory.orchestrator import DelegationRequest, open_runtime
from eeg_memory.signals import SignalTools


ROOT = Path(__file__).resolve().parents[1]


class Crash(BaseException):
    pass


def request(**changes):
    return DelegationRequest(**{
        "project": "p", "thread": "t", "record": "demo-a", **changes,
    })


def crash_at(point, capability=None, task_id=None):
    def hook(actual, detail):
        if actual == point and (
            capability is None or detail.get("capability") == capability
        ) and (task_id is None or detail.get("task_id") == task_id):
            raise Crash(actual)
    return hook


class CountingSignals(SignalTools):
    def __init__(self, fail_once=False):
        super().__init__()
        self.lock = Lock()
        self.inspections = 0
        self.measurements = 0
        self.fail_once = fail_once

    def inspect(self, record):
        with self.lock:
            self.inspections += 1
        return super().inspect(record)

    def measure(self, *args):
        with self.lock:
            self.measurements += 1
            fail = self.fail_once and self.measurements == 1
        if fail:
            raise TimeoutError("Injected numeric worker timeout.")
        return super().measure(*args)


class DelegationTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.directory = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_four_roles_have_separate_tasks_context_and_checkpoints(self):
        with open_runtime(self.directory) as runtime:
            output = runtime.run(request(case_note="Self-reported fatigue."))
            self.assertEqual(output["status"], "succeeded")
            self.assertEqual(output["tool_calls"], 4)
            self.assertEqual(output["model_calls"], 0)
            self.assertEqual({row["task_id"] for row in output["tasks"]},
                             {"root", "case", "data", "analysis"})
            bindings = {event["task_id"]: event["detail"]["keys"] for event in output["events"]
                        if event["kind"] == "context_bound"}
            self.assertIn("case_note", bindings["case"])
            self.assertNotIn("case_note", bindings["data"])
            self.assertNotIn("case_note", bindings["analysis"])
            namespaces = [event["detail"]["namespace"] for event in output["events"]
                          if event["kind"] == "attempt_started"]
            self.assertEqual(len(set(namespaces)), 3)
            for namespace in namespaces:
                self.assertIsNotNone(runtime.child_graphs["data_processing"].checkpointer.get_tuple(
                    {"configurable": {"thread_id": namespace}},
                ))
            self.assertTrue(all(row["result"]["controller_source"]["kind"] == "scripted"
                                for row in output["tasks"]))
            artifacts = output["artifacts"]
            self.assertEqual(artifacts["rms"]["metadata"]["checksum_sha256"],
                             fingerprint(artifacts["rms"]["content"]))
            self.assertEqual(set(artifacts["rms"]["content"]), {"FP1-F7", "F7-T3"})
            self.assertIn("RMS", output["conclusion"])

    def test_quality_mode_skips_unneeded_roles_and_does_not_measure(self):
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals) as runtime:
            output = runtime.run(request(mode="quality", case_note="Unneeded context"))
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual([row["task_id"] for row in output["tasks"]], ["root", "data"])
        self.assertEqual(signals.measurements, 0)
        self.assertEqual(output["analysis_type"], "metadata_check")
        self.assertNotIn("rms", output["artifacts"])

    def test_same_request_is_idempotent_and_different_input_conflicts(self):
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals) as runtime:
            first = runtime.run(request())
            second = runtime.run(request())
            self.assertEqual(first, second)
            self.assertEqual(signals.measurements, 1)
            with self.assertRaises(RevisionConflict):
                runtime.run(request(window_s=20))

    def test_unknown_record_cannot_become_a_trusted_scope(self):
        with open_runtime(self.directory) as runtime:
            with self.assertRaises(ValueError):
                runtime.run(request(record="invented"))
            with self.assertRaises(KeyError):
                runtime.store.run("p", "t")

    def test_emotion_and_identity_remain_explicitly_unavailable(self):
        with open_runtime(self.directory) as runtime:
            for mode in ("emotion", "identity"):
                output = runtime.run(request(mode=mode, thread=mode))
                self.assertEqual(output["status"], "waiting_input")
                self.assertEqual(output["tool_calls"], 0)
                self.assertIsNone(output["analysis_type"])
                self.assertEqual(output["capabilities_missing"], [mode])
                self.assertEqual(output["artifacts"], {})

    def test_out_of_range_window_returns_missing_input(self):
        with open_runtime(self.directory) as runtime:
            output = runtime.run(request(start_s=119, window_s=20))
        self.assertEqual(output["status"], "waiting_input")
        self.assertIn("time window", output["result"]["missing_information"][0])
        self.assertNotIn("rms", output["artifacts"])

    def test_approval_restart_recall_isolation_and_explicit_override(self):
        with open_runtime(self.directory) as runtime:
            pending = runtime.run(request(window_s=20, remember=True))
            self.assertEqual(pending["status"], "pending_review")
            self.assertIsNone(runtime.memory.head("p", pending["review"]["scope"]))
        with open_runtime(self.directory) as runtime:
            finished = runtime.resume("p", "t", approve=True)
            self.assertEqual(finished["write"]["status"], "saved")
            reused = runtime.run(request(thread="reuse", record="demo-a2"))
            self.assertEqual(reused["window"]["window_s"], 20)
            self.assertEqual(reused["window"]["window_source"], "memory")
            override = runtime.run(request(thread="override", window_s=5))
            self.assertEqual(override["window"]["window_s"], 5)
            self.assertEqual(override["window"]["window_source"], "request")
            other = runtime.run(request(thread="other", record="demo-b"))
            self.assertEqual(other["window"]["window_s"], 10)
            self.assertEqual(other["window"]["window_source"], "default")
            separate = runtime.run(request(project="q", thread="reuse"))
            self.assertEqual(separate["window"]["window_s"], 10)

    def test_declined_approval_does_not_write(self):
        with open_runtime(self.directory) as runtime:
            pending = runtime.run(request(window_s=20, remember=True))
            report = runtime.resume("p", "t", approve=False)
            self.assertEqual(report["write"]["status"], "declined")
            self.assertIsNone(runtime.memory.head("p", pending["review"]["scope"]))

    def test_stale_approval_cannot_overwrite_current_revision(self):
        with open_runtime(self.directory) as runtime:
            first = runtime.run(request(window_s=20, remember=True))
            runtime.run(request(thread="other", window_s=30, remember=True))
            runtime.resume("p", "t", approve=True)
            conflict = runtime.resume("p", "other", approve=True)
            self.assertEqual(conflict["write"]["status"], "conflict")
            self.assertEqual(runtime.memory.head("p", first["review"]["scope"]).window_s, 20)

    def test_crash_after_commit_replays_same_memory_operation(self):
        with open_runtime(self.directory, fault=crash_at("after_memory_commit")) as runtime:
            pending = runtime.run(request(window_s=20, remember=True))
            with self.assertRaises(Crash):
                runtime.resume("p", "t", approve=True)
        with open_runtime(self.directory) as runtime:
            recovered = runtime.resume("p", "t")
            self.assertEqual(recovered["write"]["status"], "saved")
            self.assertEqual(runtime.memory.head("p", pending["review"]["scope"]).revision, 1)
            self.assertEqual(recovered["tool_calls"], 4)

    def test_timeout_retries_preserve_actual_cumulative_usage(self):
        signals = CountingSignals(fail_once=True)
        with open_runtime(self.directory, signals=signals) as runtime:
            output = runtime.run(request())
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(signals.measurements, 2)
        self.assertEqual(signals.inspections, 1)
        self.assertEqual(output["tool_calls"], 5)
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertEqual(data["attempts"], 2)
        self.assertEqual(sum(row["state"] == "failed" for row in output["calls"]), 1)

    def test_finished_tools_are_reused_after_task_completion_crash(self):
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals,
                          fault=crash_at("before_task_finish", task_id="data")) as runtime:
            with self.assertRaises(Crash):
                runtime.run(request(case_note="Supplied once"))
        with open_runtime(self.directory, signals=signals) as runtime:
            output = runtime.resume("p", "t")
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(signals.measurements, 1)
        self.assertEqual(output["tool_calls"], 4)
        self.assertEqual(next(row for row in output["tasks"] if row["task_id"] == "case")["attempts"], 1)

    def test_root_registration_transition_can_recover_before_dispatch(self):
        with open_runtime(self.directory, fault=crash_at("after_root_ready")) as runtime:
            with self.assertRaises(Crash):
                runtime.run(request())
        with open_runtime(self.directory) as runtime:
            output = runtime.resume("p", "t")
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(output["tool_calls"], 4)

    def test_crash_between_artifact_registration_and_call_commit_recomputes_read_only_tool(self):
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals,
                          fault=crash_at("after_artifact", capability="measure_rms")) as runtime:
            with self.assertRaises(Crash):
                runtime.run(request())
        with open_runtime(self.directory, signals=signals) as runtime:
            output = runtime.resume("p", "t")
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(signals.measurements, 2)
        self.assertEqual(output["tool_calls"], 5)
        self.assertEqual(len(output["artifacts"]), 3)

    def test_restart_cannot_reset_budget(self):
        with open_runtime(self.directory, fault=crash_at("after_reserve", capability="measure_rms")) as runtime:
            with self.assertRaises(Crash):
                runtime.run(request(max_tool_calls=3))
        with open_runtime(self.directory) as runtime:
            output = runtime.resume("p", "t")
        self.assertEqual(output["status"], "failed")
        self.assertEqual(output["tool_calls"], 3)
        self.assertNotIn("rms", output["artifacts"])
        self.assertTrue(any(row["state"] == "abandoned" for row in output["calls"]))

    def test_zero_budget_blocks_calls_before_side_effect(self):
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals) as runtime:
            output = runtime.run(request(max_tool_calls=0))
        self.assertEqual(output["status"], "failed")
        self.assertEqual(signals.inspections, 0)
        self.assertEqual(output["tool_calls"], 0)

    def test_changed_protocol_is_not_silently_reused_after_recovery(self):
        with open_runtime(self.directory, fault=crash_at("after_tool", capability="measure_rms")) as runtime:
            with self.assertRaises(Crash):
                runtime.run(request())
            runtime.memory.write("p", "amplitude/synth-v1/demo-bipolar/64Hz", 20, 0, "new-protocol")
        with open_runtime(self.directory) as runtime:
            output = runtime.resume("p", "t")
        self.assertEqual(output["status"], "failed")
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertIn("Protocol changed", data["result"]["summary"])

    def test_role_and_record_permission_checks_precede_execution(self):
        class Rogue:
            def decide(self, state):
                return Action(kind="tool", reason="Invalid cross-record action",
                              capability="measure_rms",
                              arguments={"record": "demo-b", "start_s": 0, "end_s": 10})
        controllers = {**CONTROLLERS, "data_processing": Rogue}
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals, controllers=controllers) as runtime:
            output = runtime.run(request())
        self.assertEqual(output["status"], "failed")
        self.assertEqual(output["tool_calls"], 0)
        self.assertEqual(signals.measurements, 0)

    def test_measurement_policy_rejects_controller_window_override(self):
        class DifferentWindow(DataProcessingAgent):
            def decide(self, state):
                action = super().decide(state)
                if action.capability == "measure_rms":
                    return Action(
                        kind="tool", capability="measure_rms", reason="Choose another legal window.",
                        arguments={**action.arguments, "start_s": 11, "end_s": 21},
                    )
                return action
        signals = CountingSignals()
        with open_runtime(self.directory, signals=signals,
                          controllers={**CONTROLLERS, "data_processing": DifferentWindow}) as runtime:
            output = runtime.run(request(start_s=10, window_s=20))
        self.assertEqual(output["status"], "failed")
        self.assertEqual(signals.measurements, 0)
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertEqual(data["result"]["error"]["category"], "contract")

    def test_measurement_policy_rechecks_protocol_before_first_measurement(self):
        signals = CountingSignals()
        runtime_ref = {}
        def revise_after_read(point, detail):
            if point == "after_tool" and detail.get("capability") == "read_protocol":
                runtime_ref["runtime"].memory.write(
                    "p", "amplitude/synth-v1/demo-bipolar/64Hz", 25, 0, "updated-before-measurement",
                )
        with open_runtime(self.directory, signals=signals, fault=revise_after_read) as runtime:
            runtime_ref["runtime"] = runtime
            output = runtime.run(request())
        self.assertEqual(output["status"], "failed")
        self.assertEqual(signals.measurements, 0)
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertIn("Protocol changed", data["result"]["summary"])

    def test_false_completion_does_not_satisfy_numeric_contract(self):
        class FalseCompletion:
            def decide(self, state):
                return Action(kind="complete", reason="No tools executed", summary="Finished.")
        with open_runtime(self.directory, controllers={**CONTROLLERS, "data_processing": FalseCompletion}) as runtime:
            output = runtime.run(request())
        self.assertEqual(output["status"], "failed")
        self.assertNotIn("rms", output["artifacts"])

    def test_malformed_tool_arguments_are_contract_errors_before_execution(self):
        class Malformed:
            def decide(self, state):
                return Action(kind="tool", reason="Invalid numeric type",
                              capability="measure_rms",
                              arguments={"record": "demo-a", "start_s": "zero", "end_s": 10})
        with open_runtime(self.directory, controllers={**CONTROLLERS, "data_processing": Malformed}) as runtime:
            output = runtime.run(request())
        self.assertEqual(output["status"], "failed")
        self.assertEqual(output["tool_calls"], 0)
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertEqual(data["result"]["error"]["category"], "contract")

    def test_empty_timeout_messages_still_produce_structured_failure(self):
        class EmptyTimeout(SignalTools):
            def measure(self, *args):
                raise TimeoutError()
        with open_runtime(self.directory, signals=EmptyTimeout()) as runtime:
            output = runtime.run(request())
        self.assertEqual(output["status"], "failed")
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertEqual(data["attempts"], 2)
        self.assertEqual(data["result"]["error"]["message"], "TimeoutError")

    def test_independent_children_really_overlap_with_bounded_parallelism(self):
        barrier = Barrier(2, timeout=5)
        def overlap(point, detail):
            if point == "child_start" and detail["task_id"] in {"case", "data"}:
                barrier.wait()
        with open_runtime(self.directory, fault=overlap) as runtime:
            output = runtime.run(request(case_note="Parallel context"))
        self.assertEqual(output["status"], "succeeded")

    def test_two_records_keep_artifacts_and_context_separate(self):
        with open_runtime(self.directory) as runtime:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futures = [
                    pool.submit(runtime.run, request(thread="a", record="demo-a", case_note="A")),
                    pool.submit(runtime.run, request(thread="b", record="demo-b", case_note="B")),
                ]
                outputs = [future.result(timeout=15) for future in futures]
            for output, record in zip(outputs, ("demo-a", "demo-b")):
                self.assertEqual(output["status"], "succeeded")
                self.assertEqual(output["artifacts"]["rms"]["metadata"]["source_record_ids"], [record])
                self.assertEqual(len([row for row in output["events"] if row["kind"] == "run_created"]), 1)

    def test_same_run_os_lease_rejects_duplicate_workers(self):
        with open_runtime(self.directory) as first, open_runtime(self.directory) as second:
            with first.store.lease("p", "t"):
                with self.assertRaises(RunBusy):
                    second.run(request())
            self.assertEqual(second.run(request())["status"], "succeeded")

    def test_real_process_death_and_new_process_resume(self):
        code = """
import os, sys
from pathlib import Path
from eeg_memory.orchestrator import DelegationRequest, open_runtime
def fault(point, detail):
    if point == 'after_tool' and detail.get('capability') == 'measure_rms':
        os._exit(73)
with open_runtime(Path(sys.argv[1]), fault=fault) as runtime:
    runtime.run(DelegationRequest(project='p', thread='t', record='demo-a'))
"""
        crashed = subprocess.run([sys.executable, "-c", code, str(self.directory)],
                                 cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(crashed.returncode, 73, crashed.stderr)
        resumed = subprocess.run(
            [sys.executable, "-m", "eeg_memory", "--db-dir", str(self.directory),
             "delegate-resume", "p", "t"], cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        output = json.loads(resumed.stdout)
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(output["tool_calls"], 4)
        data = next(row for row in output["tasks"] if row["task_id"] == "data")
        self.assertEqual(data["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
