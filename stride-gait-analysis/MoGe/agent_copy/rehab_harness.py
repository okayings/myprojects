"""Execution harness: real MCP transport, trusted scope injection, budgets and audit.

The LLM never controls patient/session identifiers, executable paths or tool
permissions. LangGraph decides the loop; the harness controls its execution.
"""
import asyncio
import concurrent.futures
import json
import os
import sys
import threading
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from rehab_memory import identity


class MCPTransport:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.ready = concurrent.futures.Future()
        self.loop = None
        self.thread = threading.Thread(target=self._run, daemon=True, name="rehab-mcp-client")
        self.thread.start()

    def _run(self):
        try:
            asyncio.run(self._lifecycle())
        except BaseException as exc:
            if not self.ready.done():
                self.ready.set_exception(RuntimeError(type(exc).__name__))

    async def _lifecycle(self):
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        # The tool process does not receive provider keys or tracing credentials.
        environment = {k: v for k, v in os.environ.items()
                       if not any(token in k.upper() for token in ("API_KEY", "AUTH_TOKEN", "LANGSMITH"))}
        environment["PYTHONIOENCODING"] = "utf-8"
        parameters = StdioServerParameters(command=sys.executable,
            args=[str(Path(__file__).with_name("rehab_mcp.py")), "--directory", str(self.directory)], env=environment)
        with open(os.devnull, "w") as errors:
            async with stdio_client(parameters, errlog=errors) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    self.session = session
                    await session.initialize()
                    listing = await session.list_tools()
                    self.ready.set_result({t.name for t in listing.tools})
                    await self.stop.wait()

    def call(self, name, arguments):
        available = self.ready.result(timeout=12)
        if name not in available or self.loop is None:
            raise ValueError("MCP tool not exposed")
        future = asyncio.run_coroutine_threadsafe(self.session.call_tool(name, arguments), self.loop)
        try:
            output = future.result(timeout=8)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise TimeoutError("MCP tool deadline exceeded") from None
        except Exception as exc:
            raise ConnectionError(type(exc).__name__) from None
        if output.isError:
            raise ValueError("MCP tool rejected the request")
        if output.structuredContent is not None:
            return output.structuredContent
        return json.loads(next(c.text for c in output.content if c.type == "text"))

    def close(self):
        if self.loop and self.loop.is_running() and hasattr(self, "stop"):
            self.loop.call_soon_threadsafe(self.stop.set)
            self.thread.join(timeout=3)


class AgentHarness:
    ALLOWED = {"memory_recall", "memory_search", "memory_sync", "patient_state_assess", "patient_feedback_prompt",
               "training_plan_propose", "clinician_note_extract", "patient_preference_propose"}
    MODEL_CALL_LIMIT = 4
    TOOL_CALL_LIMIT = 12

    def __init__(self, directory, memory):
        self.directory, self.memory = Path(directory), memory
        self.transport = None
        self.scope = None
        self.calls = 0
        self.reconnects = 0

    def begin(self, patient, session, turn):
        self.scope = {"patient": identity(patient), "session": identity(session)}
        self.turn = turn
        self.calls = 0
        self.reconnects = 0

    def call(self, name, arguments=None):
        if name not in self.ALLOWED or self.scope is None:
            raise PermissionError("Harness tool policy rejected this request")
        if self.calls >= self.TOOL_CALL_LIMIT:
            raise RuntimeError("Harness tool budget exceeded")
        self.calls += 1
        payload = dict(arguments or {})
        if name in ("memory_recall", "memory_search", "memory_sync", "clinician_note_extract", "patient_preference_propose"):
            # Trusted identity always replaces any supplied scope.
            payload.update(self.scope)
        if self.transport is None:
            self.transport = MCPTransport(self.directory)
        try:
            try:
                result = self.transport.call(name, payload)
            except (TimeoutError, ConnectionError):
                # One reconnect per turn, only for read-only/idempotent tools.
                if self.reconnects or name not in {"memory_recall", "memory_search", "memory_sync", "patient_state_assess", "patient_feedback_prompt", "training_plan_propose"}:
                    raise
                self.reconnects += 1
                self.transport.close()
                self.transport = MCPTransport(self.directory)
                result = self.transport.call(name, payload)
            self.memory.audit(**self.scope, event="harness_mcp_tool", detail={"turn_id": self.turn, "tool": name, "status": "ok"})
            return result
        except Exception as exc:
            self.memory.audit(**self.scope, event="harness_mcp_tool", detail={"turn_id": self.turn, "tool": name, "status": type(exc).__name__})
            raise

    def close(self):
        if self.transport:
            self.transport.close()
