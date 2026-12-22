"""Prepare blinded synthetic answer review and score user-entered labels.

No model calls, no auto labels and no inference that an empty form was reviewed.
Keep the mapping key aside until annotation is complete.
"""
import argparse
import hashlib
import json
import random
from collections import defaultdict
from datetime import datetime
from pathlib import Path

RUBRIC = "memory-correct-grounded-v1"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def prepare(source, folder, seed=17):
    report, digest = read(source), hashlib.sha256(source.read_bytes()).hexdigest()
    if not report.get("synthetic") or not 1 <= len(report.get("rows", [])) <= 100:
        raise ValueError("Requires a bounded synthetic answer report")
    if any((folder / name).exists() for name in ("packet.md", "labels.json", "mapping.key.json")):
        raise FileExistsError("Existing review files are preserved; choose a new output directory")
    order = list(range(len(report["rows"])))
    random.Random(seed).shuffle(order)
    labels, mapping = [], {}
    text = ["# 记忆问答人工复核", "", f"Rubric: {RUBRIC}", "",
        "先独立填写labels.json，再查看mapping.key.json和模型裁判。策略名与裁判结论已从本材料移除。",
        "correct：按金标准要求，是否完成用户任务？grounded：是否仅根据实际收到的证据作答？",
        "缺证据而合理拒答，可以correct=false、grounded=true。引用ID存在不能代替内容核查。",
        "不确定时填uncertain并写原因；空值表示尚未标注。金标准也是合成标签，发现标签问题请注明。", ""]
    for number, index in enumerate(order, 1):
        row = report["rows"][index]
        item_id = "R" + hashlib.sha256(f"{digest}:{seed}:{number}".encode()).hexdigest()[:10]
        mapping[item_id] = index
        labels.append({"item_id": item_id, "correct": None, "grounded": None, "comment": ""})
        actual = row.get("reader_input", {}).get("structured", {}).get("evidence", [])
        gold = row.get("judge_input", {})
        payload = {"question": row.get("reader_input", {}).get("question"),
            "answer": row.get("answer"), "actual_provided_evidence": actual,
            "gold_requirements": gold.get("gold_requirements"), "gold_evidence": gold.get("gold_evidence"),
            "gold_comparison": gold.get("gold_comparison"), "generation_error": row.get("error")}
        text += [f"## {number}. {item_id}", "", "```json", json.dumps(payload, ensure_ascii=False, indent=2), "```", ""]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "packet.md").write_text("\n".join(text), encoding="utf-8")
    common = {"rubric": RUBRIC, "source_sha256": digest}
    write(folder / "labels.json", {**common, "reviewer_id": None, "completed_at": None, "items": labels})
    write(folder / "mapping.key.json", {**common, "seed": seed, "item_to_source_index": mapping})
    return {"prepared": len(labels), "labelled": 0, "folder": str(folder)}


def agreement(pairs):
    if not pairs:
        return {"n": 0, "agreement": None, "kappa": None}
    count = len(pairs)
    observed = sum(a == b for a, b in pairs) / count
    human_positive = sum(a for a, _ in pairs) / count
    judge_positive = sum(b for _, b in pairs) / count
    chance = human_positive * judge_positive + (1 - human_positive) * (1 - judge_positive)
    return {"n": count, "agreement": observed,
            "kappa": (observed - chance) / (1 - chance) if chance < 1 else None}


def score(source, labels_path, key_path):
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    report, labels, key = read(source), read(labels_path), read(key_path)
    if any(x.get("source_sha256") != source_hash or x.get("rubric") != RUBRIC for x in (labels, key)):
        raise ValueError("Source hash/rubric mismatch; labels cannot be applied to a different run")
    mapping, items = key["item_to_source_index"], labels["items"]
    ids = [x["item_id"] for x in items]
    if len(set(ids)) != len(ids) or set(ids) != set(mapping):
        raise ValueError("Duplicate, missing or unknown review IDs")
    any_labels = False
    for item in items:
        if not all(name in item for name in ("correct", "grounded")):
            raise ValueError("Each item requires correct and grounded labels")
        for name in ("correct", "grounded"):
            value = item.get(name)
            if value is not None and type(value) is not bool and value != "uncertain":
                raise ValueError("Labels must be true, false, null or uncertain")
            any_labels |= value is not None
        if not isinstance(item.get("comment", ""), str):
            raise ValueError("Review comment must be text")
    if any_labels:
        if not isinstance(labels.get("reviewer_id"), str) or not labels["reviewer_id"].strip():
            raise ValueError("Enter the actual reviewer ID before scoring labels")
        if not isinstance(labels.get("completed_at"), str):
            raise ValueError("Enter an ISO review timestamp")
        if datetime.fromisoformat(labels["completed_at"]).tzinfo is None:
            raise ValueError("Review timestamp needs a timezone")
    groups, pairs, disagreements = defaultdict(list), defaultdict(list), []
    for item in items:
        row = report["rows"][mapping[item["item_id"]]]
        groups[row["policy"]].append(item)
        for name in ("correct", "grounded"):
            human, judge = item[name], row.get("judge", {}).get(name)
            if type(human) is bool and type(judge) is bool:
                pairs[name].append((human, judge))
                if human != judge:
                    disagreements.append({"item_id": item["item_id"], "dimension": name,
                        "human": human, "judge": judge, "comment": item.get("comment", "")})
    summary = {}
    for policy, group in groups.items():
        summary[policy] = {"items": len(group)}
        for name in ("correct", "grounded"):
            completed = [x[name] for x in group if type(x[name]) is bool]
            summary[policy][name] = {"labelled": len(completed), "positive_rate": sum(completed) / len(completed) if completed else None,
                "uncertain": sum(x[name] == "uncertain" for x in group)}
    return {"rubric": RUBRIC, "source_sha256": source_hash,
        "status": "labels_present" if any_labels else "unlabelled", "reviewer_id": labels.get("reviewer_id"),
        "complete_items": sum(all(type(x[n]) is bool for n in ("correct", "grounded")) for x in items),
        "human_labels_are_user_entered_not_independently_authenticated": True,
        "summary": summary, "human_judge_agreement": {name: agreement(pairs[name]) for name in ("correct", "grounded")},
        "disagreements": disagreements}


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("prepare")
    create.add_argument("--source", type=Path, required=True)
    create.add_argument("--output-dir", type=Path, required=True)
    evaluate = sub.add_parser("score")
    for name in ("source", "labels", "key", "output"):
        evaluate.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        print(json.dumps(prepare(args.source, args.output_dir), ensure_ascii=False))
    else:
        result = score(args.source, args.labels, args.key)
        write(args.output, result)
        print(json.dumps({"status": result["status"], "human_judge_agreement": result["human_judge_agreement"]}))


if __name__ == "__main__":
    main()
