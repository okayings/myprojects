from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from pydantic import ValidationError

from eeg_memory.agents import DataProcessingAgent
from eeg_memory.contracts import ControllerSource, TaskResult, Usage
from eeg_memory.memory import RevisionConflict
from eeg_memory.model_client import DeepSeekClient, DeepSeekConfig, ModelServiceError, NoRedirect
from eeg_memory.model_runtime import ModelRequest, WindowRequest, open_model_runtime
from test_delegation import Crash, CountingSignals, crash_at


class FixtureClient(DeepSeekClient):
    """Explicitly offline protocol fixture, never evidence of real model inference."""
    def __init__(self, behavior=None):
        super().__init__(DeepSeekConfig(api_key="fixture-secret-not-live"))
        self.behavior = behavior
        self.calls = []
        self.lock = Lock()

    def complete(self, messages):
        context = json.loads(messages[-1]["content"])["context"]
        with self.lock:
            self.calls.append(context)
            number = len(self.calls)
        if self.behavior:
            override = self.behavior(context, number)
            if override is not None:
                return self.redact(override)
        role = context.get("role")
        if role is None:
            steps = []
            if context["case_note_available"]:
                steps.append({"task_id": "case", "role": "case_context", "objective": "Summarize note",
                              "window_index": None, "depends_on": []})
            for index, _ in enumerate(context["authorized_windows"]):
                steps.append({"task_id": f"data{index}", "role": "data_processing", "objective": "Measure window",
                              "window_index": index, "depends_on": []})
            if context["mode"] == "rms":
                steps.append({"task_id": "analysis", "role": "recognition_analysis",
                              "objective": "Summarize numeric evidence", "window_index": None,
                              "depends_on": [step["task_id"] for step in steps if step["role"] == "data_processing"]})
            content = {"steps": steps}
        elif role == "data_processing":
            state = {"context": context["inputs"], "observations": context["observations"]}
            content = DataProcessingAgent().decide(state).model_dump(mode="json")
        elif role == "case_context":
            content = {"kind": "complete", "reason": "Use the provided note only.",
                       "summary": context["inputs"]["case_note"]}
        else:
            observed = [item["output"] for item in context["observations"]
                        if item["capability"] == "feature_summary" and "summary" in item["output"]]
            content = ({"kind": "complete", "reason": "Numeric evidence is available.", "summary": observed[-1]["summary"]}
                       if observed else {"kind": "tool", "reason": "Summarize all registered windows.",
                                         "capability": "feature_summary",
                                         "arguments": {"artifact_ids": context["inputs"]["artifact_ids"]}})
        return {"id": f"fixture-{number}", "model": "offline-protocol-fixture", "finish_reason": "stop",
                "content": json.dumps(content), "usage": {"prompt_tokens": 100, "completion_tokens": 40}}


class ModelRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.directory = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def request(self, **changes):
        return ModelRequest(**{"project": "p", "thread": "t", "record": "demo-a", **changes})

    def test_offline_fixture_runs_four_roles_and_real_numeric_tools(self):
        client = FixtureClient()
        with open_model_runtime(self.directory, client=client) as runtime:
            output = runtime.run(self.request(case_note="Synthetic supplied note"))
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(output["model_calls"], 8)
        self.assertEqual(output["tool_calls"], 4)
        self.assertEqual({task["envelope"]["agent_role"] for task in output["tasks"]},
                         {"coordinator", "case_context", "data_processing", "recognition_analysis"})
        self.assertTrue(all(row["receipt"]["model"] == "offline-protocol-fixture"
                            for row in output["model_receipts"]))

    def test_same_role_two_windows_have_separate_artifacts(self):
        with open_model_runtime(self.directory, client=FixtureClient()) as runtime:
            output = runtime.run(self.request(
                windows=(WindowRequest(start_s=0, window_s=10), WindowRequest(start_s=20, window_s=5)),
                max_model_calls=16,
            ))
        self.assertEqual(output["status"], "succeeded")
        data = [row for row in output["tasks"] if row["envelope"]["agent_role"] == "data_processing"]
        self.assertEqual(len(data), 2)
        windows = [row["metadata"]["window"] for row in output["artifacts"].values()
                   if row["metadata"]["data_type"] == "rms"]
        self.assertCountEqual(windows, [{"start_s": 0.0, "end_s": 10.0}, {"start_s": 20.0, "end_s": 25.0}])
        summaries = [row["content"] for row in output["artifacts"].values()
                     if row["metadata"]["data_type"] == "feature_summary"]
        self.assertEqual(len(summaries[0]["windows"]), 2)

    def test_model_call_budget_is_persistent_and_not_ignored(self):
        client = FixtureClient()
        with open_model_runtime(self.directory, client=client) as runtime:
            output = runtime.run(self.request(max_model_calls=2))
            count = len(client.calls)
            again = runtime.run(self.request(max_model_calls=2))
        self.assertEqual(output["status"], "failed")
        self.assertEqual(count, 2)
        self.assertEqual(len(client.calls), count)
        self.assertEqual(again["model_calls"], 2)

    def test_cost_reservation_blocks_before_network(self):
        client = FixtureClient()
        with open_model_runtime(self.directory, client=client) as runtime:
            output = runtime.run(self.request(max_micro_usd=1))
        self.assertEqual(output["status"], "failed")
        self.assertEqual(len(client.calls), 0)

    def test_unknown_usage_is_none_and_reservation_is_kept(self):
        base = FixtureClient()
        original = base.complete
        def missing(messages):
            reply = original(messages)
            reply["usage"] = None
            return reply
        base.complete = missing
        with open_model_runtime(self.directory, client=base) as runtime:
            output = runtime.run(self.request())
        self.assertEqual(output["status"], "succeeded")
        self.assertIsNone(output["result"]["usage"]["input_tokens"])
        self.assertTrue(all(row["charged_micro_usd"] == row["reserved_micro_usd"] for row in output["model_receipts"]))

    def test_service_failure_is_structured_with_uncertain_consumption(self):
        class Unavailable(FixtureClient):
            def complete(self, messages):
                raise ModelServiceError("Service unavailable; usage uncertain.")
        with open_model_runtime(self.directory, client=Unavailable()) as runtime:
            output = runtime.run(self.request())
        self.assertEqual(output["status"], "failed")
        self.assertEqual(output["model_calls"], 1)
        self.assertEqual(output["model_receipts"][0]["state"], "unknown")
        self.assertIsNone(output["result"]["usage"]["input_tokens"])
        self.assertEqual(output["result"]["error"]["category"], "tool_failure")

    def test_malformed_json_counts_and_gets_bounded_correction(self):
        def malformed(context, count):
            return {"id": str(count), "model": "offline", "finish_reason": "stop",
                    "content": "not json", "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
        client = FixtureClient(malformed)
        with open_model_runtime(self.directory, client=client) as runtime:
            output = runtime.run(self.request())
        self.assertEqual(output["status"], "failed")
        self.assertEqual(output["model_calls"], 2)
        self.assertEqual(output["tool_calls"], 0)

    def test_unavailable_capability_does_not_call_model(self):
        client = FixtureClient()
        with open_model_runtime(self.directory, client=client) as runtime:
            output = runtime.run(self.request(mode="emotion"))
        self.assertEqual(output["status"], "waiting_input")
        self.assertEqual(len(client.calls), 0)

    def test_illegal_action_is_observed_and_corrected_without_tool_side_effect(self):
        sent = []
        def illegal(context, count):
            if context.get("role") == "data_processing" and not sent:
                sent.append(True)
                return {"id": str(count), "model": "offline", "finish_reason": "stop",
                        "content": json.dumps({"kind": "tool", "reason": "Invalid permission",
                                               "capability": "read_experience", "arguments": {}}),
                        "usage": {"prompt_tokens": 100, "completion_tokens": 40}}
        client = FixtureClient(illegal)
        with open_model_runtime(self.directory, client=client) as runtime:
            output = runtime.run(self.request(max_model_calls=12))
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(output["tool_calls"], 4)
        self.assertTrue(any("validation_error" in observation["output"]
                            for call in client.calls for observation in call.get("observations", [])))
        self.assertNotIn("read_experience", [row["capability"] for row in output["calls"]])

    def test_recovery_reuses_receipts_but_does_not_credit_new_calls(self):
        signals = CountingSignals()
        client = FixtureClient()
        with open_model_runtime(self.directory, client=client, signals=signals,
                                fault=crash_at("after_tool", capability="measure_rms")) as runtime:
            with self.assertRaises(Crash):
                runtime.run(self.request())
        with open_model_runtime(self.directory, client=client, signals=signals) as runtime:
            output = runtime.resume("p", "t")
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(signals.measurements, 1)
        data = next(row for row in output["tasks"] if row["task_id"] == "data0")
        self.assertEqual(data["result"]["usage"]["cached_model_calls"], 3)
        self.assertEqual(data["result"]["usage"]["model_calls"], 1)

    def test_model_wrong_window_is_observed_before_any_measurement_and_corrected(self):
        sent = []
        def wrong_window(context, count):
            observations = context.get("observations", [])
            if context.get("role") != "data_processing" or not any(
                item["capability"] == "read_protocol" for item in observations
            ):
                return None
            valid = any(item["capability"] == "measure_rms" and "rms_uv" in item["output"]
                        for item in observations)
            if valid:
                return None
            corrected = bool(sent)
            sent.append(True)
            return {"id": str(count), "model": "offline", "finish_reason": "stop",
                    "content": json.dumps({"kind": "tool", "reason": "Recheck requested window",
                                           "capability": "measure_rms", "arguments": {
                                               "record": "demo-a", "start_s": 0,
                                               "end_s": 20 if corrected else 10,
                                           }}),
                    "usage": {"prompt_tokens": 100, "completion_tokens": 40}}
        signals = CountingSignals()
        client = FixtureClient(wrong_window)
        with open_model_runtime(self.directory, client=client, signals=signals) as runtime:
            output = runtime.run(self.request(window_s=20, max_model_calls=12))
        self.assertEqual(output["status"], "succeeded")
        self.assertEqual(signals.measurements, 1)
        measurement = next(row for row in output["calls"] if row["capability"] == "measure_rms")
        self.assertEqual(json.loads(measurement["payload"])["end_s"], 20)
        self.assertTrue(any("authorized task window" in observation["output"].get("validation_error", "")
                            for call in client.calls for observation in call.get("observations", [])))

    def test_protocol_approval_remains_human_and_idempotent(self):
        with open_model_runtime(self.directory, client=FixtureClient()) as runtime:
            pending = runtime.run(self.request(window_s=20, remember=True))
            self.assertEqual(pending["status"], "pending_review")
            self.assertIsNone(runtime.memory.head("p", pending["review"]["scope"]))
            done = runtime.resume("p", "t", approve=True)
            self.assertEqual(done["write"]["status"], "saved")
            self.assertEqual(done["window"]["window_s"], 20)

    def test_configuration_cannot_change_silently_on_resume(self):
        client = FixtureClient()
        with open_model_runtime(self.directory, client=client) as runtime:
            runtime.run(self.request())
        client.config = replace(client.config, model="another-model")
        with open_model_runtime(self.directory, client=client) as runtime:
            with self.assertRaises(RevisionConflict):
                runtime.resume("p", "t")

    def test_model_result_can_cite_cached_decisions_and_unknown_tokens(self):
        result = TaskResult(
            task_id="task", attempt_id="attempt", result_status="completed",
            summary="Uses a registered cached decision.",
            usage=Usage(cached_model_calls=1, input_tokens=None, output_tokens=None),
            controller_source=ControllerSource(kind="model", provider="fixture", model_id="offline"),
        )
        self.assertEqual(result.usage.model_calls, 0)
        with self.assertRaises(ValidationError):
            Usage(model_calls=-1)


class TransportTest(unittest.TestCase):
    def test_config_secret_is_redacted_and_environment_has_precedence(self):
        with TemporaryDirectory() as temp:
            project = Path(temp)
            key = project / ".run/secrets/deepseek.key"
            key.parent.mkdir(parents=True)
            key.write_text("fixture-from-file", encoding="utf-8")
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "fixture-from-env"}, clear=False):
                config = DeepSeekConfig.load(project)
            self.assertEqual(config.api_key, "fixture-from-env")
            self.assertNotIn(config.api_key, repr(config))
            self.assertNotIn("api_key", config.public())

    def test_endpoint_limits_and_redirect_protection(self):
        for url in ("http://api.deepseek.com", "https://example.org",
                    "https://api.deepseek.com@evil.invalid", "https://api.deepseek.com/?key=secret"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                DeepSeekConfig(api_key="fixture", base_url=url)
        client = DeepSeekClient(DeepSeekConfig(api_key="fixture"))
        with self.assertRaises(ModelServiceError):
            client.body([{"role": "user", "content": "X" * 13000}])

    def test_http_error_and_redirect_close_response_streams(self):
        client = DeepSeekClient(DeepSeekConfig(api_key="fixture"))
        body = BytesIO(b"fixture error body")
        error = HTTPError(client.config.base_url, 401, "Unauthorized", {}, body)
        with patch.object(client.opener, "open", side_effect=error):
            with self.assertRaisesRegex(ModelServiceError, "HTTP 401"):
                client.complete([{"role": "user", "content": "Fixture"}])
        self.assertTrue(body.closed)

        redirect = BytesIO()
        with self.assertRaisesRegex(ModelServiceError, "redirect refused"):
            NoRedirect().redirect_request(None, redirect, 302, "Found", {}, "https://example.invalid")
        self.assertTrue(redirect.closed)

    def test_actual_http_transport_json_usage_redaction_and_http_failure(self):
        received = []
        secret = "fixture-secret-123456789"
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((body, self.headers.get("Authorization")))
                if len(received) == 2:
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(secret.encode())
                    return
                if len(received) == 3:
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:1/leak")
                    self.end_headers()
                    return
                response = {"id": "local-http", "model": "local-fixture",
                            "choices": [{"finish_reason": "stop", "message": {
                                "content": json.dumps({"summary": secret}), "reasoning_content": "discard me",
                            }}], "usage": {"prompt_tokens": 12, "completion_tokens": 8}}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(response).encode())
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = DeepSeekClient(DeepSeekConfig(
                api_key=secret, base_url=f"http://127.0.0.1:{server.server_port}", allow_local_test=True,
            ))
            reply = client.complete([{"role": "user", "content": "Return JSON."}])
            self.assertEqual(reply["usage"]["prompt_tokens"], 12)
            self.assertNotIn(secret, json.dumps(reply))
            self.assertNotIn("reasoning_content", json.dumps(reply))
            self.assertEqual(received[0][1], "Bearer " + secret)
            self.assertEqual(received[0][0]["thinking"], {"type": "disabled"})
            with self.assertRaises(ModelServiceError) as failure:
                client.complete([{"role": "user", "content": "Return JSON."}])
            self.assertNotIn(secret, str(failure.exception))
            with self.assertRaises(ModelServiceError):
                client.complete([{"role": "user", "content": "Return JSON."}])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
