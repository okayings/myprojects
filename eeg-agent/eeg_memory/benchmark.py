from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from .workflow import Analysis, Resume, Revoke, open_lab


def _run_cases(root: Path, strategy: str) -> dict:
    rows = []
    with open_lab(root, recall=strategy) as lab:
        def write(thread: str, record: str, window: int, approve: bool = True):
            lab.analyze(Analysis(project="study", thread=thread, record=record, window_s=window, remember=True))
            response = lab.resume(Resume(project="study", thread=thread, approve=approve))
            return response["write"].get("revision")

        def score(
            case: str, expected_s: int, expected_memory: dict | None = None,
            record: str = "demo-a2", project: str = "study", override: int | None = None,
        ):
            start = perf_counter()
            result = lab.analyze(Analysis(project=project, thread=case, record=record, window_s=override))
            elapsed = round((perf_counter() - start) * 1000, 2)
            observed = result["recalled"] if override is None else None
            evidence = result["evidence"]
            rows.append({
                "case": case, "expected_window_s": expected_s, "actual_window_s": result["window_s"],
                "success": evidence is not None and evidence["end_s"] - evidence["start_s"] == expected_s,
                "expected_revision": expected_memory, "recalled": observed,
                "recall_hit": observed == expected_memory if expected_memory is not None else None,
                "irrelevant_recall": observed is not None and observed != expected_memory,
                "elapsed_ms": elapsed,
            })

        score("cold-start", 10)
        rev1 = write("initial", "demo-a", 20)
        score("cross-thread", 20, rev1)
        rev_b = write("other-profile", "demo-b", 30)
        score("wrong-montage-distractor", 20, rev1)
        score("other-montage", 30, rev_b, record="demo-b")
        rev2 = write("update", "demo-a", 25)
        score("newest-revision", 25, rev2)
        score("user-override", 12, override=12)
        write("decline", "demo-a", 40, approve=False)
        score("rejected-update", 25, rev2)
        score("different-project", 10, project="other")
        lab.revoke(Revoke(project="study", record="demo-a", expected_revision=2, operation="withdraw"))
        score("revoked-memory", 10)
        score("other-scope-after-revoke", 30, rev_b, record="demo-b")

    expects_recall = [row for row in rows if row["recall_hit"] is not None]
    return {
        "strategy": strategy,
        "success": sum(row["success"] for row in rows),
        "case_count": len(rows),
        "recall_at_1": sum(row["recall_hit"] for row in expects_recall) / len(expects_recall),
        "irrelevant_recall_count": sum(row["irrelevant_recall"] for row in rows),
        "median_local_run_ms": round(median(row["elapsed_ms"] for row in rows), 2),
        "cases": rows,
    }


def benchmark() -> dict:
    with TemporaryDirectory(prefix="eeg-memory-benchmark-") as directory:
        root = Path(directory)
        return {
            "dataset": "synthetic protocol reuse cases v1",
            "scoring": "measured window matches scenario answer; recall@1 on cases expecting reuse",
            "results": [_run_cases(root / strategy, strategy) for strategy in ("none", "latest", "scoped")],
        }
