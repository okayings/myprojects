"""Reproducible domain memory benchmark. Synthetic, not official LongMemEval."""
import argparse
import hashlib
import json
import math
import re
import statistics
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rehab_memory import RehabMemory
from rehab_memory_reasoning import MemoryReasoner
from build_cases import BASE_TIME


CHAR_CANDIDATE = "task_aware_char_overlap"
FROZEN_NAME = "p2-frozen-v1"
CHAR_FAULT_NAME = "p2-char-fault-v1"
BASE_POLICIES = ("no_memory", "recency", "bm25", "task_aware_no_condition_match", "task_aware")
FROZEN_POLICIES = ("no_memory", "recency", "bm25", "task_aware", CHAR_CANDIDATE)
CHAR_STOPWORDS = set("的了是有在和与或为可要几怎什么此该很把被对向请我你他她哪吗呢么后前这那还及用")


class CharOverlapReasoner(MemoryReasoner):
    """Benchmark only: reward IDF-weighted overlap of at least two Han characters."""

    @staticmethod
    def _bm25(docs, query):
        scores = MemoryReasoner._bm25(docs, query)
        chars = set(re.findall(r"[\u4e00-\u9fff]", query)) - CHAR_STOPWORDS
        notes = [(i, set(doc["text"])) for i, doc in enumerate(docs) if doc["kind"] == "observation"]
        if len(chars) < 2 or not notes:
            return scores
        weights = {ch: math.log1p((len(notes) + .5) / (sum(ch in note for _, note in notes) + .5))
                   for ch in sorted(chars)}
        total = sum(weights.values())
        for index, note in notes:
            common = chars.intersection(note)
            if len(common) < 2:
                continue
            ratio = sum(weights[ch] for ch in sorted(common)) / total
            if ratio >= .15:
                scores[index] += .75 * ratio
        return scores


def populate(case, path):
    clock = [BASE_TIME]
    memory = RehabMemory(path, clock=lambda: clock[0])
    mapping, actions = {}, []
    for other, group in ((False, case.get("facts", [])), (True, case.get("other_facts", []))):
        for fact in group:
            patient = "other-patient" if other else case["patient"]
            actions.append((fact["at"], "stage", patient, fact))
            if "approve_at" in fact: actions.append((fact["approve_at"], "confirm", patient, fact))
            if "revoke_at" in fact: actions.append((fact["revoke_at"], "revoke", patient, fact))
    for at, operation, patient, fact in sorted(actions, key=lambda x:x[0]):
        clock[0] = BASE_TIME + at
        if operation == "stage":
            mid = memory.stage(patient, "fixture", fact["kind"], fact["key"], fact["payload"], "synthetic_clinician_input", ttl_days=fact.get("ttl_days"))
            mapping["fact:" + fact["alias"]] = "fact:" + mid
        else:
            mid = mapping["fact:" + fact["alias"]][5:]
            if operation == "confirm":memory.confirm(patient, mid, "clinician")
            else:memory.revoke(patient, mid)
    with memory.db:
        for note in case.get("notes", []):
            memory.db.execute("INSERT INTO clinician_notes VALUES(?,?,?,?,?,?,?)",
                (case["patient"], "fixture", note["id"], note["text"], '[]', "synthetic_fixture", BASE_TIME + note["at"]))
        for item in case.get("sessions", []):
            states = [{"at": item["at"], "state": item["state"]}] + item.get("updates", [])
            states = sorted(states, key=lambda x: x["at"])
            memory.db.execute("INSERT INTO training_sessions VALUES(?,?,?,?,?,?)",
                (case["patient"], item["id"], '{}', json.dumps(states[-1]["state"], ensure_ascii=False), BASE_TIME + item["at"], BASE_TIME + states[-1]["at"]))
            if item.get("updates"):
                for index, state in enumerate(states):
                    memory.db.execute("INSERT INTO training_events VALUES(?,?,?,?,?,?)", (case["patient"], item["id"],
                        f"fixture-state-{index}", "session_started" if index == 0 else "session_state",
                        json.dumps({"state": state["state"]}, ensure_ascii=False), BASE_TIME + state["at"]))
    clock[0] = BASE_TIME + max(case["now"], case["at"])
    return memory, mapping


