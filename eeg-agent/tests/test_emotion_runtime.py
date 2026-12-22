"""Offline harness proofs; real frozen-model/API evidence is recorded separately."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from eeg_memory.asset_tools import AssetConfig
from eeg_memory.emotion_runtime import EmotionRequest, open_emotion_runtime
from eeg_memory.memory import RevisionConflict
from eeg_memory.model_client import DeepSeekClient, DeepSeekConfig
from test_delegation import Crash, crash_at


class OfflineEmotionClient(DeepSeekClient):
    def __init__(self, override=None):
        super().__init__(DeepSeekConfig(api_key="offline-only-credential"))
        self.calls = []
        self.override = override

    def complete(self, messages):
        ctx = json.loads(messages[-1]["content"])["context"]
        self.calls.append(ctx)
        answer = self.override(ctx, len(self.calls)) if self.override else None
        role = ctx.get("role")
        if answer is None and role is None:
            steps = [{"task_id": "data", "role": "data_processing", "objective": "Prepare input", "window_index": 0}]
            if ctx["case_note_available"]:
                steps.append({"task_id": "case", "role": "case_context", "objective": "Summarize supplied context"})
            steps.append({"task_id": "analysis", "role": "recognition_analysis", "objective": "Run fixed classifier",
                          "depends_on": [s["task_id"] for s in steps]})
            answer = {"steps": steps}
        elif answer is None:
            observations = ctx["observations"]
            outputs = {item["capability"]: item["output"] for item in observations}
            errors = [x["output"] for x in observations if "tool_error" in x["output"] or "validation_error" in x["output"]]
            if errors and not errors[-1].get("retryable"):
                answer = {"kind": "needs_input", "reason": "The harness rejected the input", "summary": "Input/tool evidence needs correction."}
            elif role == "case_context":
                answer = {"kind": "complete", "reason": "Only supplied facts", "summary": ctx["inputs"]["case_note"]}
            elif role == "data_processing":
                missing = next((cap for cap in ("inspect_recording", "read_protocol", "prepare_eeg") if cap not in outputs), None)
                if outputs.get("inspect_recording", {}).get("quality", {}).get("pass") is False:
                    answer = {"kind": "needs_input", "reason": "Quality failed", "summary": "Input quality must be corrected."}
                elif missing:
                    answer = {"kind": "tool", "reason": "Collect required observation", "capability": missing,
                              "arguments": {"record": ctx["inputs"]["record"]}}
            else:
                prediction = outputs.get("emotion_classification", {})
                if "positive_probability" not in prediction:
                    answer = {"kind": "tool", "reason": "Use the bound input", "capability": "emotion_classification",
                              "arguments": {"artifact_id": ctx["inputs"]["artifact_ids"][0]}}
            if answer is None:
                answer = {"kind": "complete", "reason": "Evidence is registered", "summary": "Fixture interpretation; authoritative value is in the tool artifact."}
        return {"id": f"offline-{len(self.calls)}", "model": "offline-emotion-protocol-fixture", "finish_reason": "stop",
                "content": json.dumps(answer), "usage": {"prompt_tokens": 100, "completion_tokens": 50}}


class OfflineAssets:
    def __init__(self, *, good=True, fail_once=False, inconsistent=False):
        self.good = good
        self.fail_once = fail_once
        self.inconsistent = inconsistent
        self.classifications = 0
        self.preparations = 0
        self.config = SimpleNamespace(
            records={"opaque-1": {"kind": "emotion", "subject_id": "S1"}}, model_manifest_sha256="a"*64,
            public=lambda: {"model_manifest_sha256": "a"*64, "record_spec_sha256": "b"*64},
        )
        self.registered_records = frozenset(self.config.records)

    def inspect_quality(self, record):
        return {"recording": {"sampling_hz": 250, "montage": "native30", "duration_s": 10,
                              "channels": ["C"+str(n) for n in range(30)], "implementation": "offline-fixture"},
                "quality": {"pass": self.good}, "protocol_scope": "emotion/fixed-model/native30/250Hz"}

    def prepare(self, record, path):
        self.preparations += 1
        return {"path": str(path), "record_id": record, "shape": [30,2500], "sha256": "c"*64,
                "sampling_hz": 250, "quality": {"pass": True}, "recipe": "frozen8271-native10s-v1"}

    def classify(self, record, artifact):
        self.classifications += 1
        if self.fail_once and self.classifications == 1:
            raise TimeoutError("Injected fixed-model timeout.")
        return {"record_id": record, "positive_probability": .7, "neutral_probability": .3,
                "predicted_label": "positive", "model_manifest_sha256": self.config.model_manifest_sha256,
                "input_sha256": "x"*64 if self.inconsistent else artifact["sha256"],
                "batch_prior_applied": False, "new_fits": 0, "fold": 1}


class EmotionHarnessTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def request(self, **values):
        return EmotionRequest(project="p", thread="t", record="opaque-1", **values)

    def test_four_roles_bound_case_context_and_prediction_evidence(self):
        client, tools = OfflineEmotionClient(), OfflineAssets()
        with open_emotion_runtime(self.root, client=client, signals=tools) as lab:
            out = lab.run(self.request(case_note="Supplied background only"))
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(out["model_calls"], 8)
        self.assertEqual(out["tool_calls"], 4)
        self.assertEqual(out["predictions"][0]["positive_probability"], .7)
        context = next(c for c in client.calls if c.get("role") == "recognition_analysis")
        self.assertEqual(context["inputs"]["provided_context"], ["Supplied background only"])
        self.assertEqual(context["inputs"]["artifact_ids"], ["data-eeg"])
        self.assertNotIn(str(self.root), json.dumps(client.calls))
        self.assertIn('"positive_probability": 0.7', out["conclusion"])

    def test_bad_quality_blocks_dependency_and_produces_no_prediction(self):
        tools = OfflineAssets(good=False)
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(), signals=tools) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "waiting_input")
        self.assertEqual(tools.preparations, 0)
        self.assertEqual(tools.classifications, 0)
        self.assertEqual(out["predictions"], [])

    def test_wrong_bound_reference_is_rejected_before_classifier(self):
        def wrong(ctx, count):
            if ctx.get("role") == "recognition_analysis" and not ctx["observations"]:
                return {"kind": "tool", "reason": "Wrong reference", "capability": "emotion_classification",
                        "arguments": {"artifact_id": "other-task-eeg"}}
        tools = OfflineAssets()
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(wrong), signals=tools) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "waiting_input")
        self.assertEqual(tools.classifications, 0)

    def test_harness_rejects_preparation_when_controller_ignores_bad_quality(self):
        def ignore_quality(ctx, count):
            if ctx.get("role") != "data_processing":
                return None
            outputs = {o["capability"]: o["output"] for o in ctx["observations"]}
            if "inspect_recording" not in outputs or any("validation_error" in o["output"] for o in ctx["observations"]):
                return None
            cap = "prepare_eeg" if "read_protocol" in outputs else "read_protocol"
            return {"kind": "tool", "reason": "Attempt to ignore quality flag", "capability": cap,
                    "arguments": {"record": "opaque-1"}}
        tools = OfflineAssets(good=False)
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(ignore_quality), signals=tools) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "waiting_input")
        self.assertEqual(tools.preparations, 0)
        self.assertEqual(tools.classifications, 0)

    def test_unauthorized_identity_tool_has_no_side_effect(self):
        def illegal(ctx, count):
            if ctx.get("role") == "recognition_analysis" and not ctx["observations"]:
                return {"kind": "tool", "reason": "Unassigned identity task", "capability": "subject_verification", "arguments": {}}
        tools = OfflineAssets()
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(illegal), signals=tools) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "waiting_input")
        self.assertEqual(tools.classifications, 0)

    def test_tool_timeout_is_observed_and_retried_by_controller(self):
        tools = OfflineAssets(fail_once=True)
        client = OfflineEmotionClient()
        with open_emotion_runtime(self.root, client=client, signals=tools) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(tools.classifications, 2)
        self.assertEqual(out["tool_calls"], 5)
        self.assertTrue(any(o["output"].get("retryable") for c in client.calls for o in c.get("observations", [])))

    def test_inconsistent_model_input_evidence_is_not_success(self):
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(), signals=OfflineAssets(inconsistent=True)) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "waiting_input")
        self.assertEqual(out["predictions"], [])

    def test_completion_cannot_skip_required_classifier(self):
        def premature(ctx, count):
            if ctx.get("role") == "recognition_analysis" and not ctx["observations"]:
                return {"kind": "complete", "reason": "Unsupported assertion", "summary": "I declare positive=1."}
        tools = OfflineAssets()
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(premature), signals=tools) as lab:
            out = lab.run(self.request())
        self.assertEqual(out["status"], "waiting_input")
        self.assertEqual(tools.classifications, 0)
        self.assertNotIn("positive=1", out["conclusion"])

    def test_recovery_reuses_prediction_and_does_not_repeat_classifier(self):
        tools, client = OfflineAssets(), OfflineEmotionClient()
        with open_emotion_runtime(self.root, client=client, signals=tools,
                                  fault=crash_at("after_tool", capability="emotion_classification")) as lab:
            with self.assertRaises(Crash):
                lab.run(self.request())
        with open_emotion_runtime(self.root, client=client, signals=tools) as lab:
            out = lab.resume("p", "t")
        self.assertEqual(out["status"], "succeeded")
        self.assertEqual(tools.classifications, 1)

    def test_protocol_memory_scope_approval_and_compatibility(self):
        tools = OfflineAssets()
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(), signals=tools) as lab:
            lab.memory.write("p", "amplitude/old/native30/250Hz", 20, 0, "old-rms")
            pending = lab.run(self.request(remember=True))
            self.assertEqual(pending["status"], "pending_review")
            self.assertEqual(pending["review"]["window_s"], 10)
            self.assertEqual(pending["review"]["window_source"], "fixed_model")
            done = lab.resume("p", "t", approve=True)
            self.assertEqual(done["write"]["status"], "saved")
            next_run = lab.run(EmotionRequest(project="p", thread="next", record="opaque-1"))
        protocol = next(json.loads(r["output"]) for r in next_run["calls"] if r["capability"] == "read_protocol")
        self.assertEqual(protocol["window_source"], "memory")
        self.assertEqual(protocol["window_s"], 10)

    def test_asset_configuration_cannot_change_during_run(self):
        tools = OfflineAssets()
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(), signals=tools) as lab:
            lab.run(self.request())
            tools.config.public = lambda: {"model_manifest_sha256": "b"*64}
            with self.assertRaises(RevisionConflict):
                lab.resume("p", "t")

    def test_budget_exhaustion_does_not_synthesize_an_emotion(self):
        with open_emotion_runtime(self.root, client=OfflineEmotionClient(), signals=OfflineAssets()) as lab:
            out = lab.run(self.request(max_model_calls=2))
        self.assertEqual(out["status"], "failed")
        self.assertEqual(out["model_calls"], 2)
        self.assertEqual(out["predictions"], [])

    def test_fixed_input_cannot_be_silently_changed(self):
        with self.assertRaises(ValueError):
            self.request(window_s=20)
        with self.assertRaises(ValueError):
            self.request(start_s=1)


class AssetRegistryTest(unittest.TestCase):
    def test_registry_hash_and_missing_asset_checks(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"SHA256SUMS.json").write_text("{}")
            record = root/"data.edf"; record.write_bytes(b"test")
            spec = {"python": str(Path(__import__('sys').executable)), "model_root": str(root),
                    "dependency_dir": str(root), "model_manifest_sha256": hashlib.sha256(b"{}").hexdigest(),
                    "records": {"raw": {"kind": "edf", "path": str(record), "sha256": "a"*64}}}
            path = root/"assets.json"; path.write_text(json.dumps(spec))
            config = AssetConfig.load(path)
            first = config.public()["record_spec_sha256"]
            other = deepcopy(config.records); other["raw"]["sha256"] = "b"*64
            config.records["raw"] = other["raw"]
            self.assertNotEqual(first, config.public()["record_spec_sha256"])
            (root/"SHA256SUMS.json").write_text("changed")
            with self.assertRaises(ValueError):
                AssetConfig.load(path)
