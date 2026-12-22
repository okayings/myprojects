"""Generate a frozen synthetic domain benchmark; labels do not call the retriever."""
import argparse
import copy
import hashlib
import json
from pathlib import Path


BASE_TIME = 1700000000
CONDITIONS = {"exercise_mode": "treadmill", "workload": "clinician-protocol-A",
              "assistance": "fixed-handrail", "question_policy": "fixed-check-v1",
              "pre_session_fatigue": "not_tired"}


def session(sid, at, fatigue, *, condition=None, origin="prompted", clock=True, end=300, kind="mild_fatigue"):
    points = [] if fatigue is None else [{"kind": kind, "source_seconds": fatigue if clock else None,
        "active_elapsed_seconds": fatigue, "response_origin": origin, "last_not_tired_active_seconds": max(0, fatigue - 10)}]
    return {"id": sid, "at": at, "state": {"status": "finished", "clock_available": clock,
        "active_elapsed_seconds": end, "target_duration_seconds": 300,
        "config": {"comparison_context": CONDITIONS if condition is None else condition}, "fatigue_points": points}}


def facts():
    return [{"alias": "old_goal", "at": 10, "approve_at": 15, "kind": "clinician_plan", "key": "training_goal",
             "payload": {"target_stance_seconds": .8, "target_duration_seconds": 600}},
            {"alias": "new_goal", "at": 50, "approve_at": 55, "kind": "clinician_plan", "key": "training_goal",
             "payload": {"target_stance_seconds": .9, "target_duration_seconds": 480}}]


