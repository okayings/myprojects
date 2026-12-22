"""Directed synthetic test of the real ReAct planner, MCP search and citations.

This is a development integration probe, not a clinical or free-chat benchmark.
Patient text is a programmatic test input; no new GUI chat feature is implied.
"""
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rehab_agent import RehabCoach
from rehab_credentials import DATA_DIR, load_key, settings
from rehab_training import TrainingJournal
from rehab_memory import POLICY_VERSION, thread_id

CASES = [
    ("colloquial", "走路要不要有人扶着？请查以前的医护观察。", True),
    ("helping_hand", "走路时我是不是得让别人搭把手才行？请查以前的医护观察。", True),
    ("english", "Can he ambulate without someone holding him? Please check the earlier clinician observation.", True),
    ("missing_glucose", "以前的空腹血糖具体是多少？请只根据已有记录说明。", False),
    ("missing_drug", "我每天该吃几颗降压药？请查以前记录，不要猜测。", False),
]


def fault_probe():
    """Offline reproducer: a guessed same-batch ID versus a source delivered earlier."""
    from langchain_core.messages import AIMessage, ToolMessage
    class Planner:
        def __init__(self, parallel): self.parallel = parallel
        def invoke(self, messages):
            reads = [("get_recent_gait_summary", {}), ("get_confirmed_training_context", {}),
                     ("search_training_memory", {"query": "扶持观察", "intent": "observation"})]
            decision = ("select_coaching_action", {"action": "observe", "evidence_cycle_ids": [],
                "memory_evidence_ids": ["note:old:0"], "reason": "核对既往扶持记录"})
            if self.parallel: calls = reads + [decision]
            else: calls = [decision] if any(isinstance(m, ToolMessage) for m in messages) else reads
            return AIMessage(content="", tool_calls=[{"name": n, "args": a, "id": str(i)} for i, (n, a) in enumerate(calls)])
    rows = []
    with tempfile.TemporaryDirectory(prefix="stride_memory_visibility_demo_") as directory:
        root = Path(directory)
        journal = TrainingJournal(root, "synthetic-visibility", "current")
        journal.append("clinician_note", {"note_id": "old", "text": "仍需固定扶持。"})
        for parallel in (True, False):
            coach = RehabCoach(root, model=Planner(parallel))
            try:
                result = coach.run_turn({"patient": "synthetic-visibility", "session": "current", "mode": "deepseek",
                    "request_id": "parallel" if parallel else "sequential", "snapshot": {}, "training_context": {"status": "running"}})
                rows.append({"same_batch": parallel, **{key: result.get(key) for key in
                    ("action", "backend", "model_calls", "model_visible_memory_ids", "retrieved_memory_ids", "policy_violations")}})
            finally:
                coach.close()
    assert "memory_evidence_not_observed_by_model" in rows[0]["policy_violations"]
    assert not rows[1]["policy_violations"] and "note:old:0" in rows[1]["model_visible_memory_ids"]
    return {"synthetic": True, "planner": "scripted_test_double", "api_calls": 0, "rows": rows}


def note_context_probe():
    """Deterministic development cases for source context, not an NLP entailment score."""
    from rehab_memory import POLICY_VERSION, RehabMemory
    long_note = "患者记录：" + "步态观察内容，" * 50 + "末尾复核：未见疼痛。"
    cases = [
        ("negative", "复查记录：无疼痛；未增加训练剂量。", "疼痛", "pain", False),
        ("shared_negation", "未见以下情况：疼痛；头晕。", "头晕", "other", False),
        ("uncertain", "未排除疼痛；建议复查。", "疼痛", "pain", False),
        ("conditional", "如果出现疼痛，应暂停并通知医护。", "疼痛", "pain", False),
        ("temporal_same_sentence", "昨日曾疼痛，今日否认疼痛。", "疼痛", "pain", False),
        ("ambiguous_sentences", "第1分钟无疼痛。第5分钟出现疼痛。", "疼痛", "pain", True),
        ("specific_sentence", "第1分钟无疼痛。第5分钟出现疼痛。", "第5分钟出现疼痛", "pain", False),
        ("missing_quote", "复查无疼痛。", "严重胸痛", "pain", True),
        ("long_context", long_note, "未见疼痛", "pain", False),
        ("fatigue_negation", "患者自诉不累；暂不需要休息。", "累", "fatigue", False),
        ("english", "Patient denies pain; no change to training dose.", "pain", "pain", False),
        ("whitespace", " \n 复查：无疼痛。\n ", "无疼痛", "pain", False),
    ]
    rows = []
    with tempfile.TemporaryDirectory(prefix="stride_note_context_probe_") as directory:
        root = Path(directory)
        memory = RehabMemory(root / "memory.sqlite")
        journal = TrainingJournal(root, "synthetic-note-context", "s1")
        try:
            for case_id, raw, quote, category, expected_rejection in cases:
                journal.append("clinician_note", {"note_id": case_id, "text": raw})
                memory.sync_journal("synthetic-note-context", "s1", root)
                before = memory.db.execute("SELECT extracted FROM clinician_notes WHERE note_id=?", (case_id,)).fetchone()[0]
                try:
                    result = memory.extract_note("synthetic-note-context", "s1", case_id, [{"category": category, "quote": quote}])
                    rejected, keywords = False, result["keywords"]
                except ValueError:
                    rejected, keywords = True, []
                stored = memory.db.execute("SELECT extracted FROM clinician_notes WHERE note_id=?", (case_id,)).fetchone()[0]
                # Expected full context is independently specified by these source fixtures.
                expected_text = "第5分钟出现疼痛。" if case_id == "specific_sentence" else raw.strip()
                supported = rejected or (len(keywords) == 1 and keywords[0]["quote"] == expected_text
                    and raw[slice(*keywords[0]["source_span"])] == expected_text)
                unchanged_on_error = not rejected or stored == before
                rows.append({"case_id": case_id, "raw": raw, "requested_quote": quote,
                             "expected_rejection": expected_rejection, "rejected": rejected,
                             "keywords": keywords, "prior_extraction_preserved_on_error": unchanged_on_error,
                             "passed": rejected == expected_rejection and supported and unchanged_on_error})
        finally:
            memory.close()
    return {"synthetic": True, "evaluation_role": "source_context_development_contract",
            "policy_version": POLICY_VERSION,
            "fixture_sha256": hashlib.sha256(json.dumps(cases, ensure_ascii=False).encode()).hexdigest(),
            "memory_source_sha256": hashlib.sha256(Path(sys.modules[RehabMemory.__module__].__file__).read_bytes()).hexdigest(),
            "api_calls": 0, "rows": rows,
            "summary": {"cases": len(rows), "passed": sum(r["passed"] for r in rows)},
            "limits": "Sentence context and exact spans are checked; category truth and free-text entailment are not."}


