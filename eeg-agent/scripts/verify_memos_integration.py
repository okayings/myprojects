"""Explicit local integration checks, using actual MemOS and real I03 source receipts.

No LLM requests. Operator approval below belongs to this isolated test corpus.
Run from the lab root with: python -m scripts.verify_memos_integration --help
"""
from argparse import ArgumentParser
from dataclasses import replace
from datetime import datetime
import json
from pathlib import Path
from uuid import uuid4

from eeg_memory.delegation_store import TaskStore, fingerprint
from eeg_memory.experience import Experience, ExperienceStore, MemoryScope, MemoryService
from eeg_memory.memory_integration import create_memory_service
from eeg_memory.memos_backend import MemosBackend, MemosConfig


ENGLISH = [
    ("Inspect recording channels and sampling rate before preparing EEG for the frozen emotion model.",
     "How should I check sampling rate and channels before EEG preparation?"),
    ("After preparing the current EEG artifact, run emotion inference and cite its registered prediction evidence. Do not reuse old predictions.",
     "How do I run emotion inference with current evidence rather than a previous prediction?"),
    ("A memory service outage does not remove EEG input. Continue with the current authorized request and validated tools, explicitly recording the memory fallback.",
     "What should an EEG agent do when the memory service is unavailable?"),
]
CHINESE = [
    ("准备情绪模型输入之前，先检查脑电记录的通道数量和采样率，确认符合当前固定模型的输入要求。",
     "处理脑电之前如何检查通道和采样率？"),
    ("完成当前脑电片段的预处理后，再调用情绪推理工具并引用本次预测证据，不能把历史预测当作本次结果。",
     "情绪识别应该怎样使用本次证据而不是历史预测？"),
    ("记忆服务暂时不可用时，记录降级原因，依据当前授权请求和已验证工具继续脑电任务，不要虚构召回内容。",
     "记忆服务不可用时脑电智能体应该如何继续？"),
]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--db-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed-i03", action="store_true")
    parser.add_argument("--run-id", default=uuid4().hex[:12], help="Fresh isolated corpus per verification")
    args = parser.parse_args()
    config = MemosConfig.load(args.config)
    tasks = TaskStore(args.db_dir / "delegation")
    base = create_memory_service(config, tasks)
    source_store = next(s for s in base.source_stores.values()
                        if s.directory.name == "delegation" and s.directory.parent.name == "live-emotion")
    p, t = "i03-live", "emotion-first"
    artifacts = source_store.objects(p, t, "artifact")
    source_id = next(k for k, v in artifacts.items() if v["metadata"]["data_type"] == "metadata")
    source = base.source(p, t, "artifact", source_id, base.store_id(source_store))
    created = next(e["created_at"] for e in source_store.events(p, t) if e["kind"] == "run_created")
    event_time = datetime.fromisoformat(created)
    version = json.loads((Path(".run/i03/assets.json")).read_text(encoding="utf-8-sig"))["model_manifest_sha256"]
    scope = MemoryScope(project=p, subject_id=artifacts[source_id]["metadata"]["scope"]["subject_id"], family="emotion", model_version=version,
                        recipe="frozen8271-native10s-v1")
    result = {"run_id":args.run_id,"backend": "memos-local", "no_llm_calls": True, "source": source.model_dump(mode="json")}
    if args.seed_i03:
        seed_id = "mi04i03source"+fingerprint(scope.model_dump(mode="json"))[:8]
        event = Experience(memory_id=seed_id, operation_id="i04/seed/"+seed_id, scope=scope,
            roles=("data_processing", "recognition_analysis"), kind="event", text=ENGLISH[0][0],
            sources=(source,), event_time=event_time, source_kind="tool_event")
        base.add(event)
        result["seed"] = {"memory_id":event.memory_id, "sync":base.sync(p), "scope":scope.model_dump(mode="json")}
    base.backend.close()

    # Separate authority/index from the memories used by real Agent demonstrations.
    if not args.run_id.isalnum() or len(args.run_id)>32:
        parser.error("run-id must contain at most 32 letters/digits")
    verification_root = config.home.parent/"verification"/args.run_id
    if verification_root.exists():
        parser.error("Use a fresh run-id; the correction test changes its isolated corpus")
    probe_config = replace(config, home=verification_root/"memos-home",
                           experience_db=verification_root/"experience.sqlite")
    backend = MemosBackend(probe_config)
    service = MemoryService(ExperienceStore(probe_config.experience_db), backend, tasks, [source_store])
    ids, scopes = {}, {}
    for language, corpus in (("en", ENGLISH), ("zh", CHINESE)):
        test_scope = scope.model_copy(update={"recipe":"i04-verification-"+language})
        scopes[language] = test_scope
        for i, (text, _) in enumerate(corpus):
            memory_id = f"mi04verify{language}{i}"
            ids[language, i] = memory_id
            service.add(Experience(memory_id=memory_id, operation_id="i04/verify/"+memory_id,
                scope=test_scope, roles=("data_processing",), kind="event", text=text,
                sources=(source,), event_time=event_time, source_kind="tool_event"))
    result["sync"] = service.sync(p)
    result["retrieval"] = []
    for query_lang, target_lang, corpus in (("en", "en", ENGLISH), ("zh", "zh", CHINESE), ("zh", "en", CHINESE)):
        for i, (_, query) in enumerate(corpus):
            reply = service.retrieve(scopes[target_lang], "data_processing", query)
            returned = [m["memory_id"] for m in reply["items"]]
            expected = ids[target_lang, i]
            result["retrieval"].append({"query_language":query_lang, "corpus_language":target_lang,
                "query":query, "expected":expected, "returned":returned, "status":reply["status"],
                "top1":bool(returned and returned[0] == expected), "top3":expected in returned,
                "scores":[m["score"] for m in reply["items"]]})
    partition = scopes["en"].partition("data_processing")
    old_refs = service.store.index_rows(ids["en",0])[0]["refs"]
    duplicate = backend.put(partition, ids["en",0], ENGLISH[0][0])
    result["idempotent_put"] = duplicate["refs"] == old_refs
    backend.close()
    result["after_restart"] = service.retrieve(scopes["en"], "data_processing", ENGLISH[0][1])
    result["health"] = backend.health(partition)
    # Deliberate test-driver correction; this is not a clinician approval.
    old = ids["en",0]
    replacement = service.correct(p, old, "i04/verification-feedback-v1",
        "Inspect recording sampling rate and channels, then read the current compatible protocol before EEG preparation. Revalidate each recording.")
    result["correction"] = {"old":old,"new":replacement,"before_review":service.store.get(replacement)["state"],
        "old_state_before_review":service.store.get(old)["state"],
        "recall_before_review":service.retrieve(scopes["en"],"data_processing",ENGLISH[0][1])}
    service.approve(p,replacement,"i04/verification-operator-approval-v1")
    result["correction"]["sync"] = service.sync(p)
    result["correction"]["recall_after_review"] = service.retrieve(scopes["en"],"data_processing",ENGLISH[0][1])
    result["correction"]["old_state_after_review"] = service.store.get(old)["state"]
    result["source_unchanged"] = source == base.source(p,t,"artifact",source_id,base.store_id(source_store))
    result["checks"] = {
        "idempotent_put":result["idempotent_put"],
        "restart_recalled":old in [m["memory_id"] for m in result["after_restart"]["items"]],
        "old_filtered_before_review":old not in [m["memory_id"] for m in result["correction"]["recall_before_review"]["items"]],
        "new_not_used_before_review":replacement not in [m["memory_id"] for m in result["correction"]["recall_before_review"]["items"]],
        "new_recalled_after_review":replacement in [m["memory_id"] for m in result["correction"]["recall_after_review"]["items"]],
        "source_unchanged":result["source_unchanged"],
    }
    backend.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2), encoding="utf-8")
    print(json.dumps({"checks":result["checks"],"retrieval":result["retrieval"]},ensure_ascii=False))
    if not all(result["checks"].values()):
        raise SystemExit("A real MemOS integration check failed; inspect the result.")


if __name__ == "__main__":
    main()
