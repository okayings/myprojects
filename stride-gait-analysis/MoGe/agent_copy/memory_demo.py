"""Synthetic memory and patient-feedback demonstrations for walkthroughs."""
import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "benchmarks"))
from build_cases import build_cases, BASE_TIME
from run_benchmark import populate
from rehab_memory_reasoning import MemoryReasoner
from rehab_memory import RehabMemory
from rehab_training import TrainingSession, TrainingJournal


def feedback_demo():
    """Exercise real local policy and durable memory; deliberately never invoke an LLM."""
    training = TrainingSession({"duration_seconds": 600, "reference_seconds": .8})
    training.tick(100)
    for index in range(3):
        training.observe({"cycle_id": "demo-" + str(index), "circle": 1.4,
            "foot_phases": {s: {"stance_seconds": .95, "swing_seconds": .45} for s in ("left", "right")}})
    stages = []
    def snapshot(stage):
        draft = training.pending_duration_proposal
        stages.append({"stage": stage, "version": training.version, "fatigue_reports": len(training.fatigue_points),
            "reference_seconds": training.reference, "target_duration_seconds": training.target_duration,
            "proposed_duration_seconds": draft["proposed_seconds"] if draft else None})
    with tempfile.TemporaryDirectory(prefix="stride_feedback_demo_") as directory:
        root = Path(directory)
        journal = TrainingJournal(root, "synthetic-demo", "walkthrough")
        journal.append("session_started", {"profile": {}, "state": training.context()})
        snapshot("before_feedback")
        event = training.feedback("mild_fatigue", "same-feedback-id")
        journal.append("patient_feedback", {**event, "state": training.context()})
        snapshot("after_local_feedback")
        duplicate = training.feedback("mild_fatigue", "same-feedback-id")
        snapshot("after_same_id_retransmission")
        training.confirm_duration(actor="clinician", reason="synthetic clinician review",
                                  expected_version=training.version,
                                  persist=lambda event, state: journal.append("clinician_duration_confirmation",
                                                                             {**event, "state": state}))
        snapshot("after_clinician_confirmation")
        memory = RehabMemory(root / "memory.sqlite")
        try:
            memory.sync_journal("synthetic-demo", "walkthrough", root)
            archived = memory.training_state("synthetic-demo", "walkthrough")
            archive = {"stored_version": archived["version"],
                "stored_target_seconds": archived["target_duration_seconds"],
                "stored_fatigue_reports": len(archived["fatigue_points"]),
                "repeat_sync_imported": memory.sync_journal("synthetic-demo", "walkthrough", root)["imported"]}
        finally:
            memory.close()
    return {"synthetic": True, "llm_called": False, "langgraph_checkpoint_created": False,
            "stages": stages, "duplicate_feedback_ignored": duplicate.get("duplicate") is True, "archive": archive}