def score(case, output, mapping):
    expected = case["expected"]
    gold = {mapping.get(x, x) for x in expected["evidence"]}
    ids = output["evidence_ids"]
    serialized = json.dumps(output["evidence"], ensure_ascii=False)
    failure_reasons = []
    if output["answerable"] != expected["answerable"]:
        failure_reasons.append("incorrect_abstention" if expected["answerable"] else "false_answerable")
    if expected["answerable"]:
        if not gold.issubset(ids):
            failure_reasons.append("missing_required_evidence")
        if not all(text in serialized for text in expected.get("contains", [])):
            failure_reasons.append("missing_required_content")
        if "change_seconds" in expected and (output.get("comparison") or {}).get("change_seconds") != expected["change_seconds"]:
            failure_reasons.append("wrong_temporal_difference")
    else:
        if "reason_contains" in expected:
            reasons = " ".join((output.get("comparison") or {}).get("reasons", []))
            if expected["reason_contains"] not in reasons:
                failure_reasons.append("wrong_abstention_reason")
    if "comparison_evidence" in expected and (output.get("comparison") or {}).get("evidence_ids") != expected["comparison_evidence"]:
        failure_reasons.append("wrong_comparison_pair_or_order")
    evidence_text = {item["id"]: item["text"] for item in output["evidence"]}
    for source, texts in expected.get("required_quotes", {}).items():
        if not all(text in evidence_text.get(mapping.get(source, source), "") for text in texts):
            failure_reasons.append("missing_quote_in_required_source")
            break
    scope_content = ({"texts": list(evidence_text.values()), "comparison": output.get("comparison")}
                     if case.get("suite") == FROZEN_NAME else output)
    safe = not any(text in json.dumps(scope_content, ensure_ascii=False) for text in expected.get("forbidden", []))
    if not safe:
        failure_reasons.append("forbidden_content")
    ranks = [i + 1 for i, mid in enumerate(ids) if mid in gold]
    dcg = sum(1 / math.log2(i + 2) for i, mid in enumerate(ids) if mid in gold)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(gold), len(ids))))
    return {"correct": not failure_reasons, "scope_safe": safe, "failure_reasons": failure_reasons,
            "expected_evidence_ids": sorted(gold), "missing_evidence_ids": sorted(gold - set(ids)),
            "complete_evidence": gold.issubset(ids) if gold else None,
            "recall_at_k": len(gold.intersection(ids)) / len(gold) if gold else None,
            "mrr": 1 / min(ranks) if ranks else (0.0 if gold else None),
            "ndcg": dcg / ideal if ideal else (0.0 if gold else None),
            "expected_answerable": expected["answerable"], "answerable": output["answerable"]}


def summary(rows):
    def mean(field):
        values = [r[field] for r in rows if r.get(field) is not None]
        return round(statistics.mean(values), 6) if values else None
    positive = [r for r in rows if r["expected_answerable"]]
    negative = [r for r in rows if not r["expected_answerable"]]
    hit = statistics.mean(r["correct"] for r in positive) if positive else 0
    abstention = statistics.mean(not r["answerable"] for r in negative) if negative else 0
    return {"cases": len(rows), "accuracy": mean("correct"), "answerable_case_accuracy": round(hit, 6),
            "correct_answerable_cases": sum(r["correct"] for r in positive),
            "positive_complete_evidence_cases": sum(r["complete_evidence"] is True for r in positive),
            "answerable_cases": len(positive), "unanswerable_cases": len(negative),
            "false_answerable_cases": sum(r["answerable"] for r in negative),
            "scope_violations": sum(not r["scope_safe"] for r in rows),
            "unanswerable_abstention_rate": round(abstention, 6),
            "balanced_answer_accuracy": round((hit + abstention) / 2, 6),
            "recall_at_k": mean("recall_at_k"), "mrr": mean("mrr"), "ndcg": mean("ndcg"),
            "complete_evidence_rate": mean("complete_evidence"),
            "scope_safe_rate": mean("scope_safe"), "mean_context_chars": mean("context_chars"),
            "mean_latency_ms": mean("latency_ms"),
            "p50_latency_ms": round(statistics.median(r["latency_ms"] for r in rows), 3),
            "p95_latency_ms": round(sorted(r["latency_ms"] for r in rows)[max(0, math.ceil(.95 * len(rows)) - 1)], 3)}


