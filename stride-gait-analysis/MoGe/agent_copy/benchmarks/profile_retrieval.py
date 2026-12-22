"""Bounded synthetic SQLite/BM25 scaling benchmark; never opens patient data."""
import argparse
import cProfile
import hashlib
import json
import math
import platform
import pstats
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rehab_memory import RehabMemory
from rehab_memory_reasoning import MemoryReasoner
from build_cases import BASE_TIME, session

QUERIES = (("observation", "医护对拐杖的观察是什么？"), ("fatigue_progress", "比较首次疲劳反馈变化"))


def populate(path, size):
    memory = RehabMemory(path, clock=lambda: BASE_TIME + 100000)
    digest = hashlib.sha256()
    def add(statement, values):
        digest.update(json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode())
        memory.db.execute(statement, values)
    with memory.db:
        for i in range(size):
            sid, mid, created = f"session-{i:06}", f"memory-{i:06}", BASE_TIME + i
            payload = json.dumps({"patient_report": "请保持简短提示", "ordinal": i}, ensure_ascii=False)
            add("INSERT INTO memories VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (mid, "synthetic-scale", sid, "preference",
                f"style-{i:06}", payload, "synthetic_fixture", "approved", created, BASE_TIME + 200000, 60, "clinician", '[]'))
            add("INSERT INTO memory_lifecycle(patient,memory_id,status,at,detail) VALUES(?,?,?,?,?)",
                ("synthetic-scale", mid, "approved", created, '{}'))
            note = "转弯需四脚拐杖，复评前保持陪护。" if i == 0 else "例行观察：训练记录已保存，等候核对。"
            add("INSERT INTO clinician_notes VALUES(?,?,?,?,?,?,?)", ("synthetic-scale", sid, f"note-{i:06}",
                note, '[]', "synthetic_fixture", created))
            state = session(sid, i, 70 + i % 20)["state"]
            for j in range(10):
                state = {**state, "active_elapsed_seconds": 300 + j}
                add("INSERT INTO training_events VALUES(?,?,?,?,?,?)", ("synthetic-scale", sid, f"event-{j:02}",
                    "session_state", json.dumps({"state": state}, ensure_ascii=False), created + j / 100))
            add("INSERT INTO training_sessions VALUES(?,?,?,?,?,?)", ("synthetic-scale", sid, '{}',
                json.dumps(state, ensure_ascii=False), created, created + .09))
    return memory, digest.hexdigest()


def semantic_hash(output):
    stable = {key: output[key] for key in ("intent", "evidence", "evidence_ids", "answerable", "comparison", "candidate_count")}
    return hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def run_size(size, repeats, folder):
    memory, fixture_hash = populate(folder / f"scale-{size}.sqlite", size)
    reasoner, rows = MemoryReasoner(memory), []
    try:
        for intent, query in QUERIES:
            elapsed, fingerprints, first_ms = [], set(), None
            for i in range(repeats + 1):
                start = time.perf_counter()
                output = reasoner.retrieve("synthetic-scale", "current", query, intent=intent, budget_chars=4000)
                duration = 1000 * (time.perf_counter() - start)
                fingerprints.add(semantic_hash(output))
                if i == 0: first_ms = duration
                else: elapsed.append(duration)
            if len(fingerprints) != 1:
                raise AssertionError("Identical queries changed their semantic result")
            # Counting is separate: tracing every SQL statement would bias baseline timing.
            counts = {"select": 0, "total": 0}
            def trace(statement):
                counts["total"] += 1
                counts["select"] += statement.lstrip().upper().startswith("SELECT")
            memory.db.set_trace_callback(trace)
            reasoner.retrieve("synthetic-scale", "current", query, intent=intent, budget_chars=4000)
            memory.db.set_trace_callback(None)
            profiler = cProfile.Profile()
            profiler.runcall(reasoner.retrieve, "synthetic-scale", "current", query, intent=intent, budget_chars=4000)
            phases = {}
            for (filename, line, name), (primitive, calls, own, cumulative, _) in pstats.Stats(profiler).stats.items():
                if name in ("_facts", "_notes", "_sessions", "_bm25", "tokenize"):
                    phases[name] = {"calls": calls, "cumulative_ms": round(cumulative * 1000, 3)}
            rows.append({"intent": intent, "candidates": output["candidate_count"],
                "answerable": output["answerable"], "semantic_sha256": next(iter(fingerprints)),
                "first_query_ms": round(first_ms, 3), "warm_samples": repeats,
                "warm_median_ms": round(statistics.median(elapsed), 3),
                "warm_p95_ms": round(sorted(elapsed)[math.ceil(.95 * len(elapsed)) - 1], 3),
                "sql_statement_counts_separate_run": counts, "profile_separate_run": phases})
    finally:
        memory.close()
    return {"records_per_kind": size, "state_events": size * 10, "fixture_sha256": fixture_hash, "queries": rows}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", type=int, nargs="+", default=[100, 1000, 5000])
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.sizes or any(not 1 <= n <= 10000 for n in args.sizes) or not 3 <= args.repeats <= 20:
        raise ValueError("Bounded synthetic sizes 1..10000 and repeats 3..20 are required")
    folder = Path(__file__).resolve().parents[1]
    report = {"synthetic": True, "fixture_version": "scale-v1", "python": platform.python_version(),
        "platform": platform.platform(), "timing_scope": "local retrieval including audit, excluding setup/network/LLM",
        "source_sha256": {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
                          for name in ("rehab_memory_reasoning.py", "rehab_memory.py")}, "sizes": []}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="stride_retrieval_scale_") as directory:
        for size in args.sizes:
            result = run_size(size, args.repeats, Path(directory))
            report["sizes"].append(result)
            args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
