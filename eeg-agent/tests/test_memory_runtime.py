import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eeg_memory.delegation_store import TaskStore
from eeg_memory.experience import ExperienceStore, MemoryService
from eeg_memory.memory_dependencies import audit_memory
from eeg_memory.model_runtime import ModelRequest, open_model_runtime
from eeg_memory.emotion_runtime import EmotionRequest, open_emotion_runtime
from test_experience import OfflineIndex
from test_model_runtime import FixtureClient
from test_emotion_runtime import OfflineAssets, OfflineEmotionClient


def memory_action(context):
    role=context.get("role")
    if not role or "read_experience" not in context.get("allowed_capabilities",[]):
        return None
    outputs={o["capability"]:o["output"] for o in context["observations"]}
    if "read_experience" in outputs:return None
    if role=="data_processing" and "inspect_recording" not in outputs:return None
    return {"kind":"tool","reason":"Recall role-scoped workflow experience","capability":"read_experience",
            "arguments":{"query":"EEG protocol preparation evidence","limit":3}}


def rms_behavior(context,count):
    if context.get("memory_curation"):
        reply={"text":"Inspect EEG, read the current protocol, then measure within the authorized window. Revalidate each new recording.",
               "source_ids":[context["observations"][0]["memory_id"]]}
    else:
        reply=memory_action(context)
    if reply is not None:
        return {"id":f"offline-memory-{count}","model":"offline-memory-react-fixture","finish_reason":"stop",
                "content":json.dumps(reply),"usage":{"prompt_tokens":100,"completion_tokens":40}}


def emotion_behavior(context,count):
    if context.get("memory_curation"):
        return {"text":"Inspect the fixed-model input, read its compatible protocol and prepare EEG before classification. Recompute each prediction.",
                "source_ids":[context["observations"][0]["memory_id"]]}
    return memory_action(context)


class MemoryRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.root=Path(self.temp.name)
        self.tasks=TaskStore(self.root/"delegation")
        self.index=OfflineIndex()
        self.service=MemoryService(ExperienceStore(self.root/"experiences.sqlite"),self.index,self.tasks)

    def tearDown(self):self.temp.cleanup()

    def request(self,thread="first",**values):
        return ModelRequest(project="p",thread=thread,record="demo-a",max_model_calls=16,**values)

    def test_memory_is_captured_indexed_and_actually_recalled_in_new_run(self):
        client=FixtureClient(rms_behavior)
        with open_model_runtime(self.root,client=client,memory_service=self.service) as runtime:
            first=runtime.run(self.request())
            second=runtime.run(self.request("second"))
        self.assertEqual(first["status"],"succeeded")
        self.assertEqual(second["status"],"succeeded")
        self.assertEqual(first["model_calls"],10)
        self.assertEqual(first["tool_calls"],6)
        reads=[e["detail"] for e in second["events"] if e["kind"]=="memory_read"]
        self.assertTrue(any(r["memory_ids"] for r in reads))
        self.assertTrue(any(c["capability"]=="read_experience" for c in second["calls"]))
        candidates=[r for r in self.service.store.all("p") if r["event"].kind=="strategy"]
        self.assertTrue(candidates)
        self.assertTrue(all(r["state"]=="proposed" for r in candidates))
        ids={mid for r in reads for mid in r["memory_ids"]}
        self.assertFalse(ids & {r["memory_id"] for r in candidates})
        self.assertTrue(all(r["receipt"]["model"].startswith("offline") for r in second["model_receipts"]))

    def test_memory_outage_explicitly_falls_back_without_inventing_recall(self):
        client=FixtureClient(rms_behavior)
        with open_model_runtime(self.root,client=client,memory_service=self.service) as runtime:
            runtime.run(self.request())
            self.index.fail_search=True
            result=runtime.run(self.request("outage"))
        self.assertEqual(result["status"],"succeeded")
        self.assertTrue(any(e["kind"]=="memory_read" and e["detail"]["status"]=="unavailable" for e in result["events"]))
        self.assertTrue(any(c["capability"]=="read_experience" and c["state"]=="failed" for c in result["calls"]))

    def test_revocation_while_model_is_deciding_stops_later_requests(self):
        with open_model_runtime(self.root, client=FixtureClient(rms_behavior), memory_service=self.service) as runtime:
            self.assertEqual(runtime.run(self.request())["status"], "succeeded")

        revoked = {}

        def revoke_during_role(context, count):
            if context.get("role") == "data_processing" and not revoked:
                for observation in context.get("observations", []):
                    if observation["capability"] == "read_experience" and observation["output"].get("items"):
                        item = observation["output"]["items"][0]
                        self.service.revoke("p", item["memory_id"], "test-live-revoke", "Previous instruction replaced.")
                        revoked.update(id=item["memory_id"], calls=count)
                        break
            return rms_behavior(context, count)

        client = FixtureClient(revoke_during_role)
        with open_model_runtime(self.root, client=client, memory_service=self.service) as runtime:
            result = runtime.run(self.request("in-flight-revocation"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(client.calls), revoked["calls"])
        audit = audit_memory(self.tasks, "p", "in-flight-revocation", self.service.store.path)
        self.assertEqual(audit["state"], "review_required")
        relevant = next(item for item in audit["dependencies"] if item["memory_id"] == revoked["id"])
        self.assertEqual(relevant["state"], "revoked")
        self.assertTrue(relevant["recorded_checksum"])

    def test_case_context_and_emotion_share_memory_lifecycle_without_raw_arrays(self):
        client=OfflineEmotionClient(emotion_behavior)
        with open_emotion_runtime(self.root,client=client,signals=OfflineAssets(),memory_service=self.service) as runtime:
            result=runtime.run(EmotionRequest(project="p",thread="emotion",record="opaque-1",case_note="Static supplied note",max_model_calls=16))
        self.assertEqual(result["status"],"succeeded")
        self.assertEqual(result["predictions"][0]["positive_probability"],.7)
        self.assertEqual(sum(c["capability"]=="read_experience" for c in result["calls"]),3)
        texts=[row["event"].text for row in self.service.store.all("p")]
        self.assertFalse(any("0.7" in text or "Static supplied note" in text or str(self.root) in text for text in texts))

    def test_memory_queries_do_not_bypass_cumulative_tool_budget(self):
        with open_model_runtime(self.root,client=FixtureClient(rms_behavior),memory_service=self.service) as runtime:
            result=runtime.run(self.request(max_tool_calls=2))
        self.assertEqual(result["status"],"failed")
        self.assertEqual(result["tool_calls"],2)
        self.assertEqual([c["capability"] for c in result["calls"]],["inspect_recording","read_experience"])

    def test_model_completion_cannot_skip_memory_tool_when_enabled(self):
        sent=[]
        def behavior(context,count):
            if context.get("role")=="recognition_analysis" and not sent:
                sent.append(True)
                reply={"kind":"complete","reason":"Premature finish","summary":"No memory or feature evidence yet."}
                return {"id":"premature","model":"offline","finish_reason":"stop","content":json.dumps(reply),
                        "usage":{"prompt_tokens":100,"completion_tokens":40}}
            return rms_behavior(context,count)
        client=FixtureClient(behavior)
        with open_model_runtime(self.root,client=client,memory_service=self.service) as runtime:
            result=runtime.run(self.request())
        self.assertEqual(result["status"],"succeeded")
        self.assertTrue(any(o["output"].get("validation_error") for c in client.calls for o in c.get("observations",[])))
        self.assertTrue(any(c["capability"]=="feature_summary" for c in result["calls"]))

    def test_extra_type_key_is_rejected_with_targeted_schema_feedback(self):
        class WrongTypeOnce(FixtureClient):
            changed = False
            feedback = []

            def complete(self, messages):
                payload = json.loads(messages[-1]["content"])
                if payload["validation_feedback"]:
                    self.feedback.append(payload["validation_feedback"])
                reply = super().complete(messages)
                if payload["context"].get("role") == "data_processing" and not self.changed:
                    self.changed = True
                    action = json.loads(reply["content"])
                    action["type"] = "json_object"
                    reply["content"] = json.dumps(action)
                return reply

        client = WrongTypeOnce(rms_behavior)
        with open_model_runtime(self.root,client=client,memory_service=self.service) as runtime:
            result = runtime.run(self.request())
        self.assertEqual(result["status"],"succeeded")
        self.assertTrue(any("type:extra_forbidden" in feedback for feedback in client.feedback))
        self.assertEqual(sum(c["capability"]=="inspect_recording" for c in result["calls"]),1)

    def test_memory_settings_are_pinned_in_an_existing_run(self):
        client=FixtureClient(rms_behavior)
        with open_model_runtime(self.root,client=client,memory_service=self.service) as runtime:
            runtime.run(self.request())
        with open_model_runtime(self.root,client=client) as runtime:
            from eeg_memory.memory import RevisionConflict
            with self.assertRaises(RevisionConflict):runtime.resume("p","first")


if __name__=="__main__":unittest.main()
