"""Query-only DeepSeek reformulation evaluated on synthetic frozen fixtures.

The rewriter sees no records, gold answers, retrieval scores or patient data.
--rewrite-cache replays exactly the same generated variants without API calls.
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
from rehab_credentials import load_key, settings
from rehab_memory_reasoning import MemoryReasoner
from build_cases import build_challenge_cases, BASE_TIME
from run_benchmark import populate, score
from evaluate_answers import parse_json

PROMPT = """将用户的步态康复记忆查询等义改写为便于文字检索的常用表达。
只根据问题改写，不回答问题，不推断患者事实，不改变疾病、部位、数值、否定或询问目的。
最多两个简短改写。只输出JSON：{"queries":["改写1","改写2"]}。"""


def cases():
    result = build_challenge_cases()
    common = {"patient": "synthetic-rewrite", "current_session": "current", "now": 200000,
        "at": 100, "intent": "observation", "synthetic": True, "split": "dev"}
    for name, query, note, answerable in (
        ("helping_hand", "我是不是得让别人搭把手才行？", "医护观察：需一人扶持完成步行，独立行走待复评。", True),
        ("english_holding", "Can he ambulate without someone holding him?", "医护观察：需固定扶持，独立行走待复评。", True),
        ("cane_negation", "拐杖是不是已经能扔掉了？", "仍需使用助行器，未获独立行走许可。", True),
        ("unknown_glucose", "病人的空腹血糖具体多少？", "训练记录已归档。", False),
        ("unknown_medicine", "平时吃的降压药一天几颗？", "完成步态观察记录。", False),
        ("unknown_temperature", "体温昨天是多少度？", "训练记录已归档。", False)):
        result.append({**common, "case_id": name, "family": name, "query": query,
            "notes": [{"id": name, "at": 10, "text": note}],
            "expected": {"answerable": answerable, "evidence": [f"note:{name}:0"] if answerable else []}})
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rewrite-cache", type=Path)
    args = parser.parse_args()
    data = cases()
    data_hash = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    cached = None
    if args.rewrite_cache:
        cache = json.loads(args.rewrite_cache.read_text(encoding="utf-8"))
        if cache["dataset_sha256"] != data_hash:
            raise ValueError("Rewrite cache belongs to a different dataset")
        cached = {r["case_id"]: r for r in cache["rows"]}
    client = None
    config = settings()
    report = {"synthetic": True, "evaluation_role": "development_not_blind_test", "dataset_sha256": data_hash,
        "model": config["model"], "rewriter_input": "question_only", "prompt": PROMPT,
        "engine_sha256": hashlib.sha256(Path(__file__).parents[1].joinpath("rehab_memory_reasoning.py").read_bytes()).hexdigest(),
        "api_calls": 0, "rows": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stride_rewrite_eval_") as directory:
        for index, case in enumerate(data):
            memory, mapping = populate(case, Path(directory) / f"{index}.sqlite")
            try:
                engine = MemoryReasoner(memory)
                primary = engine.retrieve(case["patient"], case["current_session"], case["query"],
                    intent=case["intent"], as_of=BASE_TIME + case["at"], budget_chars=4000)
                started = time.perf_counter()
                row = {"case_id": case["case_id"], "question": case["query"], "variants": [],
                       "rewrite_generation_ms": None, "rewrite_source": None}
                if primary["intent"] in ("observation", "constraints") and not primary["evidence"]:
                    try:
                        if cached is not None:
                            row["rewrite_source"] = "cached"
                            row.update({k: cached[case["case_id"]][k] for k in ("variants", "rewrite_raw", "usage")
                                        if k in cached[case["case_id"]]})
                        else:
                            if client is None:
                                from langchain_deepseek import ChatDeepSeek
                                key = load_key()
                                if not key: raise RuntimeError("missing_credential")
                                client = ChatDeepSeek(model=config["model"], api_key=key, api_base=config["base_url"],
                                    temperature=0, max_tokens=180, timeout=12, max_retries=0,
                                    extra_body={"thinking": {"type": "disabled"}})
                            from langchain_core.messages import SystemMessage, HumanMessage
                            report["api_calls"] += 1
                            rewrite_started = time.perf_counter()
                            response = client.invoke([SystemMessage(content=PROMPT), HumanMessage(content=case["query"])])
                            row.update(rewrite_source="live", rewrite_generation_ms=round(1000 * (time.perf_counter() - rewrite_started), 3))
                            row.update(rewrite_raw=response.content, usage=response.usage_metadata)
                            row["variants"] = parse_json(response.content).get("queries", [])
                    except Exception as exc:
                        row["rewrite_error"] = type(exc).__name__
                try:
                    output = engine.search(case["patient"], case["current_session"], case["query"],
                        intent=case["intent"], as_of=BASE_TIME + case["at"], query_variants=row["variants"])
                except ValueError as exc:
                    row["rewrite_error"] = type(exc).__name__
                    output = primary
                row.update(before=score(case, primary, mapping), after=score(case, output, mapping), result=output)
                row["case_ms_after_primary_retrieval"] = round(1000 * (time.perf_counter() - started), 3)
                report["rows"].append(row)
            finally:
                memory.close()
            report["summary"] = {"cases": len(report["rows"]), "before_correct": sum(r["before"]["correct"] for r in report["rows"]),
                "after_correct": sum(r["after"]["correct"] for r in report["rows"]), "api_calls": report["api_calls"]}
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps({"case_id": case["case_id"], "before": row["before"]["correct"], "after": row["after"]["correct"]}), flush=True)
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