def _closed_loop_once(directory, scenario):
    from langchain_core.messages import AIMessage, ToolMessage
    from rehab_agent import RehabCoach
    from rehab_credentials import DATA_DIR
    from rehab_memory import thread_id

    class SimulatedBalanceError(Exception):
        status_code = 402

    class ScriptedProvider:
        def __init__(self):
            self.attempts = 0

        def invoke(self, messages):
            self.attempts += 1
            if scenario == "timeout":
                raise TimeoutError("synthetic provider timeout")
            if scenario == "balance_402":
                raise SimulatedBalanceError("synthetic balance error")
            evidence = {msg.name: json.loads(msg.content) for msg in messages if isinstance(msg, ToolMessage)}
            if "search_training_memory" not in evidence:
                calls = [("get_recent_gait_summary", {}), ("get_confirmed_training_context", {}),
                         ("search_training_memory", {"query": "比较同条件的首次自报疲劳", "intent": "fatigue_progress"})]
            else:
                compared = evidence["search_training_memory"]["comparison"]
                approved = evidence["get_confirmed_training_context"]["confirmed"]
                ids = ["fact:" + item["id"] for item in approved if item["kind"] == "episode"] + compared["evidence_ids"]
                calls = [("select_coaching_action", {"action": "observe", "evidence_cycle_ids": [],
                         "memory_evidence_ids": ids, "reason": "核对已确认历史和两次自报疲劳来源"})]
            return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": f"call-{self.attempts}-{i}"}
                                                      for i, (name, args) in enumerate(calls)])

    scripted = ScriptedProvider() if scenario != "live" else None
    coach = RehabCoach(directory, model=scripted, provider_clock=lambda: 10.0,
                       credential_directory=DATA_DIR if scenario == "live" else directory)
    patient, first_id, next_id = "synthetic-walkthrough", "training-1", "training-2"
    conditions = {"exercise_mode": "treadmill", "workload": "demo-level", "assistance": "fixed-handrail",
                  "question_policy": "demo-v1", "pre_session_fatigue": "not_tired"}
    config = {"duration_seconds": 300, "reference_seconds": .8, "comparison_context": conditions}

    def call(command, session, **args):
        return coach.dispatch({"patient": patient, "session": session, "command": command, **args})

    def observe(session, journal):
        records = [{"cycle_id": f"{journal.session}-obs-{i}", "circle": 1.4,
                    "foot_phases": {s: {"stance_seconds": .95, "swing_seconds": .45} for s in ("left", "right")}}
                   for i in range(3)]
        for i, cycle in enumerate(records):
            session.observe(cycle, 1.4 * (i + 1))
        journal.append("cycles", {"stream": "observation", "records": records})
        return records

    try:
        first = TrainingSession(config)
        journal = TrainingJournal(directory, patient, first_id)
        journal.append("session_started", {"state": first.context()})
        observe(first, journal)
        first.tick(75)
        event = first.feedback("mild_fatigue")
        journal.append("patient_feedback", {**event, "state": first.context()})
        after_feedback = {"reference_seconds": round(first.reference, 2), "duration_seconds": first.target_duration,
                          "draft_seconds": first.pending_duration_proposal["proposed_seconds"], "version": first.version}
        first.confirm_duration(actor="clinician", reason="synthetic clinician review", expected_version=first.version,
                               persist=lambda decision, state: journal.append("clinician_duration_confirmation",
                                                                              {**decision, "state": state}))
        first.tick(120)
        first.set_status("finished")
        journal.append("session_finished", {"state": first.context()})

        pending = call("training_reviews", first_id)["pending"][0]
        hidden_before_approval = not coach.memory.recall(patient, next_id, "cycles")
        offer = call("approve_training_review", first_id, memory_id=pending["id"], source_session=first_id,
                     source_event_id=pending["payload"]["source_event_id"])["next_duration"]
        call("approve_next_duration", first_id, memory_id=offer["id"])
        plan = call("validate_next_duration", first_id, memory_id=offer["id"], conditions=conditions)["plan"]
        second = TrainingSession({**config, "duration_seconds": plan["proposed_seconds"]})
        journal = TrainingJournal(directory, patient, next_id)
        application = {key: plan[key] for key in ("memory_id", "source_session", "source_event_id",
            "approved_summary_id", "confirmation_event_id", "source_training_version")}
        application.update(applied_seconds=second.target_duration, applied_training_version=second.version)
        journal.append("session_started", {"state": second.context(), "plan_application": application})
        cycles = observe(second, journal)
        second.tick(95)
        feedback = second.feedback("mild_fatigue")
        journal.append("patient_feedback", {**feedback, "state": second.context()})
        request = {"request_id": "demo-review", "mode": "deepseek", "trigger": "memory_review",
                   "snapshot": {"observations": cycles}, "training_context": second.context(),
                   "patient_text": ("核对同等条件下两次首次自报疲劳。读取已确认历史，并用 fatigue_progress 检索。"
                                    "选择 observe，在 memory_evidence_ids 中提交已审核摘要的 evidence_id，"
                                    "以及比较结果 comparison.evidence_ids 中两次训练各自的来源 ID。")}
        result = call("turn", next_id, **request)
        checkpoint = coach.graph.get_state({"configurable": {"thread_id": thread_id(patient, next_id)}}).values
        comparison = call("training_reviews", next_id)["comparison"]
        archived = coach.memory.training_state(patient, next_id)
        sourced = ["fact:" + pending["id"], "session:" + first_id, "session:" + next_id]
        reported = {"reference_after_feedback": after_feedback, "first_confirmed_seconds": first.target_duration,
                    "next_applied_seconds": application["applied_seconds"], "source_version": application["source_training_version"],
                    "applied_version": application["applied_training_version"],
                    "second_archived_fatigue_seconds": archived["fatigue_points"][0]["source_seconds"],
                    "first_fatigue_seconds": comparison["measurements"][0]["first_seconds"],
                    "second_fatigue_seconds": comparison["measurements"][1]["first_seconds"],
                    "difference_seconds": comparison["change_seconds"], "comparison_evidence": comparison["evidence_ids"]}
        checks = {"fatigue_updates_reference_but_not_duration": after_feedback == {
                      "reference_seconds": .88, "duration_seconds": 300, "draft_seconds": 255.0, "version": 1},
                  "review_pending_is_hidden_from_next_recall": hidden_before_approval,
                  "next_start_uses_authorized_version": archived["target_duration_seconds"] == 255 and application["applied_training_version"] == 0,
                  "local_feedback_survives_provider_state": archived["fatigue_points"][0]["source_seconds"] == 95,
                  "two_session_comparison_is_derived_from_events": comparison["answerable"] and comparison["change_seconds"] == 20,
                  "graph_checkpoint_saved_separately": checkpoint.get("turn_id") == "demo-review"}
        if scenario in ("live", "scripted"):
            checks["model_action_passed_policy"] = not result["failure"] and not result["policy_violations"]
            checks["model_received_all_required_sources"] = set(sourced).issubset(result["model_visible_memory_ids"])
            checks["model_cited_all_required_sources"] = set(sourced).issubset(result.get("memory_evidence_ids", []))
            checks["model_selected_requested_observation_action"] = result["action"] == "observe"
        else:
            checks["provider_fault_returns_local_prompt"] = (result["backend"] == "rule_fallback" and
                result["action"] == "acknowledge_feedback" and bool(result["failure"]))
        if scenario == "balance_402":
            followup = call("turn", next_id, **{**request, "request_id": "demo-backoff"})
            checks["402_backoff_avoids_second_provider_attempt"] = (result["failure_http_status"] == 402 and
                followup["failure"] == "provider_backoff_active" and scripted.attempts == 1)
        return {"scenario": scenario, "provider": "DeepSeek" if scenario == "live" else "scripted_test_double",
                "local": reported, "checks": checks, "passed": all(checks.values()),
                "coach": {key: result.get(key) for key in ("action", "backend", "failure", "failure_http_status",
                    "model_calls", "tool_calls", "model_visible_memory_ids", "memory_evidence_ids", "policy_violations", "trace")},
                "api_calls": 0 if scripted else None,
                "simulated_provider_attempts": scripted.attempts if scripted else None}
    finally:
        coach.close()