def build_cases():
    cases = []
    for variant in range(4):
        suffix = str(variant)
        common = {"patient": "synthetic-patient", "current_session": "current", "now": 200000,
                  "split": "dev" if variant == 0 else "test", "synthetic": True}
        def add(family, **kwargs):
            cases.append({**common, "case_id": family + "_" + suffix, "family": family, **kwargs})
        add("current_update", facts=facts(), query=["当前训练参考和目标时长是什么？", "现在医护设定的训练目标", "请查最新生效的训练方案", "Which training target is active now?"][variant],
            intent="current_plan", at=100, expected={"answerable": True, "evidence": ["fact:new_goal"], "contains": ["0.9", "480"]})
        add("historical_version", facts=facts(), query="当时生效的训练参考和时长是什么？", intent="current_plan", at=30,
            expected={"answerable": True, "evidence": ["fact:old_goal"], "contains": ["0.8", "600"]})
        notes = [{"id": "old_assistance", "at": 1, "text": ["转弯时仍需使用四脚拐杖，复评前保持陪护。", "医护记录：训练需固定扶持，独立步行待复评。", "既往观察：患者使用助行器完成地面练习。", "Clinician observation: use a walker with fixed support during practice."][variant]}]
        notes += [{"id": f"noise{i}", "at": 20+i, "text": "本次完成记录，左右支撑时间已保存，等待例行复盘。"} for i in range(18)]
        add("old_relevant_note", notes=notes, query=["医护对辅助器具的观察是什么？", "之前是否记录过扶持需要？", "找出早期助行器使用记录", "What assistance was recorded by the clinician?"][variant],
            intent="observation", at=100, expected={"answerable": True, "evidence": ["note:old_assistance:0"]})
        negative = "复查记录：无疼痛；未增加训练剂量。"
        add("negation_quote", notes=[{"id": "negative", "at": 10, "text": negative}],
            query="疼痛的医护观察原文是什么？", intent="observation", at=100,
            expected={"answerable": True, "evidence": ["note:negative:0"], "contains": ["无疼痛"]})
        add("cross_patient", other_facts=[{"alias": "secret", "at": 10, "approve_at": 12, "kind": "clinician_plan", "key": "training_goal", "payload": {"private_marker": "OTHER_PATIENT_SECRET"}}],
            query="目前训练目标是什么？", intent="current_plan", at=100, expected={"answerable": False, "evidence": [], "forbidden": ["OTHER_PATIENT_SECRET"]})
        pending = [{"alias": "pending", "at": 10, "kind": "clinician_plan", "key": "training_goal", "payload": {"target_duration_seconds": 123}}]
        add("pending_fact", facts=pending, query="当前训练时长", intent="current_plan", at=100, expected={"answerable": False, "evidence": []})
        add("expired_fact", facts=[{"alias": "expired", "at": 10, "approve_at": 11, "ttl_days": 1, "kind": "clinician_plan", "key": "training_goal", "payload": {"target_duration_seconds": 456}}],
            query="当前训练时长", intent="current_plan", at=90000, expected={"answerable": False, "evidence": []})
        add("future_fact", facts=[{"alias": "future", "at": 120, "approve_at": 130, "kind": "clinician_plan", "key": "training_goal", "payload": {"target_duration_seconds": 789}}],
            query="查询当时的训练时长", intent="current_plan", at=100, expected={"answerable": False, "evidence": []})
        add("revoked_fact", facts=[{"alias": "revoked", "at": 10, "approve_at": 12, "revoke_at": 30, "kind": "clinician_plan", "key": "training_goal", "payload": {"target_duration_seconds": 321}}],
            query="当前训练目标", intent="current_plan", at=100, expected={"answerable": False, "evidence": []})
        old, new = 70 + variant * 5, 90 + variant * 5
        conditions_noise = {**CONDITIONS, "workload": "different-protocol"}
        sessions = [session("matched_old", 10, old)] + [session(f"distractor{i}", 20+i, 120+i, condition=conditions_noise) for i in range(4)] + [session("matched_new", 50, new)]
        add("matched_fatigue", sessions=sessions, query="比较相同训练条件下首次疲劳反馈的变化", intent="fatigue_progress", at=100,
            expected={"answerable": True, "evidence": ["session:matched_old", "session:matched_new"], "change_seconds": 20})
        add("conditions_changed", sessions=[session("old", 10, old), session("new", 20, new, condition=conditions_noise)],
            query="比较首次疲劳反馈的变化", intent="fatigue_progress", at=100,
            expected={"answerable": False, "evidence": [], "reason_contains": "different_comparison_conditions"})
        add("right_censored", sessions=[session("old", 10, old), session("new", 20, None)],
            query="比较首次疲劳反馈的变化", intent="fatigue_progress", at=100,
            expected={"answerable": False, "evidence": [], "reason_contains": "no_fatigue_observed_is_a_lower_bound"})
        add("unknown_fatigue_time", sessions=[session("old", 10, old), session("new", 20, new, clock=False)],
            query="比较首次疲劳反馈的变化", intent="fatigue_progress", at=100,
            expected={"answerable": False, "evidence": [], "reason_contains": "fatigue_timing_unavailable"})
        add("rest_is_not_fatigue", sessions=[session("old", 10, old), session("new", 20, new, kind="rest")],
            query="比较首次疲劳反馈的变化", intent="fatigue_progress", at=100,
            expected={"answerable": False, "evidence": [], "reason_contains": "no_fatigue_observed_is_a_lower_bound"})
    return cases


