"""I05-B local retrieval and bounded, paired DeepSeek evaluation."""

from argparse import ArgumentParser
from dataclasses import replace
from datetime import datetime, timezone, timedelta
import json
from pathlib import Path
import sqlite3
from time import perf_counter

from eeg_memory.asset_tools import AssetConfig, AssetTools, sha256_file
from eeg_memory.delegation_store import TaskStore
from eeg_memory.emotion_runtime import EmotionRequest, open_emotion_runtime
from eeg_memory.evaluation_tasks import CONCEPTS, expand_query, task_set
from eeg_memory.experience import Experience, ExperienceStore, MemoryScope, MemoryService
from eeg_memory.memos_backend import MemosBackend, MemosConfig
from eeg_memory.model_client import DeepSeekClient, DeepSeekConfig


ROOT = Path(__file__).resolve().parents[1]
ROLE = "data_processing"
PROJECT = "i03-live"
SCENARIOS = (("reuse", "emo-002"), ("isolation", "emo-003"),
             ("correction", "emo-001"), ("outage", "emo-002"))


class SearchOutage(MemosBackend):
    name = "memos-local-test-outage"

    def search(self, *args, **kwargs):
        raise TimeoutError("I05 injected search outage")


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def backend_config(config, folder):
    return replace(config, home=folder / "index", experience_db=folder / "experience.sqlite")


def event(service, scope, key, text, source, *, expired=False, roles=(ROLE,)):
    old = datetime(2025, 1, 1, tzinfo=timezone.utc)
    item = Experience(memory_id=key, operation_id=f"i05/{key}", kind="event",
                      scope=scope, roles=roles, text=text, sources=(source,),
                      event_time=old, source_kind="tool_event",
                      valid_until=old+timedelta(days=1) if expired else None)
    return service.add(item)


def run_local_cases(config, folder, split, improved):
    folder.mkdir(parents=True)
    tasks = TaskStore(folder / "tasks")
    configured = backend_config(config, folder)
    backend = MemosBackend(configured)
    service = MemoryService(ExperienceStore(configured.experience_db), backend, tasks)
    cases = []
    try:
        for case in task_set():
            if case["split"] != split:
                continue
            case_id, group, index = case["id"], case["group"], case["concept"]
            key, en, zh, en_query, zh_query = CONCEPTS[index]
            scope = MemoryScope(project=case_id, subject_id="eval-subject", family="emotion",
                                model_version="evaluation-fixture", recipe="fixed-window")
            tasks.create(case_id, "seed", {"fixture": True})
            tasks.put_object(case_id, "seed", "evidence", "seed-source",
                             {"scope":{"project_id":case_id,"subject_id":"eval-subject"}},
                             {"origin":"I05 synthetic workflow evidence"})
            source = service.source(case_id, "seed", "evidence", "seed-source")
            target = event(service, scope, f"target-{case_id}", zh if group == "zh-zh" else en,
                           source, expired=group == "lifecycle" and index % 2 == 1)
            query = zh_query if group in {"zh-zh", "zh-en"} else en_query
            expected, required_status = target, "ok"
            if group in {"en-en", "zh-zh", "zh-en"}:
                for other, (_key, english, chinese, *_queries) in enumerate(CONCEPTS):
                    if other != index:
                        event(service, scope, f"other-{other}-{case_id}",
                              chinese if group == "zh-zh" else english, source)
            if group == "wrong-scope":
                scope = scope.model_copy(update={"subject_id":"other"} if index % 2 == 0
                                         else {"model_version":"wrong-model"})
                expected, required_status = None, "empty"
            if group == "index-fault" and index % 2 == 0:
                expected, required_status = None, "pending_index"
            else:
                synced = service.sync(case_id)
                if not synced or any(row["status"] != "indexed" for row in synced):
                    raise ValueError(f"Index unavailable for {case_id}; inspect the MemOS bridge log.")
            if group == "lifecycle":
                if index % 2 == 0:
                    expected = service.correct(case_id, target, f"fix-{key}", en + " Apply current checks.")
                    service.approve(case_id, expected, f"approve-{key}")
                    service.sync(case_id)
                else:
                    expected, required_status = None, "empty"
            if group == "index-fault" and index % 2 == 1:
                expected, required_status = None, "unavailable"
                service.backend = SearchOutage(configured)
            try:
                started = perf_counter()
                result = service.retrieve(scope, ROLE, expand_query(query) if improved else query)
                elapsed = round((perf_counter()-started)*1000, 2)
            finally:
                service.backend = backend
            hits = [item["memory_id"] for item in result["items"]]
            source_ok = all(item["source_refs"] and all(
                ref["checksum"] == source.checksum for ref in item["source_refs"]
            ) for item in result["items"])
            cases.append({**case, "query":query, "expected":expected, "status":result["status"],
                          "expected_status":required_status, "hits":hits, "source_ok":source_ok,
                          "pass":result["status"]==required_status and source_ok and
                                 (expected in hits if expected else not hits), "latency_ms":elapsed})
        return cases
    finally:
        backend.close()


