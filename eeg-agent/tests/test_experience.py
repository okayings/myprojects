from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from eeg_memory.delegation_store import TaskStore, fingerprint, encoded
from eeg_memory.experience import Experience, ExperienceStore, MemoryScope, MemoryService
from eeg_memory.memory import RevisionConflict


class OfflineIndex:
    """Explicit offline retrieval fixture. Not evidence of MemOS or embedding inference."""
    name = "offline-memory-index-fixture"

    def __init__(self):
        self.data = {}
        self.fail_put = self.fail_search = self.fail_delete = False
        self.puts = self.searches = 0
        self.extra_hits = []

    def put(self, partition, memory_id, text):
        self.puts += 1
        if self.fail_put:raise TimeoutError("Injected index failure")
        ref = "trace-"+memory_id
        self.data[(partition,ref)] = text
        return {"refs":[ref]}

    def search(self, partition, query, limit=12):
        self.searches += 1
        if self.fail_search:raise TimeoutError("Injected retrieval failure")
        return {"hits":[{"ref_id":ref,"score":1.0} for (owner,ref),text in self.data.items() if owner==partition][:limit]+self.extra_hits}

    def delete(self, partition, refs):
        if self.fail_delete:raise TimeoutError("Injected deletion failure")
        for ref in refs:self.data.pop((partition,ref),None)
        return {"deleted":len(refs)}

    def close(self):pass


class ExperienceTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.tasks = TaskStore(self.root/"tasks")
        self.tasks.create("p","source",{})
        self.content = {"shape":[30,2500],"sampling_hz":250}
        self.metadata = {"checksum_sha256":fingerprint(self.content),"scope":{"project_id":"p","subject_id":"A"}}
        self.tasks.put_object("p","source","artifact","input",self.metadata,self.content)
        self.index = OfflineIndex()
        self.store = ExperienceStore(self.root/"experience.sqlite")
        self.service = MemoryService(self.store,self.index,self.tasks)

    def tearDown(self):self.temp.cleanup()

    def scope(self, **values):
        return MemoryScope(**{"project":"p","subject_id":"A","family":"emotion","model_version":"fixed1","recipe":"native10s",**values})

    def event(self, **values):
        return Experience(**{"memory_id":"event1","operation_id":"op1","scope":self.scope(),
            "roles":("data_processing",),"kind":"event","text":"Inspect EEG and read the compatible protocol.",
            "sources":(self.service.source("p","source","artifact","input"),),
            "event_time":datetime(2020,1,1,tzinfo=timezone.utc),"source_kind":"tool_event",**values})

    def read(self, **scope):
        return self.service.retrieve(self.scope(**scope),"data_processing","EEG protocol")

    def test_actual_source_is_required_before_registration(self):
        event = self.event()
        wrong = event.sources[0].model_copy(update={"checksum":"f"*64})
        with self.assertRaises(ValueError):self.service.add(event.model_copy(update={"sources":(wrong,)}))
        self.assertEqual(self.store.all("p"),[])

    def test_retry_deduplicates_but_conflicting_content_is_rejected(self):
        event = self.event()
        self.service.add(event);self.service.add(event)
        self.assertEqual(len(self.store.all("p")),1)
        with self.assertRaises(RevisionConflict):self.service.add(event.model_copy(update={"text":"different"}))

    def test_subject_applicability_cannot_be_forged_from_another_subjects_source(self):
        with self.assertRaisesRegex(ValueError,"subject"):
            self.service.add(self.event(scope=self.scope(subject_id="B")))
        self.assertEqual(self.store.all("p"),[])

    def test_subject_memory_requires_a_source_with_a_verified_subject_binding(self):
        self.tasks.put_object("p","source","artifact","unbound",{"checksum_sha256":fingerprint(self.content)},self.content)
        source=self.service.source("p","source","artifact","unbound")
        with self.assertRaisesRegex(ValueError,"subject"):
            self.service.add(self.event(sources=(source,)))

    def test_registered_is_not_yet_indexed_or_retrievable(self):
        self.service.add(self.event())
        self.assertEqual(self.read()["status"],"pending_index")
        self.assertEqual(self.index.searches,0)
        result = self.service.sync("p")
        self.assertEqual(result[0]["status"],"indexed")
        self.assertEqual(self.read()["items"][0]["memory_id"],"event1")

    def test_failed_write_stays_pending_and_retry_reuses_same_identity(self):
        self.service.add(self.event());self.index.fail_put=True
        self.assertEqual(self.service.sync("p")[0]["status"],"pending")
        self.assertEqual(self.read()["status"],"pending_index")
        self.index.fail_put=False;self.service.sync("p");self.service.sync("p")
        self.assertEqual(len(self.index.data),1)
        self.assertEqual(self.index.puts,2)

    def test_project_subject_model_and_recipe_are_hard_filters(self):
        self.service.add(self.event());self.service.sync("p")
        for changes in ({"project":"other"},{"subject_id":"B"},{"model_version":"fixed2"},{"recipe":"other"}):
            with self.subTest(changes=changes):self.assertEqual(self.read(**changes)["items"],[])
        self.assertEqual(self.index.searches,0)

    def test_project_wide_reviewed_strategy_can_cross_subjects(self):
        event=self.event(scope=self.scope(subject_id=None),kind="strategy",source_kind="rule_candidate")
        self.service.add(event)
        self.assertEqual(self.read(subject_id="B")["items"],[])
        self.service.approve("p",event.memory_id,"operator-approval");self.service.sync("p")
        self.assertEqual(self.read(subject_id="B")["items"][0]["kind"],"strategy")

    def test_role_filter_prevents_another_role_reading_the_event(self):
        self.service.add(self.event());self.service.sync("p")
        out=self.service.retrieve(self.scope(),"recognition_analysis","EEG protocol")
        self.assertEqual(out["items"],[])
        self.assertEqual(self.index.searches,0)

    def test_expired_and_future_records_are_not_sent_to_retrieval(self):
        for event in (self.event(valid_until=datetime(2020,1,2,tzinfo=timezone.utc)),
                      self.event(memory_id="future",operation_id="future",event_time=datetime.now(timezone.utc)+timedelta(days=2))):
            self.service.add(event)
        self.service.sync("p")
        self.assertEqual(self.read()["items"],[])
        self.assertEqual(self.index.searches,0)

    def test_source_corruption_is_filtered_and_does_not_block_other_sync(self):
        self.service.add(self.event());self.service.sync("p")
        with self.tasks.transaction() as db:
            db.execute("UPDATE objects SET content=? WHERE id='input'",(encoded({"shape":[1,1]}),))
        self.assertEqual(self.read()["items"],[])
        self.assertEqual(self.service.sync("p")[0]["status"],"invalid_source")

    def test_backend_outage_is_visible(self):
        self.service.add(self.event());self.service.sync("p");self.index.fail_search=True
        result=self.read()
        self.assertEqual(result["status"],"unavailable")
        self.assertEqual(result["items"],[])

    def test_unknown_backend_refs_cannot_be_injected(self):
        self.service.add(self.event());self.service.sync("p")
        self.index.extra_hits=[{"ref_id":"another-project-ref","score":100}]
        self.assertEqual([r["memory_id"] for r in self.read()["items"]],["event1"])

    def test_feedback_revokes_immediately_even_when_index_delete_fails(self):
        self.service.add(self.event());self.service.sync("p");self.index.fail_delete=True
        old_stamp=self.service.stamp(self.scope(),"data_processing")
        new=self.service.correct("p","event1","feedback-1","Use the current protocol and rerun quality checks.")
        self.assertEqual(self.store.get("event1")["state"],"revoked")
        self.assertEqual(self.store.get(new)["state"],"proposed")
        self.assertEqual(self.read()["items"],[])
        self.assertNotEqual(old_stamp,self.service.stamp(self.scope(),"data_processing"))
        self.service.approve("p",new,"review-1");self.service.sync("p")
        self.assertEqual(self.read()["items"][0]["memory_id"],new)
        self.assertEqual(self.store.get("event1")["state"],"superseded")

    def test_correction_and_approval_replays_do_not_create_duplicate_memories(self):
        self.service.add(self.event())
        new=self.service.correct("p","event1","correction","Corrected workflow guidance.")
        self.assertEqual(new,self.service.correct("p","event1","correction","Corrected workflow guidance."))
        self.service.approve("p",new,"approval");self.service.approve("p",new,"approval")
        with self.assertRaises(RevisionConflict):self.service.correct("p","event1","correction","Different guidance.")
        with self.assertRaises(ValueError):self.service.approve("other",new,"bad-owner")

    def test_index_visibility_changes_the_cached_query_stamp(self):
        self.service.add(self.event())
        before=self.service.stamp(self.scope(),"data_processing")
        self.service.sync("p")
        self.assertNotEqual(before,self.service.stamp(self.scope(),"data_processing"))

    def test_context_budget_counts_sources_as_well_as_text(self):
        for i in range(5):
            self.service.add(self.event(memory_id=f"e{i}",operation_id=f"o{i}",text="workflow "*120))
        self.service.sync("p")
        items=self.read()["items"]
        self.assertLessEqual(sum(len(encoded(x)) for x in items),2000)
        self.assertLessEqual(len(items),3)

    def test_same_run_ids_in_different_source_databases_are_distinct(self):
        other=TaskStore(self.root/"another-store");other.create("p","source",{})
        other.put_object("p","source","artifact","input",self.metadata,self.content)
        service=MemoryService(self.store,self.index,self.tasks,[other])
        a=service.source("p","source","artifact","input")
        b=service.source("p","source","artifact","input",service.store_id(other))
        self.assertNotEqual(a.store_id,b.store_id)
        self.assertEqual(a.checksum,b.checksum)


if __name__ == "__main__":unittest.main()