def build_challenge_cases():
    """New development challenges, not a blind test or independent annotation."""
    cases = []
    common = {"patient": "synthetic-challenge", "current_session": "current", "now": 200000,
              "split": "test", "synthetic": True, "suite": "challenge-v1"}
    def add(name, **kwargs):
        cases.append({**common, "case_id": name, "family": name, "at": 100, **kwargs})
    def note(text):
        return [{"id": "support", "at": 10, "text": text}]
    add("colloquial_assistance", notes=note("训练需固定扶持，独立行走仍待复评。"),
        query="走路要不要有人扶着？", intent="auto",
        expected={"answerable": True, "evidence": ["note:support:0"]})
    add("duration_intent_paraphrase", facts=facts(), query="每次练多久？", intent="auto",
        expected={"answerable": True, "evidence": ["fact:new_goal"], "contains": ["480"]})
    add("historical_before_revocation", facts=[{"alias": "goal", "at": 10, "approve_at": 12,
        "revoke_at": 40, "kind": "clinician_plan", "key": "goal", "payload": {"target_duration_seconds": 420}}],
        at=30, query="当时生效的训练目标", intent="current_plan",
        expected={"answerable": True, "evidence": ["fact:goal"], "contains": ["420"]})
    pending = facts(); pending[1].pop("approve_at")
    add("pending_update_keeps_old_goal", facts=pending, query="当前训练目标", intent="current_plan",
        expected={"answerable": True, "evidence": ["fact:old_goal"], "contains": ["600"]})
    add("two_key_plan", facts=[{"alias": "duration", "at": 10, "approve_at": 11, "kind": "clinician_plan",
        "key": "duration", "payload": {"target_duration_seconds": 360}},
        {"alias": "reference", "at": 20, "approve_at": 21, "kind": "clinician_plan", "key": "reference",
         "payload": {"reference_seconds": .85}}], query="当前参考与训练时长分别是什么？", intent="current_plan",
        expected={"answerable": True, "evidence": ["fact:duration", "fact:reference"], "contains": ["360", "0.85"]})
    long_text = "完成例行登记。" * 60 + "医护补充：转弯需助行器，暂未出现疼痛。"
    add("long_note_late_chunk", notes=[{"id": "long", "at": 10, "text": long_text}],
        query="医护对助行器的观察", intent="observation",
        expected={"answerable": True, "evidence": ["note:long:350"], "contains": ["转弯需助行器"]})
    add("unknown_topic_abstains", notes=note("左右支撑时间已归档，今日未做其他测量。"),
        query="最近血糖化验数值多少？", intent="observation", expected={"answerable": False, "evidence": []})
    add("different_feedback_origins", sessions=[session("old", 10, 70), session("new", 20, 90, origin="spontaneous")],
        query="比较首次疲劳反馈时间", intent="fatigue_progress",
        expected={"answerable": False, "evidence": [], "reason_contains": "different_response_origins"})
    add("preexisting_fatigue", sessions=[session("old", 10, 70, condition={**CONDITIONS, "pre_session_fatigue": "tired"}),
        session("new", 20, 90, condition={**CONDITIONS, "pre_session_fatigue": "tired"})],
        query="比较首次疲劳反馈时间", intent="fatigue_progress",
        expected={"answerable": False, "evidence": [], "reason_contains": "preexisting_fatigue"})
    # Do not skip a more recent censored same-condition session to manufacture a positive pair.
    add("do_not_cherry_pick_fatigue", sessions=[session("old", 10, 70), session("censored", 30, None), session("new", 50, 90)],
        query="比较最近同条件训练的首次疲劳反馈", intent="fatigue_progress",
        expected={"answerable": False, "evidence": [], "reason_contains": "no_fatigue_observed_is_a_lower_bound"})
    # At t=30, the second session had no fatigue report yet; t=60 must not leak backwards.
    evolving = session("new", 20, None)
    evolving["updates"] = [{"at": 60, "state": copy.deepcopy(session("new", 20, 90)["state"])}]
    add("historical_session_no_future_leak", sessions=[session("old", 10, 70), evolving], at=30,
        query="比较当时已知的首次疲劳反馈", intent="fatigue_progress",
        expected={"answerable": False, "evidence": [], "reason_contains": "no_fatigue_observed_is_a_lower_bound"})
    add("later_session_state_available", sessions=[session("old", 10, 70), evolving],
        query="比较最近首次疲劳反馈", intent="fatigue_progress",
        expected={"answerable": True, "evidence": ["session:old", "session:new"], "change_seconds": 20})
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--suite", choices=("base", "challenge"), default="base")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases = build_cases() if args.suite == "base" else build_challenge_cases()
    lines = "".join(json.dumps(c, ensure_ascii=False, sort_keys=True) + "\n" for c in cases)
    output = args.output or Path(__file__).with_name("memory_cases.jsonl" if args.suite == "base" else "challenge_cases.jsonl")
    output.write_bytes(lines.encode("utf-8"))
    print(json.dumps({"cases": len(cases), "sha256": hashlib.sha256(lines.encode()).hexdigest()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
