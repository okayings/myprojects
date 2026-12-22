import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from eeg_memory.benchmark import benchmark
from eeg_memory.memory import ProtocolMemory, RevisionConflict
from eeg_memory.service import http_app
from eeg_memory.workflow import Analysis, Resume, open_lab


@contextmanager
def scratch():
    with TemporaryDirectory() as path:
        yield Path(path)


class WorkflowTest(unittest.TestCase):
    def test_restart_and_cross_thread_recall(self):
        with scratch() as root:
            with open_lab(root) as lab:
                result = lab.analyze(Analysis(project="p", thread="a", record="demo-a", window_s=20, remember=True))
                self.assertEqual(result["status"], "pending_review")
                self.assertIsNone(lab.get_memory("p", "demo-a")["head"])
            with open_lab(root) as lab:
                finished = lab.resume(Resume(project="p", thread="a", approve=True))
                self.assertEqual(finished["write"]["status"], "saved")
                reused = lab.analyze(Analysis(project="p", thread="b", record="demo-a2", start_s=15))
                self.assertEqual(reused["window_source"], "memory")
                self.assertEqual(reused["evidence"]["end_s"], 35)
                self.assertEqual(reused["recalled"]["revision"], 1)
                self.assertEqual(lab.analyze(Analysis(project="q", thread="b", record="demo-a2"))["window_s"], 10)

    def test_stale_review_cannot_overwrite(self):
        with scratch() as root, open_lab(root) as lab:
            for thread, window in (("a", 20), ("b", 30)):
                lab.analyze(Analysis(project="p", thread=thread, record="demo-a", remember=True, window_s=window))
            self.assertEqual(lab.resume(Resume(project="p", thread="a", approve=True))["write"]["status"], "saved")
            self.assertEqual(lab.resume(Resume(project="p", thread="b", approve=True))["write"]["status"], "conflict")
            self.assertEqual(lab.get_memory("p", "demo-a")["head"]["window_s"], 20)

    def test_revisions_and_retried_write(self):
        with scratch() as root:
            store = ProtocolMemory(root / "memory.db")
            rev1 = store.write("p", "s", 20, 0, "op1")
            rev2 = store.write("p", "s", None, 1, "op2")
            self.assertEqual(store.write("p", "s", 20, 0, "op1"), rev1)
            self.assertEqual(store.head("p", "s"), rev2)
            with self.assertRaises(RevisionConflict):
                store.write("p", "s", 30, 0, "op1")

    def test_concurrent_writers_at_the_same_revision(self):
        with scratch() as root, ThreadPoolExecutor(max_workers=2) as pool:
            store = ProtocolMemory(root / "memory.db")
            def attempt(operation):
                try:
                    store.write("p", "s", 20, 0, operation)
                except RevisionConflict:
                    return "conflict"
                return "saved"
            self.assertCountEqual(list(pool.map(attempt, ("op1", "op2"))), ["saved", "conflict"])

    def test_benchmark(self):
        results = benchmark()["results"]
        self.assertEqual([row["success"] for row in results], [4, 8, 10])
        self.assertEqual(results[-1]["recall_at_1"], 1.0)


class ClientTest(unittest.TestCase):
    def test_http(self):
        with scratch() as root, TestClient(http_app(root)) as client:
            self.assertEqual(client.get("/analysis/p/a").status_code, 404)
            body = {"project": "p", "thread": "a", "record": "demo-a", "window_s": 20, "remember": True}
            self.assertEqual(client.post("/analysis", json={**body, "start_s": 119}).status_code, 422)
            created = client.post("/analysis", json=body)
            self.assertEqual(created.json()["status"], "pending_review")
            self.assertEqual(client.post("/analysis", json=body).status_code, 409)
            response = client.post("/review", json={"project": "p", "thread": "a", "approve": True})
            self.assertEqual(response.json()["write"]["status"], "saved")
            self.assertEqual(client.get("/memory/p/demo-a2").json()["head"]["revision"], 1)
            reset = {"project": "p", "record": "demo-a", "expected_revision": 1, "operation": "reset"}
            self.assertEqual(client.post("/memory/revoke", json=reset).json()["revision"], 2)

    def test_mcp_stdio(self):
        async def run(root):
            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "eeg_memory", "--db-dir", str(root), "mcp"],
                cwd=str(Path(__file__).resolve().parents[1]),
            )
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                self.assertIn("analyze_eeg", [tool.name for tool in tools.tools])
                reply = await session.call_tool("analyze_eeg", {"body": {"project": "p", "thread": "a", "record": "demo-a"}})
                self.assertFalse(reply.isError)
                self.assertEqual(reply.structuredContent["window_s"], 10)
        with scratch() as root:
            asyncio.run(asyncio.wait_for(run(root), timeout=35))
