"""Run a LongMemEval-S session retrieval audit on a pinned local dataset."""

import argparse
import codecs
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from rehab_memory_reasoning import MemoryReasoner


DATASET_REVISION = "98d7416c24c778c2fee6e6f3006e7a073259d48f"
DATASET_LFS_SHA256 = "d6f21ea9d60a0d56f34a05b609c79c88a451d2ae03597821ea3d5a9678c3a442"
PREFIX_LIMIT = 16 * 1024 * 1024
SAMPLE_COUNT = 24
TOP_K = 4
EVIDENCE_CUTOFFS = (TOP_K, 6, 8, 12)
RRF_CONSTANT = 60
POLICIES = ("recency", "session_bm25", "message_max_bm25", "rrf_bm25")


def read_prefix(path):
    with path.open("rb") as source:
        prefix = source.read(PREFIX_LIMIT)
    # A byte-range response can end in the middle of a UTF-8 code point.
    body = codecs.getincrementaldecoder("utf-8")().decode(prefix).lstrip()
    if not body.startswith("["):
        raise ValueError("Expected a LongMemEval-S JSON array")
    decoder = json.JSONDecoder()
    cursor = 1
    for index in range(SAMPLE_COUNT):
        while cursor < len(body) and body[cursor].isspace():
            cursor += 1
        if index:
            if body[cursor:cursor + 1] != ",":
                raise ValueError(f"Expected at least {SAMPLE_COUNT} complete samples")
            cursor += 1
            while cursor < len(body) and body[cursor].isspace():
                cursor += 1
        row, cursor = decoder.raw_decode(body, cursor)
        yield row


def read_full(path):
    with path.open("rb") as source:
        digest = hashlib.sha256()
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
        if digest.hexdigest() != DATASET_LFS_SHA256:
            raise ValueError("Full file SHA-256 differs from the published pinned revision")
        source.seek(0)
        if source.readline().strip() != b"[":
            raise ValueError("Expected a LongMemEval-S JSON array")
        # The pinned revision writes each row with four-space outer indentation.
        lines = []
        for line in source:
            ending = line.rstrip()
            if ending == b"]" and not lines:
                return
            if ending in (b"    },", b"    }"):
                lines.append(b"}")
                yield json.loads(b"".join(lines))
                lines.clear()
                continue
            lines.append(line)
        raise ValueError("Missing end of the full JSON array")


def rank_sessions(question, messages):
    """Receive only text and chronological order, without labels or IDs."""
    session_documents = [{"text": "\n".join(session)} for session in messages]
    message_documents = [{"text": content} for session in messages for content in session]
    session_scores = MemoryReasoner._bm25(session_documents, question)
    message_scores = MemoryReasoner._bm25(message_documents, question)
    max_scores = []
    offset = 0
    for session in messages:
        end = offset + len(session)
        max_scores.append(max(message_scores[offset:end], default=0.0))
        offset = end
    positions = range(len(messages))
    return {
        "recency": list(reversed(positions)),
        "session_bm25": sorted(positions, key=lambda index: (session_scores[index], index), reverse=True),
        "message_max_bm25": sorted(positions, key=lambda index: (max_scores[index], index), reverse=True),
    }


def fuse_session_rankings(session_order, message_order):
    """Fuse distinct session ranks, using whole-session order to break ties."""
    message_ranks = {session: rank for rank, session in enumerate(message_order, 1)}
    scores = {session: 1 / (RRF_CONSTANT + rank) + 1 / (RRF_CONSTANT + message_ranks[session])
              for rank, session in enumerate(session_order, 1)}
    return sorted(session_order, key=scores.__getitem__, reverse=True)


def evaluate_row(row):
    ids = row["haystack_session_ids"]
    messages = [[turn["content"] for turn in session] for session in row["haystack_sessions"]]
    if len(ids) != len(messages) or len(set(ids)) < TOP_K:
        raise ValueError(f"Invalid history for {row['question_id']}")
    gold = set(row["answer_session_ids"])
    abstention = row["question_id"].endswith("_abs")
    missing = gold.difference(ids)
    if abstention:
        scoring_status = "abstention"
    elif not gold or missing:
        scoring_status = "missing_evidence"
    else:
        scoring_status = "eligible"
    rankings = {policy: list(dict.fromkeys(ids[index] for index in ranked))
                for policy, ranked in rank_sessions(row["question"], messages).items()}
    rankings["rrf_bm25"] = fuse_session_rankings(rankings["session_bm25"], rankings["message_max_bm25"])
    source_chars = Counter()
    for session, turns in zip(ids, messages):
        source_chars[session] += sum(len(turn) for turn in turns)
    scores = {}
    for policy, ranked in rankings.items():
        gold_ranks = [rank for rank, session in enumerate(ranked, 1) if session in gold] if scoring_status == "eligible" else []
        found = {str(k): sum(rank <= k for rank in gold_ranks) if gold_ranks else None for k in EVIDENCE_CUTOFFS}
        scores[policy] = {"top_session_ids": ranked[:TOP_K], "evidence_found": found[str(TOP_K)],
            "first_complete_rank": max(gold_ranks, default=None), "evidence_found_by_k": found,
            "source_chars_by_k": {str(k): sum(source_chars[s] for s in ranked[:k]) for k in EVIDENCE_CUTOFFS}}
    return {"question_id": row["question_id"], "question_type": row["question_type"],
            "scoring_status": scoring_status, "history_sessions": len(ids), "gold_session_ids": sorted(gold),
            "missing_gold_session_ids": sorted(missing),
            "rankings": scores}


