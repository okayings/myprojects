from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from threading import RLock
from typing import Annotated, Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .memory import ProtocolMemory, RevisionConflict
from .signals import Recording, SignalTools


Identifier = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,48}$")]
Window = Annotated[int, Field(ge=1, le=60)]
Recall = Literal["none", "latest", "scoped"]
DEFAULT_WINDOW_S = 10


class Analysis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: Identifier
    thread: Identifier
    record: Identifier
    start_s: int = Field(default=0, ge=0)
    window_s: Window | None = None
    remember: bool = False


class Resume(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: Identifier
    thread: Identifier
    approve: bool


class Revoke(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: Identifier
    record: Identifier
    expected_revision: int = Field(ge=1)
    operation: Identifier


class State(TypedDict, total=False):
    request: dict
    recording: dict
    scope: str
    expected_revision: int
    recalled: dict | None
    window_s: int
    window_source: str
    evidence: dict
    approved: bool
    write: dict
    error: str


def make_graph(signals: SignalTools, memory: ProtocolMemory, checkpointer, recall: Recall = "scoped"):
    def retrieve(state: State):
        project = state["request"]["project"]
        head = memory.head(project, state["scope"])
        candidate = memory.latest_in_project(project) if recall == "latest" else head
        return {
            "expected_revision": head.revision if head else 0,
            "recalled": asdict(candidate) if recall != "none" and candidate and candidate.window_s is not None else None,
        }

    def plan(state: State):
        request = state["request"]
        available = state["recording"]["duration_s"] - request["start_s"]
        if request["window_s"] is not None:
            return {"window_s": request["window_s"], "window_source": "request"}
        record = state["recalled"]
        if record and record["window_s"] <= available:
            return {"window_s": record["window_s"], "window_source": "memory"}
        return {"window_s": min(available, DEFAULT_WINDOW_S), "window_source": "default"}

    def measure(state: State):
        request = state["request"]
        start = request["start_s"]
        end = start + state["window_s"]
        try:
            rms = signals.measure(request["record"], Recording(**state["recording"]), start, end)
        except (ValueError, TimeoutError) as exc:
            return {"error": str(exc)}
        return {"evidence": {
            "record": request["record"], "start_s": start, "end_s": end,
            "metric": "RMS", "rms_uv": rms, "tool": state["recording"]["implementation"],
        }}

    def after_measure(state: State):
        return "review" if state["request"]["remember"] and not state.get("error") else END

    def review(state: State):
        return {"approved": interrupt({
            "action": "remember_analysis_window", "scope": state["scope"],
            "window_s": state["window_s"], "expected_revision": state["expected_revision"],
        })}

    def commit(state: State):
        if state["approved"] is not True:
            return {"write": {"status": "declined"}}
        request = state["request"]
        try:
            revision = memory.write(
                request["project"], state["scope"], state["window_s"],
                state["expected_revision"], f"approval/{request['thread']}",
            )
        except RevisionConflict as exc:
            return {"write": {"status": "conflict", "detail": str(exc)}}
        return {"write": {"status": "saved", "revision": asdict(revision)}}

    graph = StateGraph(State)
    graph.add_node("retrieve", retrieve)
    graph.add_node("plan", plan)
    graph.add_node("measure", measure)
    graph.add_node("review", review)
    graph.add_node("commit", commit)
    graph.add_edge(START, "retrieve")
    graph.add_edge("retrieve", "plan")
    graph.add_edge("plan", "measure")
    graph.add_conditional_edges("measure", after_measure, {"review": "review", END: END})
    graph.add_edge("review", "commit")
    graph.add_edge("commit", END)
    return graph.compile(checkpointer=checkpointer)


class Lab:
    def __init__(self, signals: SignalTools, memory: ProtocolMemory, graph):
        self.signals = signals
        self.memory = memory
        self.graph = graph
        self.lock = RLock()

    @staticmethod
    def _config(project: str, thread: str) -> dict:
        return {"configurable": {"thread_id": f"{project}/{thread}"}}

    def analyze(self, analysis: Analysis) -> dict:
        config = self._config(analysis.project, analysis.thread)
        with self.lock:
            if self.graph.get_state(config).values:
                raise RevisionConflict("This thread already exists. Use status or resume.")
            recording = self.signals.inspect(analysis.record)
            available = recording.duration_s - analysis.start_s
            if available <= 0 or analysis.window_s is not None and analysis.window_s > available:
                raise ValueError("Requested time window is outside the recording.")
            self.graph.invoke({
                "request": analysis.model_dump(), "recording": asdict(recording), "scope": recording.scope,
            }, config)
            return self._status(config)

    def resume(self, answer: Resume) -> dict:
        config = self._config(answer.project, answer.thread)
        with self.lock:
            before = self._status(config)
            if before["status"] != "pending_review":
                raise RevisionConflict("No pending review for this thread.")
            self.graph.invoke(Command(resume=answer.approve), config)
            return self._status(config)

    def status(self, project: str, thread: str) -> dict:
        with self.lock:
            return self._status(self._config(project, thread))

    def _status(self, config: dict) -> dict:
        snapshot = self.graph.get_state(config)
        if not snapshot.values:
            raise KeyError("Unknown project/thread.")
        pending = next((i.value for task in snapshot.tasks for i in task.interrupts), None)
        state = snapshot.values
        return {
            "status": "pending_review" if pending else "failed" if state.get("error") else "finished",
            "thread": state["request"]["thread"], "scope": state["scope"],
            "window_s": state.get("window_s"), "window_source": state.get("window_source"),
            "recalled": state.get("recalled"), "evidence": state.get("evidence"),
            "review": pending, "write": state.get("write"), "error": state.get("error"),
        }

    def get_memory(self, project: str, record: str) -> dict:
        scope = self.signals.inspect(record).scope
        head = self.memory.head(project, scope)
        return {"scope": scope, "head": asdict(head) if head else None}

    def revoke(self, request: Revoke) -> dict:
        scope = self.signals.inspect(request.record).scope
        updated = self.memory.write(
            request.project, scope, None, request.expected_revision, f"revoke/{request.operation}",
        )
        return asdict(updated)


@contextmanager
def open_lab(db_dir: Path, recall: Recall = "scoped", legacy_python: str | None = None):
    db_dir.mkdir(parents=True, exist_ok=True)
    memory = ProtocolMemory(db_dir / "memory.sqlite")
    signals = SignalTools(legacy_python)
    with SqliteSaver.from_conn_string(str(db_dir / "checkpoint.sqlite")) as saver:
        yield Lab(signals, memory, make_graph(signals, memory, saver, recall))
