"""Actual MCP stdio tool server (official mcp Python SDK). No stdout logging."""
import argparse
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from rehab_credentials import DATA_DIR
from rehab_memory import RehabMemory, gait_summary, normalize_snapshot
from rehab_training import assess_patient_state, propose_adjustment
from rehab_memory_reasoning import MemoryReasoner


def create_server(directory):
    memory = RehabMemory(Path(directory) / "memory.sqlite")
    reasoner = MemoryReasoner(memory)
    server = FastMCP("StrideRehabTools", log_level="ERROR")

    @server.tool()
    async def memory_recall(patient: str, session: str, trigger: str = "cycles", query: str = "") -> dict:
        """Read scoped confirmed facts and bounded historical gait/fatigue/clinical observations."""
        current = memory.training_state(patient, session)
        current["versions"] = current.get("versions", [])[-4:]
        current["activity_intervals"] = current.get("activity_intervals", [])[-4:]
        current["fatigue_points"] = [{k: p.get(k) for k in ("kind", "source_seconds", "active_elapsed_seconds", "occurred_at")}
                                     for p in current.get("fatigue_points", [])[-5:]]
        query = query or ("比较历史疲劳耐受变化" if trigger in ("patient_feedback", "session_end") else "当前训练目标和医护限制")
        retrieved = reasoner.retrieve(patient, session, query, budget_chars=3000)
        history = memory.history_context(patient)
        history.pop("clinical_observations", None)
        confirmed = [{**item, "evidence_id": f"fact:{item['id']}"}
                     for item in memory.recall(patient, session, trigger, budget=2500)]
        return {"confirmed": confirmed,
                "history": history, "current_training": current, "retrieved": retrieved}

    @server.tool()
    async def memory_search(patient: str, session: str, query: str, intent: str = "auto", as_of: float | None = None,
                            query_variants: list[str] | None = None) -> dict:
        """Task-aware search with bounded text rewrites and source checks for colloquial human assistance."""
        return reasoner.search(patient, session, query, intent=intent, as_of=as_of,
                               budget_chars=4000, query_variants=query_variants)

    @server.tool()
    async def memory_sync(patient: str, session: str) -> dict:
        """Import this patient's durable session journal without truncating cycle history."""
        return memory.sync_journal(patient, session, directory)

    @server.tool()
    async def patient_state_assess(snapshot: dict, training_context: dict) -> dict:
        """Compute cadence change and evidence summary. Never diagnose fatigue from a video."""
        evidence = normalize_snapshot(snapshot)
        return {"gait": gait_summary(evidence),
                "assessment": assess_patient_state(evidence["observations"], training_context)}

    @server.tool()
    async def patient_feedback_prompt(assessment: dict, training_context: dict) -> dict:
        """Check whether the coach can propose a fatigue question. The UI performs delivery."""
        denial = None
        if training_context.get("status") != "running":
            denial = "training_not_running"
        elif training_context.get("pending_question"):
            denial = "question_already_pending"
        elif assessment.get("ask_fatigue") is not True:
            denial = "trend_below_threshold_or_unavailable"
        ask = denial is None
        return {"ask_fatigue": ask, "denial_reason": denial, "delivery": "not_dispatched",
                "text": "最近脚步变慢了一些，您是否感到疲惫？" if ask else None,
                "buttons": ["not_tired", "mild_fatigue", "rest", "discomfort"],
                "evidence_cycle_ids": assessment.get("evidence_cycle_ids", [])}

    @server.tool()
    async def training_plan_propose(training_context: dict, feedback: str, recent_pair_mean: float | None = None) -> dict:
        """Bounded scoring adjustment and clinician-only duration draft after fatigue feedback."""
        return propose_adjustment(training_context, feedback, recent_pair_mean)

    @server.tool()
    async def clinician_note_extract(patient: str, session: str, note_id: str, items: list[dict]) -> dict:
        """Validate exact source quotes, restore sentence context and reject ambiguous matches; categories are topics."""
        return memory.extract_note(patient, session, note_id, items)

    @server.tool()
    async def patient_preference_propose(patient: str, session: str, key: str, report: str, interpretation: str, turn_id: str) -> dict:
        """Stage a reported communication preference; never approve it as a fact."""
        if key not in ("coaching_style", "preferred_encouragement") or not report:
            raise ValueError("Preference requires a patient report")
        mid = memory.stage(patient, session, "preference", key,
                          {"patient_report": report[:500], "proposed_interpretation": interpretation[:200]},
                          "patient_report_with_model_proposal", [turn_id])
        return {"memory_id": mid, "status": "pending"}

    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, default=DATA_DIR)
    args = parser.parse_args()
    create_server(args.directory).run(transport="stdio")