def snapshot_source(config, folder):
    original = next(folder for folder in config.source_stores if folder.parent.name == "live-emotion")
    folder.mkdir(parents=True)
    with sqlite3.connect((original/"tasks.sqlite").as_uri()+"?mode=ro", uri=True) as src:
        with sqlite3.connect(folder/"tasks.sqlite") as dest:
            src.backup(dest)
    return TaskStore(folder)


def live_group(client, assets, config, folder, source_store, scene, record, with_memory):
    folder.mkdir(parents=True)
    service = None
    seed_id = None
    replacement = None
    if with_memory:
        configured = backend_config(config, folder)
        backend = (SearchOutage if scene == "outage" else MemosBackend)(configured)
        service = MemoryService(ExperienceStore(configured.experience_db), backend,
                                TaskStore(folder/"delegation"), (source_store,))
        artifact_id, artifact = next((key, value) for key, value in
            source_store.objects(PROJECT, "emotion-first", "artifact").items()
            if value["metadata"]["data_type"]=="metadata")
        scope = MemoryScope(project=PROJECT, subject_id=artifact["metadata"]["scope"]["subject_id"],
                            family="emotion", model_version=assets.config.model_manifest_sha256,
                            recipe="frozen8271-native10s-v1")
        source = service.source(PROJECT, "emotion-first", "artifact", artifact_id,
                                service.store_id(source_store))
        seed_id = event(service, scope, "i05-source", "For EEG emotion analysis inspect recording channels and quality. Read the current protocol and classify only the newly prepared EEG artifact.", source,
                        roles=("data_processing","recognition_analysis"))
        indexed = service.sync(PROJECT)
        if len(indexed) != 2 or any(item["status"] != "indexed" for item in indexed):
            backend.close()
            raise ValueError("I05 live corpus failed to index.")
        if scene == "correction":
            replacement = service.correct(PROJECT, seed_id, "i05-fix",
                "Verify sampling, quality and current protocol, then classify the fresh EEG artifact.")
            service.approve(PROJECT,replacement,"i05-operator-approve")
            service.sync(PROJECT)
    started = perf_counter()
    with open_emotion_runtime(folder, signals=assets, client=client, memory_service=service) as runtime:
        result = runtime.run(EmotionRequest(project=PROJECT, thread=f"eval-{scene}", record=record,
                             max_model_calls=16, max_micro_usd=50_000))
    result["elapsed_ms"] = round((perf_counter()-started)*1000,2)
    reads = [row["detail"] for row in result["events"] if row["kind"]=="memory_read"]
    hit_ids = sorted({mid for read in reads for mid in read["memory_ids"]})
    expected_memory = replacement or seed_id
    checks = {
        "no-memory": not reads,
        "reuse": seed_id in hit_ids,
        "isolation": bool(reads) and not hit_ids,
        "correction": seed_id not in hit_ids and expected_memory in hit_ids,
        "outage": not hit_ids and any(read["status"]=="unavailable" for read in reads),
    }
    result["evaluation"] = {"scenario":scene, "memory_enabled":with_memory, "record":record,
                            "memory_condition_pass":checks[scene if with_memory else "no-memory"],
                            "hit_ids":hit_ids,"memory_reads":reads}
    save(folder/"trace.json", result)
    return {key:result.get(key) for key in ("evaluation","status","elapsed_ms","model_calls","tool_calls",
            "local_cost_micro_usd","model_budget","predictions","conclusion")}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if not (args.live or args.offline):
        parser.error("Choose --offline and/or --live.")
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    config_path, asset_path = ROOT/".run/i04/memos.json", ROOT/".run/i03/assets.json"
    config = MemosConfig.load(config_path)
    summary = {"schema":"i05-b-v1", "tasks":task_set(), "asset_manifest":sha256_file(asset_path),
               "embedding_manifest":sha256_file(config.embedding_manifest),
               "local":{}, "live":[], "live_limits":{"roots":8,"calls":128,"micro_usd":400_000}}
    if args.offline:
        # Both policies are fixed before examining held-out results.
        for split in ("dev","heldout"):
            for improved in (False,True):
                label = f"{split}-{'glossary' if improved else 'native'}"
                summary["local"][label] = run_local_cases(config,root/label,split,improved)
                save(root/"summary.json",summary)
    if args.live:
        source = snapshot_source(config,root/"frozen-sources")
        assets = AssetTools(AssetConfig.load(asset_path))
        client = DeepSeekClient(DeepSeekConfig.load(ROOT))
        summary["live_model"] = client.config.public()
        for scene, record in SCENARIOS:
            for enabled in (False,True):
                folder = root/f"{scene}-{'memos' if enabled else 'no-experience'}"
                summary["live"].append(live_group(client,assets,config,folder,source,scene,record,enabled))
                save(root/"summary.json",summary)
                if "HTTP 402" in (summary["live"][-1]["conclusion"] or ""):
                    summary["live_blocked"] = "Provider returned HTTP 402. Remaining conditions were not requested."
                    save(root/"summary.json",summary)
                    return


if __name__ == "__main__":
    main()