def closed_loop_demo(live=False):
    scenarios = ("live",) if live else ("scripted", "timeout", "balance_402")
    with tempfile.TemporaryDirectory(prefix="stride_interview_p3_") as directory:
        rows = [_closed_loop_once(Path(directory) / scenario, scenario) for scenario in scenarios]
    local_consistent = all(row["local"] == rows[0]["local"] for row in rows)
    return {"synthetic": True, "live_requested": live, "api_call_cap": 4 if live else 0,
            "local_outcomes_match_across_scenarios": local_consistent if not live else None,
            "passed": local_consistent and all(row["passed"] for row in rows), "scenarios": rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", choices=("all", "old_note", "fatigue", "historical", "feedback", "closed_loop"), default="all")
    parser.add_argument("--live", action="store_true", help="For closed_loop only: opt into one real DeepSeek turn on synthetic data")
    parser.add_argument("--output", type=Path, help="Optional JSON record for closed_loop")
    args = parser.parse_args()
    if args.case == "closed_loop":
        report = closed_loop_demo(live=args.live)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        local = report["scenarios"][0]["local"]
        print(f"疲劳反馈：评分参考 0.80 → {local['reference_after_feedback']['reference_seconds']:.2f} 秒，训练仍 {local['reference_after_feedback']['duration_seconds']:.0f} 秒")
        print(f"医护确认：当次时长 {local['first_confirmed_seconds']:.0f} 秒；下次经确认采用 {local['next_applied_seconds']:.0f} 秒")
        print(f"同条件首报疲劳：{local['first_fatigue_seconds']:.0f} → {local['second_fatigue_seconds']:.0f} 秒，变化 {local['difference_seconds']:+.0f} 秒")
        display = {"scripted": "离线模型替身", "timeout": "模拟超时", "balance_402": "模拟 HTTP 402", "live": "真实 DeepSeek"}
        for row in report["scenarios"]:
            if row["passed"]:
                outcome = row["coach"]["failure"] or "证据和动作已校验"
            else:
                failed = ", ".join(name for name, passed in row["checks"].items() if not passed)
                outcome = f"未通过的检查 {failed}"
                if row["coach"]["failure"]:
                    outcome += f"（模型错误 {row['coach']['failure']}）"
            print(f"{display[row['scenario']]} · {'通过' if row['passed'] else '未通过'} · {outcome}")
        if not report["passed"]:
            raise SystemExit(1)
        return
    if args.live or args.output:
        parser.error("--live and --output only apply to --case closed_loop")
    if args.case in ("all", "feedback"):
        print(json.dumps(feedback_demo(), ensure_ascii=False, indent=2))
        if args.case == "feedback":
            return
    families = {"old_note": "old_relevant_note", "fatigue": "matched_fatigue", "historical": "historical_version"}
    chosen = families.values() if args.case == "all" else [families[args.case]]
    for case in build_cases():
        if case["family"] not in chosen or not case["case_id"].endswith("_1"):
            continue
        with tempfile.TemporaryDirectory(prefix="stride_memory_demo_") as directory:
            memory, _ = populate(case, Path(directory) / "memory.sqlite")
            try:
                print("\n问题：" + case["query"])
                print("来源：合成数据；SQLite + BM25 + 结构化条件匹配；本演示未调用LLM。")
                for policy in ("recency", "bm25", "task_aware"):
                    result = MemoryReasoner(memory).retrieve(case["patient"], case["current_session"], case["query"],
                        intent=case["intent"], as_of=BASE_TIME + case["at"], policy=policy, budget_chars=4000)
                    output = {"policy": policy, "answerable": result["answerable"],
                        "evidence_ids": result["evidence_ids"], "comparison": result["comparison"],
                        "quotes": [r["text"] for r in result["evidence"][:1]],
                        "context_chars": result["context_chars"]}
                    print(json.dumps(output, ensure_ascii=False, indent=2))
            finally:
                memory.close()


if __name__ == "__main__":
    main()