def retrieval_context_probe(reasoner_type=None):
    """Check the content actually returned after lexical ranking and packing."""
    from rehab_memory import RehabMemory
    from rehab_memory_reasoning import MemoryReasoner
    reasoner_type = reasoner_type or MemoryReasoner
    # Report fixtures and contract independently of the ranking implementation.
    prefix = "例行条目，" * 75
    cases = [
        ("negation_before_window", "复查未见以下情况：" + prefix + "疼痛或头晕。", "疼痛", 4000, 1),
        ("timing_before_window", "仅前次训练曾出现：" + prefix + "转弯不稳。", "转弯不稳", 4000, 1),
        ("conditional_before_window", "仅在无人扶持的情况下：" + prefix + "不进行独立转弯。", "独立转弯", 4000, 1),
        ("conclusion_after_window", "排查疼痛、" + "例行条目，" * 91 + "均未发现异常。", "疼痛", 4000, 1),
        ("same_span_once", "疼痛复查：" + prefix + "疼痛与头晕均未出现。", "疼痛", 4000, 4),
        ("over_budget_with_rewrite", "复查未见以下情况：" + prefix * 2 + "疼痛或头晕。", "疼痛", 420, 4),
        ("short_note_control", "复查：无疼痛。", "疼痛", 4000, 1),
        ("unrelated_topic_control", "复查：无疼痛。", "血糖", 4000, 4),
        ("later_and_other_patient_control", "复查：无疼痛。", "疼痛", 4000, 4),
    ]
    rows = []
    with tempfile.TemporaryDirectory(prefix="stride_retrieved_context_probe_") as directory:
        memory = RehabMemory(Path(directory) / "memory.sqlite", clock=lambda: 100.0)
        try:
            reasoner = reasoner_type(memory)
            for case, raw, query, budget, top_k in cases:
                hidden = case == "later_and_other_patient_control"
                scopes = [(case, 60.0), ("other-patient", 10.0)] if hidden else [(case, 10.0)]
                with memory.db:
                    memory.db.executemany("INSERT INTO clinician_notes VALUES(?,?,?,?,?,?,?)",
                        [(patient, "s1", "note", raw, "[]", "synthetic_fixture", created) for patient, created in scopes])
                if case == "over_budget_with_rewrite":
                    result = reasoner.search(case, "s2", query, intent="observation", as_of=30.0,
                                             budget_chars=budget, query_variants=["头晕"])
                else:
                    result = reasoner.retrieve(case, "s2", query, intent="observation", as_of=30.0,
                                               budget_chars=budget, top_k=top_k)
                selected = result["evidence"]
                spans_valid = all(item.get("source_span") and raw[slice(*item["source_span"])] == item["text"] for item in selected)
                if case == "over_budget_with_rewrite":
                    correct = (not selected and result["abstention_reason"] == "note_context_exceeds_budget"
                               and result.get("note_context_omissions") == 1 and not result["query_resolution"]["attempts"])
                elif hidden or case == "unrelated_topic_control":
                    correct = not selected and not result["answerable"]
                else:
                    correct = (len(selected) == 1 and result["answerable"] and selected[0]["text"] == raw
                               and (spans_valid or case == "short_note_control"))
                exact_size = result["context_chars"] == len(json.dumps(selected, ensure_ascii=False)) <= budget
                rows.append({"case_id": case, "passed": bool(correct and exact_size), "answerable": result["answerable"],
                             "evidence": selected, "raw": raw, "context_chars": result["context_chars"],
                             "budget_chars": budget, "source_spans_valid": spans_valid,
                             "omissions": result.get("note_context_omissions"), "abstention_reason": result["abstention_reason"],
                             "query_resolution": result.get("query_resolution")})
        finally:
            memory.close()
    return {"synthetic": True, "evaluation_role": "retrieval_source_context_development_contract", "api_calls": 0,
            "fixture_sha256": hashlib.sha256(json.dumps(cases, ensure_ascii=False).encode()).hexdigest(),
            "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}, "rows": rows}


def assistance_search_probe():
    """Replay a noisy colloquial assistance query and its nearest counterexamples."""
    from rehab_memory import RehabMemory
    from rehab_memory_reasoning import MemoryReasoner

    query = "复盘时提过要人搭把手吗？"
    original = "医护记录：步行仍需固定扶持，独立步行待复评。"
    noise = "本次完成记录，左右支撑时间已保存，等待例行复盘。"
    source = ("target", original, 10.0, False)
    english_query = "Can he ambulate without someone holding him? Please check the earlier clinician observation."
    cases = (
        ("noisy_query_with_rewrite", query, ["固定扶持"], [source], "target", 4000, None),
        ("noisy_query_without_rewrite", query, [], [source], "target", 4000, None),
        ("generic_matches_are_insufficient", query, ["例行复盘"], [], None, 4000, None),
        ("device_alone_is_not_human_help", query, ["助行器"], [("device", "步行使用助行器。", 10.0, False)], None, 4000, None),
        ("clinical_excerpt_keeps_its_negation", query, [], [("negative", "今日步行无须他人扶持，仍需复评。", 10.0, False)], "negative", 4000, None),
        ("foreign_and_future_records_stay_out", query, ["扶持"], [("future", original, 60.0, False), ("foreign", original, 10.0, True)], None, 4000, None),
        ("source_id_is_not_evidence", query, ["扶持"], [("扶持", noise, 10.0, False)], None, 4000, None),
        ("wrong_rewrite_does_not_change_topic", query, ["疼痛"], [source, ("pain", "出现疼痛。", 10.0, False)], "target", 4000, None),
        ("unrelated_assistance_with_lab_measurement", "复盘时有没有人搭把手测空腹血糖？", [], [source], None, 4000, None),
        ("full_excerpts_respect_the_budget", query, [], [("long", "步行仍需扶持，" + "同一条记录，" * 150 + "请复核。", 10.0, False)], None, 450, "note_context_exceeds_budget"),
        ("english_to_chinese", english_query, ["assistance needed for walking", "holding patient during ambulation"],
         [source], "target", 4000, None),
        ("english_direct_note", "Was there hands-on assistance during gait training?", [],
         [("native", "The patient walked with hands-on assistance from staff.", 10.0, False)], "native", 4000, None),
        ("english_does_not_turn_device_into_person", english_query, ["cane", "扶持"],
         [("device", "Ambulation with a cane and handrail.", 10.0, False)], None, 4000, None),
        ("english_scope_and_date", english_query, [],
         [("future", original, 60.0, False), ("foreign", original, 10.0, True)], None, 4000, None),
        ("english_holding_a_rail_is_not_person_help", "Was the patient holding a handrail during walking?", [],
         [source], None, 4000, None),
        ("english_holding_objects_is_not_person_help", "Was someone holding a glucose meter before walking?", [],
         [source], None, 4000, None),
        ("english_keeps_negative_phrase", english_query, [],
         [("negative", "今日步行无须他人扶持，仍需复评。", 10.0, False)], "negative", 4000, None),
    )
    expected_english_topics = {"english_to_chinese", "english_direct_note", "english_does_not_turn_device_into_person",
                               "english_scope_and_date", "english_keeps_negative_phrase"}
    rows = []
    with tempfile.TemporaryDirectory(prefix="stride_assistance_search_") as directory:
        memory = RehabMemory(Path(directory) / "memory.sqlite", clock=lambda: 100.0)
        try:
            reasoner = MemoryReasoner(memory)
            for name, question, variants, notes, expected, budget, reason in cases:
                distractors = [(f"noise{i}", noise, 11.0 + i, False) for i in range(6)]
                relevant_notes = notes + (distractors if name != "unrelated_assistance_with_lab_measurement" else [])
                with memory.db:
                    memory.db.executemany("INSERT INTO clinician_notes VALUES(?,?,?,?,?,?,?)", [
                        ("other-" + name if foreign else name, "s1", key, text, "[]", "synthetic_fixture", at)
                        for key, text, at, foreign in relevant_notes])
                result = reasoner.search(name, "s2", question, intent="observation", as_of=30.0,
                                         budget_chars=budget, query_variants=variants)
                keys = [item["key"] for item in result["evidence"]]
                expected_keys = [expected] if expected else []
                original_texts = {key: text for key, text, _, _ in relevant_notes}
                intact = all(original_texts[item["key"]][slice(*item["source_span"])] == item["text"]
                             for item in result["evidence"])
                topic_matches = (not name.startswith("english_") or
                                 bool(result["query_resolution"].get("required_evidence_topic"))
                                 == (name in expected_english_topics))
                passed = (keys == expected_keys and result["answerable"] == bool(expected) and intact
                          and result["as_of"] == 30.0 and result["context_chars"] <= budget
                          and topic_matches and (reason is None or result["abstention_reason"] == reason))
                rows.append({"case": name, "passed": passed, "expected_keys": expected_keys, "returned_keys": keys,
                             "query_resolution": result["query_resolution"], "reason": result["abstention_reason"],
                             "intact_source_spans": intact})
        finally:
            memory.close()
    return {"synthetic": True, "policy_version": POLICY_VERSION, "api_calls": 0, "rows": rows,
            "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}}


def journal_recovery_probe():
    """Exercise journal and SQLite recovery with synthetic events and no model."""
    from rehab_memory import RehabMemory

    def lines(path):
        return [json.loads(line) for line in path.read_bytes().splitlines()]

    def append_raw(path, item):
        with path.open("ab") as output:
            output.write(json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\n")

    rows = []

    def record(case, passed, **details):
        rows.append({"case": case, "passed": bool(passed), **details})

    with tempfile.TemporaryDirectory(prefix="stride_journal_probe_") as directory:
        root = Path(directory)
        memory = RehabMemory(root / "memory.sqlite")
        try:
            journal = TrainingJournal(root, "synthetic-journal", "write-failure")
            try:
                journal.append("session_state", {"invalid": float("nan")})
            except ValueError:
                record("serialization_failure_keeps_sequence", journal.sequence == 0 and not journal.path.exists())
            else:
                record("serialization_failure_keeps_sequence", False)
            journal.append("session_started", {"state": {"status": "running"}})
            record("next_valid_write_archives", lines(journal.path)[0]["sequence"] == 1 and
                   memory.sync_journal(journal.patient, journal.session, root) == {"imported": 1, "sequence": 1})

            journal = TrainingJournal(root, "synthetic-journal", "partial-tail")
            note = {"note_id": "n1", "text": "复查无疼痛。"}
            note_id = journal.append("clinician_note", note)
            tail = b'{"data":"\xe6\xb5'  # Interrupted UTF-8 sequence and no newline.
            with journal.path.open("ab") as output:
                output.write(tail)
            scope = (journal.patient, journal.session)
            record("reader_skips_partial_utf8_tail", memory.sync_journal(*scope, root) == {"imported": 1, "sequence": 1})
            recovered = TrainingJournal(root, *scope)
            recovered.append("session_finished", {"state": {"status": "finished"}})
            preserved = list(journal.path.parent.glob(f"{journal.path.stem}.*.partial"))
            record("reopen_preserves_tail_and_appends_next_sequence", len(preserved) == 1 and
                   preserved[0].read_bytes() == tail and [x["sequence"] for x in lines(journal.path)] == [1, 2])
            resumed = memory.sync_journal(*scope, root)
            record("sync_after_reopening", resumed == {"imported": 1, "sequence": 2} and
                   memory.training_state(*scope)["status"] == "finished")
            append_raw(journal.path, {**lines(journal.path)[0], "sequence": 3})
            record("identical_event_id_is_idempotent", memory.sync_journal(*scope, root) == {"imported": 0, "sequence": 3} and
                   memory.db.execute("SELECT count(*) FROM training_events WHERE event_id=?", (note_id,)).fetchone()[0] == 1)

            journal = TrainingJournal(root, "synthetic-journal", "conflict")
            journal.append("session_started", {"state": {"status": "running"}})
            scope = (journal.patient, journal.session)
            memory.sync_journal(*scope, root)
            journal.append("session_state", {"state": {"status": "resting"}})
            first = lines(journal.path)[0]
            append_raw(journal.path, {**first, "sequence": 3, "data": {"state": {"status": "finished"}}})
            try:
                memory.sync_journal(*scope, root)
            except ValueError as exc:
                offset = memory.db.execute("SELECT sequence FROM journal_offsets WHERE patient=? AND session=?", scope).fetchone()[0]
                record("conflicting_event_rolls_back_projection_and_offset", "different content" in str(exc) and
                       offset == 1 and memory.training_state(*scope)["status"] == "running")
            else:
                record("conflicting_event_rolls_back_projection_and_offset", False)

            journal = TrainingJournal(root, "synthetic-journal", "legacy")
            journal.append("session_started", {"state": {"status": "running"}})
            legacy = lines(journal.path)[0]
            legacy.pop("schema_version")
            legacy["sequence"] = 2
            journal.path.write_bytes(b"")
            append_raw(journal.path, legacy)
            recovered = TrainingJournal(root, journal.patient, journal.session)
            recovered.append("session_finished", {"state": {"status": "finished"}})
            scope = (journal.patient, journal.session)
            record("legacy_gap_import_continues_with_diagnostic", memory.sync_journal(*scope, root) ==
                   {"imported": 2, "sequence": 3, "legacy_missing_sequences": 1} and
                   memory.db.execute("SELECT count(*) FROM audit WHERE session=? AND event=?", (scope[1], "journal_legacy_sequence_gap")).fetchone()[0] == 1)
            record("legacy_gap_is_not_reported_twice", memory.sync_journal(*scope, root) == {"imported": 0, "sequence": 3})
            latest = lines(journal.path)[-1]
            append_raw(journal.path, {**latest, "sequence": 5})
            try:
                memory.sync_journal(*scope, root)
            except ValueError as exc:
                record("new_schema_rejects_sequence_gap", str(exc) == "Journal sequence gap")
            else:
                record("new_schema_rejects_sequence_gap", False)
        finally:
            memory.close()
    return {"synthetic": True, "api_calls": 0, "rows": rows,
            "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}}


def transition_recovery_probe():
    """Verify local decisions, durable state and historical reads of one transition."""
    from unittest.mock import patch
    from rehab_memory import RehabMemory, session_state_predicate
    from rehab_memory_reasoning import MemoryReasoner
    from rehab_training import TrainingSession

    rows = []

    def record(case, passed, **details):
        rows.append({"case": case, "passed": bool(passed), **details})

    with tempfile.TemporaryDirectory(prefix="stride_transition_probe_") as directory:
        root = Path(directory)
        scope = ("synthetic-transition", "s1")
        journal = TrainingJournal(root, *scope)
        training = TrainingSession({"duration_seconds": 600.0, "reference_seconds": 0.80})
        training.tick(100.0)
        with patch("rehab_training.time.time", return_value=10.0):
            journal.append("session_started", {"state": training.context()})
        training.observe({"cycle_id": "obs1", "circle": 1.4,
                          "foot_phases": {side: {"stance_seconds": .95} for side in ("left", "right")}})
        feedback = training.feedback("mild_fatigue", "fatigue-1")
        with patch("rehab_training.time.time", return_value=20.0):
            journal.append("patient_feedback", {**feedback, "state": training.context()})

        memory = RehabMemory(root / "memory.sqlite", clock=lambda: 60.0)
        try:
            receipt = memory.sync_journal(*scope, root)
            archived = memory.training_state(*scope)
            record("feedback_alone_restores_fatigue_and_proposal", receipt == {"imported": 2, "sequence": 2} and
                   archived["version"] == 1 and archived["fatigue_points"][0]["source_seconds"] == 100 and
                   archived["pending_duration_proposal"]["proposed_seconds"] == 500 and
                   archived["target_duration_seconds"] == 600, archive_version=archived["version"])

            before = json.dumps(training.context(), sort_keys=True)
            try:
                training.confirm_duration(actor="clinician", reason="复核训练", expected_version=1,
                                          persist=lambda event, state: None)
            except OSError:
                record("failed_confirmation_preserves_state_and_draft", before == json.dumps(training.context(), sort_keys=True))
            else:
                record("failed_confirmation_preserves_state_and_draft", False)

            writes = []

            def persist(event, after):
                writes.append((training.version, after["version"]))
                return journal.append("clinician_duration_confirmation", {**event, "state": after})

            with patch("rehab_training.time.time", return_value=30.0):
                accepted = training.confirm_duration(actor="clinician", reason="复核训练", expected_version=1, persist=persist)
            record("successful_confirmation_persists_once_before_activation", writes == [(1, 2)] and
                   accepted["target_duration_seconds"] == training.target_duration == 500 and training.version == 2)
            try:
                training.confirm_duration(actor="clinician", reason="重复确认", expected_version=1, persist=persist)
            except ValueError:
                record("repeated_confirmation_has_no_second_write", len(writes) == 1 and journal.sequence == 3)
            else:
                record("repeated_confirmation_has_no_second_write", False)

            receipt = memory.sync_journal(*scope, root)
            archived = memory.training_state(*scope)
            record("confirmation_alone_restores_duration_and_clears_draft", receipt == {"imported": 1, "sequence": 3} and
                   archived["target_duration_seconds"] == 500 and archived["version"] == 2 and
                   archived["pending_duration_proposal"] is None)

            with patch("rehab_training.time.time", return_value=40.0):
                journal.append("patient_feedback", {"kind": "not_tired", "feedback_id": "legacy-feedback"})
            memory.sync_journal(*scope, root)
            reasoner = MemoryReasoner(memory)
            timeline = [json.loads(reasoner._sessions(scope[0], at)[0]["text"]) for at in (15, 25, 35, 45)]
            record("historical_lookup_uses_feedback_and_confirmation_without_leaking_future",
                   [(entry["fatigue"]["first_seconds"], entry["duration_seconds"]) for entry in timeline]
                   == [(None, 600), (100.0, 600), (100.0, 500), (100.0, 500)], timeline=timeline)
            plan = memory.db.execute(f"EXPLAIN QUERY PLAN SELECT payload FROM training_events e WHERE e.patient=? "
                                     f"AND e.session=? AND {session_state_predicate('e.')} AND e.created<=? "
                                     "ORDER BY e.created DESC,e.rowid DESC LIMIT 1", (*scope, 35.0)).fetchall()
            record("historical_lookup_uses_transition_partial_index", any("training_state_transition_time" in row[3] for row in plan))

            journal.append("patient_feedback", {"kind": "rest", "state": None})
            try:
                memory.sync_journal(*scope, root)
            except ValueError:
                saved = memory.db.execute("SELECT sequence FROM journal_offsets WHERE patient=? AND session=?", scope).fetchone()[0]
                record("bad_transition_updates_neither_event_nor_state", saved == 4 and
                       memory.db.execute("SELECT count(*) FROM training_events WHERE patient=? AND session=?",scope).fetchone()[0] == 4 and
                       memory.training_state(*scope)["version"] == 2)
            else:
                record("bad_transition_updates_neither_event_nor_state", False)
        finally:
            memory.close()
    return {"synthetic": True, "api_calls": 0, "rows": rows,
            "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}}


def training_review_probe():
    """Two sessions with real graph/MCP and a separately confirmed historical record."""
    from langchain_core.messages import ToolMessage
    from rehab_memory_reasoning import compare_fatigue, fatigue_measurement
    from rehab_training import TrainingSession

    patient = "synthetic-review"
    conditions = {"exercise_mode": "treadmill", "workload": "demo", "assistance": "fixed-handrail",
                  "question_policy": "v1", "pre_session_fatigue": "not_tired"}
    rows = []

    def record(case, passed, **details):
        rows.append({"case": case, "passed": bool(passed), **details})

    def comparison_session(name, created, onset, origin):
        points = [] if onset is None else [{"kind": "mild_fatigue", "source_seconds": onset,
                                              "active_elapsed_seconds": onset, "response_origin": origin}]
        return {"id": name, "created": created, "conditions": conditions,
                "measurement": fatigue_measurement({"fatigue_points": points, "clock_available": True,
                                                    "active_elapsed_seconds": 300})}

    for case, first_origin, second_origin, onset, reasons, change in (
            ("censored_record_has_no_observed_origin", "prompted", None, None,
             ["no_fatigue_observed_is_a_lower_bound", "first_reported_fatigue_missing"], None),
            ("known_and_unknown_origins_are_not_a_known_mismatch", "prompted", None, 95, ["response_origin_unknown"], None),
            ("two_legacy_null_origins_do_not_match", None, None, 95, ["response_origin_unknown"], None),
            ("different_known_origins_still_abstain", "prompted", "spontaneous", 95, ["different_response_origins"], None),
            ("matching_known_origins_still_compare", "prompted", "prompted", 95, [], 20)):
        older = comparison_session("session:old", 1, 75, first_origin)
        newer = comparison_session("session:new", 2, onset, second_origin)
        result = compare_fatigue(newer, older)
        record(case, result["answerable"] == (change is not None) and result["reasons"] == reasons and
               result.get("change_seconds") == change, comparison=result)

    def create_session(root, name, onset, *, finished, comparison_conditions=conditions):
        journal = TrainingJournal(root, patient, name)
        training = TrainingSession({"duration_seconds": 300, "reference_seconds": .8,
                                    "comparison_context": comparison_conditions})
        journal.append("session_started", {"state": training.context()})
        sample = {"cycle_id": f"cycle-{name}", "circle": 1.3,
                  "foot_phases": {side: {"stance_seconds": .90} for side in ("left", "right")}}
        training.observe(sample, 2.0)
        journal.append("cycles", {"stream": "observation", "records": [sample]})
        training.tick(onset)
        fatigue = training.feedback("mild_fatigue")
        journal.append("patient_feedback", {**fatigue, "state": training.context()})
        if finished:
            training.tick(140)
            training.set_status("finished")
            journal.append("session_finished", {"state": training.context()})
        return journal, training

    with tempfile.TemporaryDirectory(prefix="stride_review_probe_") as directory:
        root = Path(directory)
        first_journal, first = create_session(root, "first", 75, finished=True)
        coach = RehabCoach(root)
        try:
            request = {"patient": patient, "session": "first", "command": "training_reviews"}
            pending = coach.dispatch(request)["pending"]
            record("draft_can_be_rebuilt_from_archived_end_without_a_coach_turn", len(pending) == 1 and
                   pending[0]["payload"]["fatigue"]["first_seconds"] == 75 and
                   "cycle-first" in pending[0]["evidence"] and coach.memory.completed_turns(patient, "first") == 0)
            draft = pending[0]
            approval = {**request, "command": "approve_training_review", "source_session": "first",
                        "memory_id": draft["id"], "source_event_id": draft["payload"]["source_event_id"]}
            record("pending_is_hidden_from_later_coach_recall", coach.memory.recall(patient, "second", "cycles") == [])
            for name, override in (("other_patient", {"patient": "other-patient"}),
                                   ("wrong_source_session", {"source_session": "second"}),
                                   ("wrong_terminal_version", {"source_event_id": "not-current"})):
                try:
                    coach.dispatch({**approval, **override})
                except ValueError:
                    record(name + "_cannot_approve", True)
                else:
                    record(name + "_cannot_approve", False)
            result = coach.dispatch(approval)
            again = coach.dispatch(approval)
            count = coach.memory.db.execute("SELECT count(*) FROM audit WHERE event='training_review_approved'").fetchone()[0]
            record("approval_is_audited_once_on_repeat", result["decision"] == "approved" and
                   again["decision"] == "already_approved" and count == 1 and not result["pending"])

            _, second = create_session(root, "second", 95, finished=False)
            seen = coach.run_turn({"patient": patient, "session": "second", "trigger": "patient_feedback",
                                   "mode": "demo", "training_context": second.context()})
            graph_state = coach.graph.get_state({"configurable": {"thread_id": thread_id(patient, "second")}}).values
            source_messages = [json.loads(message.content) for message in graph_state["messages"]
                               if isinstance(message, ToolMessage) and message.name == "get_confirmed_training_context"]
            record("next_session_receives_approved_summary_via_real_mcp", seen["backend"] == "offline_test_double" and
                   not seen["policy_violations"] and any(item["id"] == draft["id"]
                   for msg in source_messages for item in msg["confirmed"]))
            panel = coach.dispatch({**request, "session": "second"})
            comparison = panel["comparison"]
            record("matched_sessions_compare_recalled_evidence", comparison["answerable"] and comparison["change_seconds"] == 20 and
                   comparison["evidence_ids"] == ["session:first", "session:second"], comparison=comparison)
            create_session(root, "third", 130, finished=False, comparison_conditions={**conditions, "workload": "changed"})
            mismatch = coach.dispatch({**request, "session": "third"})["comparison"]
            record("changed_workload_abstains", not mismatch["answerable"] and
                   "different_comparison_conditions:workload" in mismatch["reasons"], comparison=mismatch)

            first_journal.append("session_finished", {"state": first.context()})
            replacement = coach.dispatch(request)["pending"][0]
            try:
                coach.dispatch(approval)
            except ValueError:
                record("previous_terminal_version_is_stale", replacement["id"] != draft["id"])
            else:
                record("previous_terminal_version_is_stale", False)
            coach.dispatch({**approval, "memory_id": replacement["id"], "source_event_id": replacement["payload"]["source_event_id"]})
            recalled = coach.memory.recall(patient, "second", "cycles")
            record("new_approved_version_replaces_old_review", [item["id"] for item in recalled] == [replacement["id"]])
        finally:
            coach.close()
    return {"synthetic": True, "api_calls": 0, "planner": "scripted test double, real LangGraph and MCP stdio",
            "rows": rows, "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}}


def next_duration_probe():
    """Reproduce a traceable next-session setup with local clinician actions."""
    from rehab_memory_reasoning import MemoryReasoner
    from rehab_training import TrainingSession

    patient, session = "synthetic-next-duration", "first"
    conditions = {"exercise_mode": "treadmill", "workload": "demo", "assistance": "rail",
                  "question_policy": "v1", "pre_session_fatigue": "not_tired"}
    config = {"duration_seconds": 300, "reference_seconds": .8, "comparison_context": conditions}
    rows = []

    def record(case, passed, **details):
        rows.append({"case": case, "passed": bool(passed), **details})

    def rejects(case, operation):
        try:
            operation()
        except ValueError:
            record(case, True)
        else:
            record(case, False)

    with tempfile.TemporaryDirectory(prefix="stride_next_duration_probe_") as directory:
        root = Path(directory)
        journal = TrainingJournal(root, patient, session)
        training = TrainingSession(config)
        journal.append("session_started", {"state": training.context()})
        training.tick(75)
        feedback = training.feedback("mild_fatigue")
        journal.append("patient_feedback", {**feedback, "state": training.context()})
        training.confirm_duration(actor="clinician", reason="synthetic review", expected_version=training.version,
                                  persist=lambda event, state: journal.append("clinician_duration_confirmation",
                                                                             {**event, "state": state}))
        training.set_status("finished")
        journal.append("session_finished", {"state": training.context()})
        coach = RehabCoach(root)
        try:
            scope = {"patient": patient, "session": session}

            def command(name, **args):
                return coach.dispatch({**scope, **args, "command": name})

            initial = command("training_reviews")
            record("unreviewed_summary_produces_no_plan", initial["next_duration"] is None and len(initial["pending"]) == 1)
            review = initial["pending"][0]
            result = command("approve_training_review", source_session=session, memory_id=review["id"],
                             source_event_id=review["payload"]["source_event_id"])
            plan = result["next_duration"]
            record("draft_reuses_exact_confirmed_duration_with_provenance", plan["status"] == "pending" and
                   plan["proposed_seconds"] == 255.0 and plan["source_training_version"] == 2 and
                   plan["approved_summary_id"] == review["id"] and bool(plan["confirmation_event_id"]))
            rejects("pending_plan_cannot_be_adopted", lambda: command("validate_next_duration", memory_id=plan["id"], conditions=conditions))
            rejects("another_patient_cannot_approve", lambda: command("approve_next_duration", patient="wrong", memory_id=plan["id"]))
            approval = command("approve_next_duration", memory_id=plan["id"])
            repeat = command("approve_next_duration", memory_id=plan["id"])
            record("approval_is_separate_and_idempotent", approval["decision"] == "approved" and repeat["decision"] == "already_approved" and
                   coach.memory.db.execute("SELECT count(*) FROM audit WHERE event='next_duration_plan_approved'").fetchone()[0] == 1)
            recalled = coach.memory.recall(patient, "second", "cycles")
            query = MemoryReasoner(coach.memory).retrieve(patient, "second", "当前训练目标", intent="current_plan")
            record("approved_setup_plan_is_not_a_current_target", all(x["id"] != plan["id"] for x in recalled) and not query["answerable"])
            rejects("different_workload_cannot_apply", lambda: command("validate_next_duration", memory_id=plan["id"],
                                                                     conditions={**conditions, "workload": "changed"}))
            pending = command("validate_next_duration", memory_id=plan["id"], conditions=conditions)["plan"]
            proposed = TrainingSession({**config, "duration_seconds": pending["proposed_seconds"]})
            app = {key: pending[key] for key in ("memory_id", "source_session", "source_event_id", "approved_summary_id",
                                                "confirmation_event_id", "source_training_version")}
            app.update(applied_seconds=proposed.target_duration, applied_training_version=proposed.version)
            mismatched = TrainingJournal(root, patient, "mismatched")
            mismatched.append("session_started", {"state": TrainingSession(config).context(), "plan_application": app})
            rejects("adoption_record_with_different_actual_target_is_rejected",
                    lambda: command("sync_journal", session="mismatched"))
            record("rejected_start_has_no_archived_state", coach.memory.training_state(patient, "mismatched") == {})
            second = TrainingJournal(root, patient, "second")
            second.append("session_started", {"state": proposed.context(), "plan_application": app})
            command("sync_journal", session="second")
            archived = coach.memory.training_state(patient, "second")
            record("actual_start_records_origin_and_applied_version", archived["target_duration_seconds"] == 255.0 and
                   archived["version"] == 0 and command("training_reviews", session="second")["next_duration"] is None,
                   source_version=app["source_training_version"], applied_version=app["applied_training_version"],
                   applied_seconds=app["applied_seconds"])
            rejects("used_plan_cannot_validate_again", lambda: command("validate_next_duration", memory_id=plan["id"], conditions=conditions))
            third = TrainingJournal(root, patient, "third")
            third.append("session_started", {"state": proposed.context(), "plan_application": app})
            rejects("duplicate_adoption_is_rejected_at_import", lambda: command("sync_journal", session="third"))
            record("second_adoption_does_not_create_session_state", coach.memory.training_state(patient, "third") == {})
        finally:
            coach.close()
    return {"synthetic": True, "api_calls": 0, "rows": rows,
            "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}}


def context_budget_probe():
    """Exercise accumulated tool results along the real LangGraph/MCP path."""
    from langchain_core.messages import AIMessage, ToolMessage, convert_to_openai_messages
    from langchain_core.utils.function_calling import convert_to_openai_tool

    budget = 24 * 1024
    cases = ("retain_latest_source", "reject_omitted_source", "oversized_current_input", "normal_control")
    patient = "synthetic-context-budget"
    session = "session-1"
    # Old searches bring back two long, independently keyed notes. A later query
    # targets one of them, so the returned source must retain its full sentence.
    first_note = "橘红路线：" + "此处为本次训练观察记录，" * 88 + "未见转向不稳。"
    final_note = "蓝紫路线：" + "此处为本次训练观察记录，" * 83 + "未见转向不稳。"

    class Planner:
        def __init__(self, case):
            self.case = case
            self.frames = []
            self.schemas = []

        def invoke(self, messages):
            wire_messages = convert_to_openai_messages(messages)
            size = len(json.dumps({"messages": wire_messages, "tools": self.schemas},
                                  ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            results = [message for message in messages if isinstance(message, ToolMessage)]
            delivered = [json.loads(message.content) for message in results if message.name == "search_training_memory"]
            frame = {"bytes": size, "omitted": sum(body.get("error") == "model_context_budget" for body in delivered),
                     "tool_results_preserve_call_ids": [result.tool_call_id for result in results] == [
                         call["id"] for message in messages if isinstance(message, AIMessage) for call in message.tool_calls],
                     "latest_quote_exact": any(item.get("text") == final_note for body in delivered[-1:] for item in body.get("evidence", []))}
            self.frames.append(frame)
            if not results:
                calls = [("get_recent_gait_summary", {}), ("get_confirmed_training_context", {})]
                if self.case in ("retain_latest_source", "reject_omitted_source"):
                    for query in ("橘红", "训练观察", "训练观察", "蓝紫"):
                        calls.append(("search_training_memory", {"query": query, "intent": "observation"}))
            else:
                target = {"retain_latest_source": "note:blue:0", "reject_omitted_source": "note:orange:0"}.get(self.case)
                calls = [("select_coaching_action", {"action": "explain_reference", "evidence_cycle_ids": [],
                          "memory_evidence_ids": [target] if target else [], "reason": "核对训练证据"})]
            return AIMessage(content="", tool_calls=[{"id": f"{len(self.frames)}-{i}", "name": name, "args": args}
                                                     for i, (name, args) in enumerate(calls)])

    rows = []
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="stride_context_budget_") as directory:
            root = Path(directory)
            journal = TrainingJournal(root, patient, session)
            journal.append("clinician_note", {"note_id": "orange", "text": first_note})
            journal.append("clinician_note", {"note_id": "blue", "text": final_note})
            planner = Planner(case)
            coach = RehabCoach(root, model=planner)
            planner.schemas = [convert_to_openai_tool(t) for t in coach.tools]
            try:
                state = {"status": "running", "reference_seconds": 0.8}
                if case == "oversized_current_input":
                    state["current_annotation"] = "保留当前上下文" * 2500
                result = coach.run_turn({"patient": patient, "session": session, "request_id": case, "mode": "deepseek",
                                         "training_context": state})
                raw = coach.memory.db.execute("SELECT raw FROM clinician_notes WHERE patient=? AND note_id=?", (patient, "blue")).fetchone()
                checks = {"bounded_model_inputs": all(row["bytes"] <= budget for row in planner.frames),
                          "tool_protocol_preserved": all(row["tool_results_preserve_call_ids"] for row in planner.frames),
                          "stored_source_preserved": raw and raw[0] == final_note}
                if case == "normal_control":
                    checks["normal_action_completes"] = result["action"] == "explain_reference" and not result["policy_violations"]
                elif case == "oversized_current_input":
                    checks["no_model_call_on_large_required_context"] = not planner.frames and result["failure"] == "model_context_budget"
                else:
                    checks["whole_latest_citation_delivered"] = bool(planner.frames and planner.frames[-1]["latest_quote_exact"])
                    checks["old_results_omitted"] = bool(planner.frames and planner.frames[-1]["omitted"])
                    if case == "retain_latest_source":
                        checks["retains_latest_action"] = result["action"] == "explain_reference" and not result["policy_violations"]
                    else:
                        checks["omitted_reference_cannot_explain"] = "memory_evidence_not_observed_by_model" in result["policy_violations"]
                rows.append({"case": case, "frames": planner.frames, "action": result["action"], "failure": result["failure"],
                             "policy_violations": result["policy_violations"], "context_budget": result.get("context_budget"),
                             "checks": checks, "passed": all(checks.values())})
            finally:
                coach.close()
    return {"synthetic": True, "api_calls": 0, "policy_version": POLICY_VERSION, "byte_budget": budget,
            "rows": rows, "summary": {"cases": len(rows), "passed": sum(row["passed"] for row in rows)}}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--synthetic-only", action="store_true", required=True)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--case-id", choices=[c[0] for c in CASES], help="Target one case without discarding an earlier failed round")
    probes = parser.add_mutually_exclusive_group()
    probes.add_argument("--fault-probe", dest="probe", action="store_const", const=fault_probe,
                        help="Offline deterministic evidence-delivery check, no key required")
    probes.add_argument("--note-probe", dest="probe", action="store_const", const=note_context_probe,
                        help="Offline source-context check for clinician note quotes")
    probes.add_argument("--retrieval-context-probe", dest="probe", action="store_const", const=retrieval_context_probe,
                        help="Offline check for complete contexts returned by retrieval")
    probes.add_argument("--assistance-search-probe", dest="probe", action="store_const", const=assistance_search_probe,
                        help="Offline check for colloquial assistance search under distractors")
    probes.add_argument("--context-budget-probe", dest="probe", action="store_const", const=context_budget_probe,
                        help="Offline check for whole-request context budget and evidence visibility")
    probes.add_argument("--journal-probe", dest="probe", action="store_const", const=journal_recovery_probe,
                        help="Offline write, restart and import checks using synthetic journals")
    probes.add_argument("--transition-probe", dest="probe", action="store_const", const=transition_recovery_probe,
                        help="Offline feedback and approval transaction recovery checks")
    probes.add_argument("--review-probe", dest="probe", action="store_const", const=training_review_probe,
                        help="Offline clinician approval and two-session evidence replay")
    probes.add_argument("--next-duration-probe", dest="probe", action="store_const", const=next_duration_probe,
                        help="Offline clinician review and tracked adoption of the next training duration")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.probe:
        result = args.probe()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False))
        if "summary" in result and result["summary"]["passed"] != result["summary"]["cases"]:
            raise SystemExit(1)
        return
    if not 1 <= args.limit <= 5:
        raise ValueError("Limit must be 1..5")
    config = settings()
    if not load_key():
        raise RuntimeError("missing_local_credential")
    report = {"synthetic": True, "evaluation_role": "directed_development_integration",
        "model": config["model"], "model_calls_per_case_limit": 4,
        "passing_means": "required source selection/abstention and bounded action, not natural-language medical correctness",
        "source_sha256": {name: hashlib.sha256(Path(__file__).parents[1].joinpath(name).read_bytes()).hexdigest()
                          for name in ("rehab_agent.py", "rehab_mcp.py", "rehab_memory_reasoning.py")}, "rows": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    selected = [case for case in CASES if args.case_id is None or case[0] == args.case_id][:args.limit]
    with tempfile.TemporaryDirectory(prefix="stride_live_memory_probe_") as directory:
        for case_id, query, expected_source in selected:
            folder = Path(directory) / case_id
            folder.mkdir()
            # Pass the existing protected credential to the isolated service without plaintext export.
            protected = DATA_DIR / "deepseek_key.dpapi"
            if protected.is_file():
                shutil.copyfile(protected, folder / protected.name)
            (folder / "model.json").write_text(json.dumps({"model": config["model"]}), encoding="utf-8")
            journal = TrainingJournal(folder, "synthetic-memory-probe", "current")
            journal.append("session_started", {"profile": {}, "state": {"status": "running"}})
            journal.append("clinician_note", {"note_id": "old_observation", "text": "仍需固定扶持，独立行走待复评。"})
            for i in range(18):
                journal.append("clinician_note", {"note_id": f"recent-{i:02}", "text": f"第{i}次信息归档完成。"})
            coach = RehabCoach(folder)
            started = time.monotonic()
            try:
                result = coach.run_turn({"patient": "synthetic-memory-probe", "session": "current",
                    "mode": "deepseek", "trigger": "memory_review", "patient_text": query,
                    "snapshot": {}, "training_context": {"status": "running"}})
                state = coach.graph.get_state({"configurable": {"thread_id": thread_id("synthetic-memory-probe", "current")}}).values
                calls = [call for message in state.get("messages", []) if message.type == "ai" for call in message.tool_calls]
                searches = [c["args"] for c in calls if c["name"] == "search_training_memory"]
                retrieved = state.get("retrieved_evidence", {})
                cited = result.get("memory_evidence_ids", [])
                source_ok = "note:old_observation:0" in cited if expected_source else not cited
                passed = (source_ok and result["backend"] == "deepseek" and not result["failure"]
                    and not result["policy_violations"] and bool(searches)
                    and result["action"] in ("observe", "ask_comfort", "request_clinician", "acknowledge_feedback"))
                row = {"case_id": case_id, "question": query, "expected_source": expected_source,
                    "passed": bool(passed), "backend": result["backend"], "failure": result["failure"],
                    "failure_http_status": result.get("failure_http_status"),
                    "action": result["action"], "reason": result["reason"], "cited_memory_ids": cited,
                    "policy_version": result["policy_version"],
                    "model_visible_memory_ids": result.get("model_visible_memory_ids", []),
                    "cited_sources_were_in_model_input": all(mid in result.get("model_visible_memory_ids", []) for mid in cited),
                    "policy_violations": result["policy_violations"], "model_calls": result["model_calls"],
                    "tool_calls": result["tool_calls"], "searches": searches, "last_retrieval": retrieved,
                    "trace": result["trace"], "elapsed_seconds": round(time.monotonic() - started, 3)}
            except Exception as exc:
                row = {"case_id": case_id, "passed": False, "error": type(exc).__name__}
            finally:
                coach.close()
            report["rows"].append(row)
            report["summary"] = {"cases": len(report["rows"]), "passed": sum(r["passed"] for r in report["rows"])}
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({k: row.get(k) for k in ("case_id", "passed", "failure", "model_calls", "searches")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