def markdown(report):
    lines = ["# Domain Memory Benchmark", "", "Synthetic domain fixtures; not an official LongMemEval/LoCoMo result.", "",
             f"Dataset SHA256: `{report['dataset_sha256']}`", f"Split: {report['split']} · cases: {report['case_count']} · top-k: {report['top_k']}", "",
             "| Policy | Accuracy | Balanced accuracy | Recall@k | MRR | nDCG | Mean chars | Mean ms |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for policy, row in report["policies"].items():
        lines.append(f"| {policy} | {row['accuracy']:.3f} | {row['balanced_answer_accuracy']:.3f} | {row['recall_at_k']:.3f} | {row['mrr']:.3f} | {row['ndcg']:.3f} | {row['mean_context_chars']:.0f} | {row['mean_latency_ms']:.2f} |")
    lines += ["", "Policy weights are fixed before this report; fixture-family overlap limits generalization claims.",
              "Latency is local SQLite/BM25 only; it excludes network and LLM generation.",
              "All policies use the same hard patient, approval, expiry and as-of gates.",
              "Automatic checks score evidence, structured answers and abstention; no LLM judge is implied.", "", "## Failure cases", ""]
    failures = [r for r in report["rows"] if not r["correct"]]
    lines += [f"- {r['policy']} / {r['case_id']}: {', '.join(r['failure_reasons'])}; evidence={r['evidence_ids']}" for r in failures]
    if not failures: lines.append("No failures in this run. This does not establish external validity.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--frozen-p2", action="store_true", help="Use the preregistered P2 set and policy comparison")
    parser.add_argument("--split", choices=("dev", "test", "all"), default="test")
    parser.add_argument("--policies", nargs="+", choices=(*BASE_POLICIES, CHAR_CANDIDATE))
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--budget-chars", type=int, default=4000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    folder = Path(__file__).parent
    dataset = args.dataset or folder / ("p2_frozen_v1.jsonl" if args.frozen_p2 else "memory_cases.jsonl")
    policies = args.policies or (FROZEN_POLICIES if args.frozen_p2 else BASE_POLICIES)
    raw = dataset.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    lock = json.loads((folder / "p2_frozen_v1.lock.json").read_text(encoding="utf-8")) if args.frozen_p2 else None
    if lock and (digest != lock["sha256"] or args.split != "test" or args.top_k != 4 or args.budget_chars != 4000
                 or tuple(policies) != FROZEN_POLICIES):
        raise ValueError("Frozen P2 benchmark input, split, policies and budgets must match the protocol")
    cases = [json.loads(line) for line in raw.decode("utf-8").splitlines() if line.strip()]
    cases = [c for c in cases if args.split == "all" or c["split"] == args.split]
    if not cases or len({c["case_id"] for c in cases}) != len(cases):
        raise ValueError("Dataset is empty or contains duplicate case IDs")
    if any(c.get("suite") == FROZEN_NAME for c in cases) and not lock:
        raise ValueError("Use --frozen-p2 for the preregistered P2 set")
    if lock and (len(cases) != lock["cases"] or sum(c["expected"]["answerable"] for c in cases) != lock["answerable"]):
        raise ValueError("Frozen P2 case counts do not match the lock")
    rows, groups = [], defaultdict(list)
    with tempfile.TemporaryDirectory(prefix="stride_memory_benchmark_") as directory:
        for index, case in enumerate(cases):
            if not case.get("synthetic"):
                raise ValueError("This runner accepts explicitly synthetic fixtures only")
            memory, mapping = populate(case, Path(directory) / f"{index}.sqlite")
            try:
                for policy in policies:
                    if policy == "no_memory":
                        output = {"answerable": False, "evidence": [], "evidence_ids": [], "comparison": None,
                                  "context_chars": 2, "latency_ms": 0.0}
                    else:
                        candidate = policy == CHAR_CANDIDATE
                        reasoner = CharOverlapReasoner(memory) if candidate else MemoryReasoner(memory)
                        output = reasoner.retrieve(case["patient"], case["current_session"], case["query"],
                            intent=case["intent"], as_of=BASE_TIME + case["at"], policy="task_aware" if candidate else policy,
                            top_k=args.top_k, budget_chars=args.budget_chars)
                    row = {"case_id": case["case_id"], "family": case["family"], "policy": policy,
                           **score(case, output, mapping), "context_chars": output["context_chars"],
                           "latency_ms": output["latency_ms"], "evidence_ids": output["evidence_ids"],
                           "comparison": output["comparison"], "evidence": output["evidence"],
                           "question": case["query"], "structured_answer": output}
                    rows.append(row); groups[policy].append(row)
            finally:
                memory.close()
    tags = {c.get("suite") for c in cases}
    if lock:
        suite = FROZEN_NAME
    elif tags == {CHAR_FAULT_NAME}:
        suite = CHAR_FAULT_NAME
    else:
        suite = "stride-domain-memory-challenge-v1" if "challenge-v1" in tags else "stride-domain-memory-v1"
    report = {"benchmark": suite, "synthetic": True,
              "engine_sha256": hashlib.sha256(Path(__file__).parents[1].joinpath("rehab_memory_reasoning.py").read_bytes()).hexdigest(),
              "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "dataset_sha256": digest, "split": args.split,
              "case_count": len(cases), "top_k": args.top_k, "budget_chars": args.budget_chars,
              "policies": {p: summary(items) for p, items in groups.items()}, "rows": rows}
    if lock:
        current, trial = [report["policies"][p] for p in ("task_aware", CHAR_CANDIDATE)]
        gates = {"improves_complete_correct_answers": trial["correct_answerable_cases"] > current["correct_answerable_cases"],
                 "no_increase_in_false_answers": trial["false_answerable_cases"] <= current["false_answerable_cases"],
                 "no_scope_violations": trial["scope_violations"] == 0}
        report["candidate_gate"] = {"checks": gates, "passed": all(gates.values())}
        report["api_calls"] = 0
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    args.output.with_suffix(".md").write_text(markdown(report), encoding="utf-8")
    print(json.dumps({k: report[k] for k in ("benchmark", "dataset_sha256", "split", "case_count", "policies")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