def aggregate(answerable):
    summary = {}
    gold_counts = [len(row["gold_session_ids"]) for row in answerable]
    for policy in POLICIES:
        matches = [row["rankings"][policy]["evidence_found"] for row in answerable]
        recalls = [match / gold for match, gold in zip(matches, gold_counts)]
        summary[policy] = {
            "hit_at_4_count": sum(match > 0 for match in matches),
            "all_evidence_at_4_count": sum(match == gold for match, gold in zip(matches, gold_counts)),
            "macro_session_recall_at_4": round(sum(recalls) / len(recalls), 6) if recalls else None,
        }
    return summary


def audit_cutoffs(answerable):
    audits = {}
    gold_counts = [len(row["gold_session_ids"]) for row in answerable]
    for policy in POLICIES:
        audits[policy] = {}
        rankings = [row["rankings"][policy] for row in answerable]
        for k in EVIDENCE_CUTOFFS:
            key = str(k)
            matches = [ranked["evidence_found_by_k"][key] for ranked in rankings]
            completed = sum(match == gold for match, gold in zip(matches, gold_counts))
            rankable = sum(gold <= k for gold in gold_counts)
            audits[policy][key] = {"all_evidence_count": completed, "rankable_count": rankable,
                "capacity_limited_count": len(answerable) - rankable, "ranking_miss_count": rankable - completed,
                "mean_source_chars": round(sum(ranked["source_chars_by_k"][key] for ranked in rankings) / len(rankings), 2)
                    if rankings else None}
    return audits


def run(path, full=False):
    rows = read_full(path) if full else read_prefix(path)
    series = []
    selected = hashlib.sha256(b"[")
    for row in rows:
        if series:
            selected.update(b",")
        rendered = json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        selected.update(rendered.encode("utf-8"))
        series.append(evaluate_row(row))
    selected.update(b"]")
    expected_count = 500 if full else SAMPLE_COUNT
    unique_count = len({row["question_id"] for row in series})
    if len(series) != expected_count or unique_count != expected_count:
        raise ValueError("Unexpected number of rows or unique question IDs")
    answerable = [row for row in series if row["scoring_status"] == "eligible"]
    groups = Counter(row["question_type"] for row in series)
    by_type = {}
    for question_type in sorted(groups):
        group = [row for row in answerable if row["question_type"] == question_type]
        by_type[question_type] = {"eligible": len(group), "summary": aggregate(group), "cutoff_audit": audit_cutoffs(group)}
    improvements, regressions = [], []
    for row in answerable:
        baseline = row["rankings"]["session_bm25"]["first_complete_rank"] <= TOP_K
        fused = row["rankings"]["rrf_bm25"]["first_complete_rank"] <= TOP_K
        if fused and not baseline:
            improvements.append(row["question_id"])
        elif baseline and not fused:
            regressions.append(row["question_id"])
    return {
        "mode": "public_session_retrieval_only",
        "dataset": "xiaowu0162/longmemeval-cleaned/longmemeval_s_cleaned.json",
        "dataset_revision": DATASET_REVISION,
        "published_dataset_lfs_sha256": DATASET_LFS_SHA256,
        "full_file_digest_verified": full,
        "selected_input_sha256": selected.hexdigest(),
        "sample": {"selection": "all_500_in_file_order" if full else "first_24_in_file_order", "top_k": TOP_K,
                   "history_session_count_range": [min(row["history_sessions"] for row in series),
                                                   max(row["history_sessions"] for row in series)],
                   "question_type_counts": dict(groups),
                   "scoring_status_counts": dict(Counter(row["scoring_status"] for row in series))},
        "summary": aggregate(answerable),
        "cutoff_audit": audit_cutoffs(answerable),
        "fusion_comparison_at_4": {"constant": RRF_CONSTANT, "baseline": "session_bm25",
            "rescued_question_ids": improvements, "regressed_question_ids": regressions},
        "by_type": by_type,
        "api_calls": 0,
        "questions": series,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Official JSON or its first 16 MiB downloaded locally")
    parser.add_argument("--full", action="store_true", help="Verify and evaluate all 500 official samples")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        report = run(args.input, full=args.full)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    rendered = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
        print(json.dumps(report["summary"], indent=2))
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
