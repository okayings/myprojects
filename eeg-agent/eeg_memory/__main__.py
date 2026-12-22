from argparse import ArgumentParser
import json
from pathlib import Path
import sys
from uuid import uuid4

from .benchmark import benchmark
from .workflow import Analysis, Resume, Revoke, open_lab


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = ArgumentParser(description="EEG Agent Memory Lab")
    parser.add_argument("--db-dir", type=Path, default=Path(".run"))
    parser.add_argument("--legacy-python", help="Interpreter for the optional repository-local EDF adapter")
    parser.add_argument("--assets", type=Path, help="Backend-owned local EEG/frozen-model registry")
    parser.add_argument("--memory-config", type=Path, help="Optional local MemOS experience configuration")
    parser.add_argument("--identity-config", type=Path, help="Server-owned frozen identity manifest")
    parser.add_argument("--patient-bindings", type=Path, help="Server-owned research session and identity bindings")
    parser.add_argument("--capture-config", type=Path, help="Local capture database and signal directory")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo")
    score = commands.add_parser("benchmark")
    score.add_argument("--output", type=Path)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    commands.add_parser("mcp")
    for command_name in ("agent-serve", "agent-mcp"):
        operator = commands.add_parser(command_name)
        operator.add_argument("--project", required=True)
        if command_name == "agent-serve":
            operator.add_argument("--port",type=int,default=8766)

    analyze = commands.add_parser("analyze")
    analyze.add_argument("project")
    analyze.add_argument("thread")
    analyze.add_argument("record")
    analyze.add_argument("--start", type=int, default=0)
    analyze.add_argument("--window", type=int)
    analyze.add_argument("--remember", action="store_true")
    review = commands.add_parser("review")
    review.add_argument("project")
    review.add_argument("thread")
    review.add_argument("decision", choices=("approve", "decline"))
    revoke = commands.add_parser("revoke")
    revoke.add_argument("project")
    revoke.add_argument("record")
    revoke.add_argument("revision", type=int)
    revoke.add_argument("operation")
    delegate = commands.add_parser("delegate", help="Run I02-A scripted parent/child graphs")
    delegate.add_argument("project")
    delegate.add_argument("thread")
    delegate.add_argument("record")
    delegate.add_argument("--mode", choices=("rms", "quality", "emotion", "identity"), default="rms")
    delegate.add_argument("--start", type=int, default=0)
    delegate.add_argument("--window", type=int)
    delegate.add_argument("--note")
    delegate.add_argument("--remember", action="store_true")
    delegate.add_argument("--budget", type=int, default=20)
    delegate.add_argument("--serial", action="store_true")
    for name in ("delegate-status", "delegate-resume", "delegate-review"):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.add_argument("thread")
        if name == "delegate-review":
            command.add_argument("decision", choices=("approve", "decline"))
    model_run = commands.add_parser("llm-delegate", help="DeepSeek planned multi-agent run (requires --live)")
    model_run.add_argument("project")
    model_run.add_argument("thread")
    model_run.add_argument("record")
    model_run.add_argument("--live", action="store_true")
    model_run.add_argument("--windows", help="Authorized windows, e.g. 0:10,20:10; length may be auto")
    model_run.add_argument("--start", type=int, default=0)
    model_run.add_argument("--window", type=int)
    model_run.add_argument("--mode", choices=("rms","quality","emotion","identity"), default="rms")
    model_run.add_argument("--note")
    model_run.add_argument("--remember", action="store_true")
    model_run.add_argument("--model-budget", type=int)
    model_run.add_argument("--cost-budget-microusd", type=int, default=50000)
    model_run.add_argument("--serial", action="store_true")
    for name in ("llm-status", "llm-resume", "llm-review"):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.add_argument("thread")
        if name == "llm-review":
            command.add_argument("decision", choices=("approve", "decline"))
        if name == "llm-resume":
            command.add_argument("--live", action="store_true")
    asset_run = commands.add_parser("asset-delegate", help="Model-driven EEG workflow on a trusted asset registry")
    asset_run.add_argument("project")
    asset_run.add_argument("thread")
    asset_run.add_argument("record")
    asset_run.add_argument("--mode", choices=("emotion", "rms", "quality"), default="emotion")
    asset_run.add_argument("--live", action="store_true")
    asset_run.add_argument("--note")
    asset_run.add_argument("--remember", action="store_true")
    asset_run.add_argument("--start", type=int, default=0)
    asset_run.add_argument("--window", type=int)
    asset_run.add_argument("--model-budget", type=int)
    asset_run.add_argument("--cost-budget-microusd", type=int, default=50000)
    for name in ("asset-status", "asset-resume", "asset-review"):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.add_argument("thread")
        if name == "asset-review":
            command.add_argument("decision", choices=("approve", "decline"))
        if name == "asset-resume":
            command.add_argument("--live", action="store_true")
    asset_tool = commands.add_parser("asset-tool", help="Direct local EEG tool verification without an LLM")
    asset_tool.add_argument("action", choices=("inspect", "prepare", "classify", "rms"))
    asset_tool.add_argument("record")
    asset_tool.add_argument("--artifact", type=Path)
    asset_tool.add_argument("--output", type=Path)
    asset_tool.add_argument("--start", type=int, default=0)
    asset_tool.add_argument("--window", type=int, default=10)
    replay = commands.add_parser("capture-replay", help="Capture a sample range from a registered EDF")
    replay.add_argument("project")
    replay.add_argument("operation")
    replay.add_argument("record")
    replay.add_argument("--first-sample", type=int, default=0)
    replay.add_argument("--samples", type=int, required=True)
    live = commands.add_parser("capture-live", help="Receive a registered LSL stream")
    live.add_argument("project")
    live.add_argument("operation")
    live.add_argument("record")
    live.add_argument("--samples", type=int, required=True)
    for name in ("capture-status", "capture-resume", "capture-analyze", "capture-stop"):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.add_argument("capture_id")
        if name == "capture-analyze":
            command.add_argument("--thread")
            command.add_argument("--mode", choices=("rms", "quality", "emotion", "identity"), default="rms")
            command.add_argument("--start", type=int, default=0)
            command.add_argument("--window", type=int)
    for name in ("memory-list","memory-sync","memory-query","memory-approve","memory-revoke","memory-correct"):
        command=commands.add_parser(name)
        command.add_argument("project")
        if name == "memory-query":
            command.add_argument("query")
            command.add_argument("--role",choices=("coordinator","case_context","data_processing","recognition_analysis"),required=True)
            command.add_argument("--family",required=True)
            command.add_argument("--model-version",required=True)
            command.add_argument("--recipe",required=True)
            command.add_argument("--subject")
        if name in {"memory-approve","memory-revoke","memory-correct"}:
            command.add_argument("memory_id")
            command.add_argument("operation")
        if name == "memory-revoke":
            command.add_argument("--reason",required=True)
        if name == "memory-correct":
            command.add_argument("--text",required=True)
    args = parser.parse_args()

    if args.command.startswith("capture-"):
        from .capture import run_command

        try:
            result = run_command(args)
        except (ValueError, KeyError, OSError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        if result["status" if args.command == "capture-analyze" else "state"] in {"failed", "interrupted"}:
            sys.exit(1)
        return

    if args.command.startswith("memory-"):
        from .memory_integration import create_memory_service
        from .experience import MemoryScope
        from .delegation_store import TaskStore
        if not args.memory_config:
            parser.error("Memory operations require --memory-config.")
        service=None
        try:
            service=create_memory_service(args.memory_config,TaskStore(args.db_dir/"delegation"))
            if args.command == "memory-list":
                result=[{"event":r["event"].model_dump(mode="json"),"state":r["state"],
                         "index":service.store.index_rows(r["memory_id"])} for r in service.store.all(args.project)]
            elif args.command == "memory-sync":
                result=service.sync(args.project)
            elif args.command == "memory-query":
                result=service.retrieve(MemoryScope(project=args.project,subject_id=args.subject,family=args.family,
                    model_version=args.model_version,recipe=args.recipe),args.role,args.query)
            elif args.command == "memory-approve":
                service.approve(args.project,args.memory_id,args.operation)
                result={"state":service.store.get(args.memory_id)["state"],"index":service.sync(args.project)}
            elif args.command == "memory-revoke":
                result={"state":"revoked","index":service.revoke(args.project,args.memory_id,args.operation,args.reason)}
            else:
                result={"candidate_id":service.correct(args.project,args.memory_id,args.operation,args.text),"state":"proposed"}
        except (ValueError,KeyError) as exc:
            parser.error(str(exc))
        finally:
            if service:service.backend.close()
        print(json.dumps(result,indent=2,ensure_ascii=False))
        return

    if args.command.startswith("asset-"):
        from .asset_tools import AssetConfig, AssetTools
        try:
            if not args.assets:
                parser.error("Local EEG execution requires --assets with a backend registry.")
            signals = AssetTools(AssetConfig.load(args.assets))
            if args.command == "asset-tool":
                if args.action == "inspect":
                    result = signals.inspect_quality(args.record)
                elif args.action == "rms":
                    result = signals.measure(args.record, signals.inspect(args.record), args.start, args.start + args.window)
                elif args.action == "prepare":
                    if not args.output:
                        parser.error("prepare requires --output for the EEG artifact file.")
                    result = signals.prepare(args.record, args.output)
                else:
                    if not args.artifact:
                        parser.error("classify requires --artifact containing a prepared tool descriptor.")
                    result = signals.classify(args.record, json.loads(args.artifact.read_text(encoding="utf-8-sig")))
            else:
                from .model_client import DeepSeekClient, DeepSeekConfig
                from .model_runtime import ModelRequest, open_model_runtime
                from .emotion_runtime import EmotionRequest, open_emotion_runtime
                from .delegation_store import TaskStore
                if args.command in {"asset-delegate", "asset-resume"} and not args.live:
                    parser.error("Real model execution requires --live.")
                mode = args.mode if args.command == "asset-delegate" else TaskStore(args.db_dir / "delegation").run(
                    args.project, args.thread)["request"]["mode"]
                factory = open_emotion_runtime if mode == "emotion" else open_model_runtime
                config = DeepSeekConfig.load(Path(__file__).resolve().parents[1])
                with factory(args.db_dir, client=DeepSeekClient(config), signals=signals,memory_config=args.memory_config) as runtime:
                    if args.command == "asset-delegate":
                        request_type = EmotionRequest if mode == "emotion" else ModelRequest
                        result = runtime.run(request_type(
                            project=args.project, thread=args.thread, record=args.record, mode=mode,
                            case_note=args.note, remember=args.remember, start_s=args.start, window_s=args.window,
                            max_model_calls=args.model_budget if args.model_budget is not None else (16 if args.memory_config else 12), max_micro_usd=args.cost_budget_microusd,
                        ))
                    elif args.command == "asset-status":
                        result = runtime.status(args.project, args.thread)
                    else:
                        result = runtime.resume(args.project, args.thread,
                            approve=(args.decision == "approve") if args.command == "asset-review" else None)
        except (ValueError, KeyError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if args.command.startswith("llm-"):
        from .model_client import DeepSeekConfig, DeepSeekClient
        from .model_runtime import ModelRequest, WindowRequest, open_model_runtime
        from .signals import SignalTools
        if args.command in {"llm-delegate", "llm-resume"} and not args.live:
            parser.error("Real model execution requires the explicit --live flag.")
        try:
            config = DeepSeekConfig.load(Path(__file__).resolve().parents[1])
            with open_model_runtime(args.db_dir, client=DeepSeekClient(config),
                                    signals=SignalTools(args.legacy_python),memory_config=args.memory_config) as runtime:
                if args.command == "llm-delegate":
                    windows = ()
                    if args.windows:
                        parsed_windows = []
                        for raw_window in args.windows.split(","):
                            start, length = raw_window.split(":")
                            parsed_windows.append(WindowRequest(
                                start_s=int(start), window_s=None if length == "auto" else int(length),
                            ))
                        windows = tuple(parsed_windows)
                    result = runtime.run(ModelRequest(
                        project=args.project, thread=args.thread, record=args.record,
                        mode=args.mode, start_s=args.start, window_s=args.window,
                        case_note=args.note, remember=args.remember, windows=windows,
                        max_model_calls=args.model_budget if args.model_budget is not None else (16 if args.memory_config else 8), max_micro_usd=args.cost_budget_microusd,
                        max_parallel=1 if args.serial else 2,
                    ))
                elif args.command == "llm-status":
                    result = runtime.status(args.project, args.thread)
                else:
                    result = runtime.resume(
                        args.project, args.thread,
                        approve=args.decision == "approve" if args.command == "llm-review" else None,
                    )
        except (ValueError, KeyError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if args.command.startswith("delegate"):
        from .orchestrator import DelegationRequest, open_runtime
        from .signals import SignalTools
        try:
            with open_runtime(args.db_dir, signals=SignalTools(args.legacy_python)) as runtime:
                if args.command == "delegate":
                    result = runtime.run(DelegationRequest(
                        project=args.project, thread=args.thread, record=args.record,
                        mode=args.mode, start_s=args.start, window_s=args.window,
                        case_note=args.note, remember=args.remember,
                        max_tool_calls=args.budget, max_parallel=1 if args.serial else 2,
                    ))
                elif args.command == "delegate-status":
                    result = runtime.status(args.project, args.thread)
                else:
                    result = runtime.resume(
                        args.project, args.thread,
                        approve=args.decision == "approve" if args.command == "delegate-review" else None,
                    )
        except (ValueError, KeyError) as exc:
            parser.error(str(exc))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return

    if args.command in {"agent-serve","agent-mcp"}:
        from .agent_service import run
        try:
            run(args)
        except (ValueError,KeyError) as exc:
            parser.error(str(exc))
        return
    if args.command == "serve":
        import uvicorn
        from .service import http_app
        uvicorn.run(http_app(args.db_dir), host="127.0.0.1", port=args.port)
        return
    if args.command == "mcp":
        from .service import run_mcp
        run_mcp(args.db_dir)
        return
    if args.command == "benchmark":
        results = benchmark()
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(json.dumps([{key: value for key, value in row.items() if key != "cases"} for row in results["results"]], indent=2))
        return

    def local_lab():
        return open_lab(args.db_dir, legacy_python=args.legacy_python)

    try:
        if args.command == "demo":
            project = f"demo-{uuid4().hex[:10]}"
            with local_lab() as lab:
                pending = lab.analyze(Analysis(project=project, thread="first", record="demo-a", window_s=20, remember=True))
            with local_lab() as lab:
                approved = lab.resume(Resume(project=project, thread="first", approve=True))
                reused = lab.analyze(Analysis(project=project, thread="second", record="demo-a2"))
                other = lab.analyze(Analysis(project=project, thread="third", record="demo-b"))
            result = {"project": project, "paused": pending, "approved": approved, "reused": reused, "other_montage": other}
        else:
            with local_lab() as lab:
                if args.command == "analyze":
                    result = lab.analyze(Analysis(
                        project=args.project, thread=args.thread, record=args.record,
                        start_s=args.start, window_s=args.window, remember=args.remember,
                    ))
                elif args.command == "review":
                    result = lab.resume(Resume(project=args.project, thread=args.thread, approve=args.decision == "approve"))
                else:
                    result = lab.revoke(Revoke(
                        project=args.project, record=args.record, expected_revision=args.revision, operation=args.operation,
                    ))
    except (ValueError, KeyError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
