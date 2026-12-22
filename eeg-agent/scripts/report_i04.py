"""Rebuild the I04 portable evidence summary from this machine's actual receipts."""
import hashlib
import json
from pathlib import Path
import re

from eeg_memory.delegation_store import TaskStore
from eeg_memory.memory_integration import create_memory_service


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main():
    root = Path(".run/i04")
    test_log = (root/"full-tests-final.txt").read_text(encoding="utf-8-sig")
    match = re.search(r"Ran (\d+) tests in ([\d.]+)s\s+OK",test_log)
    if not match:
        raise ValueError("Final full test suite did not pass")
    runs = []
    for filename in ("live-first.json","live-first-v2.json","live-next.json","live-baseline.json"):
        run = read(root/filename)
        receipts = [{"task_id":r["task_id"],"state":r["state"],"error":r.get("error"),
            "provider_id":(r["receipt"] or {}).get("id"),"model":(r["receipt"] or {}).get("model"),
            "usage":(r["receipt"] or {}).get("usage")} for r in run["model_receipts"]]
        memory_reads = []
        for call in run["calls"]:
            if call["capability"] == "read_experience":
                memory_reads.append({"task_id":call["task_id"],"state":call["state"],
                    "query":json.loads(call["payload"]),"result":json.loads(call["output"]) if call["output"] else None})
        runs.append({"source_file":str(root/filename),"sha256":hashlib.sha256((root/filename).read_bytes()).hexdigest(),
            **{k:run[k] for k in ("thread","status","model_calls","tool_calls","local_cost_micro_usd","predictions")},
            "tasks":[{"task_id":t["task_id"],"role":t["envelope"]["agent_role"],"state":t["state"],
                      "capabilities":t["envelope"]["allowed_capabilities"]} for t in run["tasks"]],
            "role_tool_sequences":{t["task_id"]:[c["capability"] for c in run["calls"] if c["task_id"]==t["task_id"]]
                                   for t in run["tasks"] if t["task_id"]!="root"},
            "memory_reads":memory_reads,"memory_events":[e for e in run["events"] if e["kind"].startswith("memory")],
            "receipts":receipts})
    integration = read(root/"integration-final.json")
    metrics = []
    for qlang,clang in (("en","en"),("zh","zh"),("zh","en")):
        group = [r for r in integration["retrieval"] if (r["query_language"],r["corpus_language"])==(qlang,clang)]
        metrics.append({"query_language":qlang,"corpus_language":clang,"queries":len(group),
                        "top1_hits":sum(r["top1"] for r in group),"top3_hits":sum(r["top3"] for r in group)})
    direct = {"emo-001":read(".run/i03/direct-prediction.json"),"emo-002":read(".run/i03/direct-emo-002.json")}
    differences = [{"thread":run["thread"],"record_id":prediction["record_id"],
        "absolute_difference":abs(prediction["positive_probability"]-direct[prediction["record_id"]]["positive_probability"]),
        "same_input_sha256":prediction["input_sha256"]==direct[prediction["record_id"]]["input_sha256"]}
        for run in runs for prediction in run["predictions"]]
    service = create_memory_service(root/"memos.json",TaskStore(root/"live/delegation"))
    memories = [{"event":r["event"].model_dump(mode="json"),"state":r["state"],
                 "index":service.store.index_rows(r["memory_id"])} for r in service.store.all("i03-live")]
    service.backend.close()
    evidence = {"date":"2026-12-03","purpose":"Agent experience lifecycle/integration, not EEG classifier training",
        "tests":{"count":int(match[1]),"seconds":float(match[2]),"log":str(root/"full-tests-final.txt")},
        "fixtures":"Offline tests are explicitly named offline-memory-index-fixture; real backend checks below use MemOS core.",
        "dependencies":read("support/memos/runtime-lock.json"),"embedding":read("support/memos/embedding-manifest.json"),
        "embedding_upstream_provenance":read("support/memos/embedding-provenance.json"),
        "local_file_audit":read(root/"audit.json"),
        "embedding_note":"Mirror bytes verified against frozen upstream Git blob SHA1/LFS SHA256; runtime remote loading disabled.",
        "model_calls":sum(r["model_calls"] for r in runs),"local_cost_micro_usd":sum(r["local_cost_micro_usd"] for r in runs),
        "cost_basis":"Peak-rate local estimates; includes failed first run and schema retries, not a provider invoice.",
        "runs":runs,"direct_comparisons":differences,"retrieval_smoke_metrics":metrics,
        "retrieval_caveat":"Three queries per group, same small designed corpus, stateful ranking and no held-out set; not general benchmark scores.",
        "real_memos_checks":integration,"memories":memories,
        "operator_note":"Correction/approval in the isolated verification corpus is an explicit test-driver action, not a real clinician approval.",
        "privacy":"Local text embedding/index. Selected snippets/source references go to DeepSeek; raw EEG, source paths and true labels do not.",
        "limits":["Upstream health.ok=false because internal LLM is intentionally unavailable; embedding/capture/retrieval are verified separately.",
                  "No measured task-success improvement or statistically controlled efficiency claim.",
                  "UI, real-time clinician updates, acquisition, web/report tools and new memory MCP exposure remain pending."]}
    destination = Path("docs/iterations/I04-memory/EVIDENCE.json")
    destination.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps({"tests":evidence["tests"],"model_calls":evidence["model_calls"],
                      "local_cost_micro_usd":evidence["local_cost_micro_usd"],"retrieval":metrics}))


if __name__ == "__main__":
    main()
