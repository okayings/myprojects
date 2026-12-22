from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from importlib.util import find_spec
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from eeg_memory.application import ApplicationService
from eeg_memory.asset_tools import AssetTools
from eeg_memory.capture import CaptureConfig, CaptureService, LiveCaptureStart, LiveRequest, ReplayRequest
from eeg_memory.delegation_store import RunBusy, process_lease
from eeg_memory.live_lsl import LSLSource
from eeg_memory.memory import RevisionConflict
from eeg_memory.reports import ReportRequest
from test_model_runtime import FixtureClient


class ReplayFixture:
    config = SimpleNamespace(records={"edf": {"kind": "edf"}})

    def __init__(self):
        self.sha = "a" * 64
        self.writes = []
        self.unavailable = False

    def replay_info(self, record):
        return {"recording": {"channels": ["Cz"], "sampling_hz": 4, "montage": "fixture"},
                "sample_count": 30, "sha256": self.sha}

    def replay_block(self, record, start, end, output):
        if self.unavailable:
            raise OSError("Storage unavailable in test.")
        output.write_bytes(f"{start}:{end}".encode())
        self.writes.append((start, end))


class CaptureServiceTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = CaptureConfig(database=self.root / "capture.sqlite", signal_dir=self.root / "signals")
        self.assets = ReplayFixture()
        self.service = CaptureService(self.config, self.assets)
        self.request = ReplayRequest(project="p", operation="demo", record="edf", first_sample=3, sample_count=9)

    def test_durable_operation_and_single_writer(self):
        run_id = self.service.submit(self.request)
        with process_lease(self.config.signal_dir / ".locks", "p", run_id):
            with self.assertRaises(RunBusy):
                CaptureService(self.config, self.assets).replay("p", run_id)
        result = self.service.replay("p", run_id)
        self.assertEqual(result["state"], "completed")
        self.assertEqual(self.assets.writes, [(3, 7), (7, 11), (11, 12)])
        reopened = CaptureService(self.config, self.assets)
        self.assertEqual(reopened.submit(self.request), run_id)
        self.assertEqual(reopened.replay("p", run_id), result)
        self.assertEqual(len(self.assets.writes), 3)
        with self.assertRaises(RevisionConflict):
            reopened.submit(self.request.model_copy(update={"sample_count": 10}))
        with self.assertRaises(KeyError):
            reopened.status("other", run_id)

    def test_disk_failure_preserves_progress_and_missing_block_invalidates_seal(self):
        run_id = self.service.submit(self.request)
        self.assets.unavailable = True
        interrupted = self.service.replay("p", run_id)
        self.assertEqual((interrupted["state"], interrupted["committed"]), ("interrupted", 0))
        self.assets.unavailable = False
        self.assertEqual(self.service.replay("p", run_id)["committed"], 9)
        (self.config.signal_dir / run_id / "00000001.npy").unlink()
        with self.assertRaisesRegex(ValueError, "unreadable"):
            self.service.sealed("p", run_id)
        failed = self.service.status("p", run_id)
        self.assertEqual(failed["state"], "failed")
        self.assertIsNone(failed["recording_ref"])

    def test_changed_source_is_never_appended_to_old_capture(self):
        run_id = self.service.submit(self.request)
        self.assets.sha = "b" * 64
        result = self.service.replay("p", run_id)
        self.assertEqual(result["state"], "failed")
        self.assertIn("source changed", result["error"])
        self.assertEqual(self.assets.writes, [])

    def test_configuration_rejects_wrong_schema_and_bound_root(self):
        with self.assertRaisesRegex(ValueError, "different signal directory"):
            CaptureService(self.config.model_copy(update={"signal_dir": self.root / "other"}), self.assets)
        db = sqlite3.connect(self.config.database)
        try:
            db.execute("PRAGMA user_version=27")
        finally:
            db.close()
        with self.assertRaisesRegex(ValueError, "Unsupported capture database schema"):
            CaptureService(self.config, self.assets)
        with self.assertRaisesRegex(ValueError, "registered EDF"):
            self.service.submit(self.request.model_copy(update={"record": "unknown"}))


@unittest.skipUnless(find_spec("numpy"), "capture extra is required for live sample blocks")
class AutomaticCaptureAnalysisTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.assets = AssetTools(SimpleNamespace(python=Path(sys.executable), dependency_dir=self.root,
                                                 records={}, timeout_s=10))
        self.config = CaptureConfig(database=self.root/"capture.sqlite", signal_dir=self.root/"signals",
                                    lsl_streams={"fixture": LSLSource(source_id="fixture-input", channels=("C3", "C4"),
                                                                      sampling_hz=4, unit="uV", input_kind="synthetic")})
        self.captures = CaptureService(self.config, self.assets)

    def service(self):
        service = ApplicationService(self.root/"operator", "p", FixtureClient(), self.assets, captures=self.captures)
        self.stack.callback(service.close)
        return service

    @contextmanager
    def source(self, *, gap=False):
        offset = 0

        def pull_chunk(timeout, max_samples):
            nonlocal offset
            shift = 1 if gap and offset >= 4 else 0
            stamps = [1 + i / 4 + shift for i in range(offset, offset + max_samples)]
            offset += max_samples
            return [[3.0, 4.0]] * max_samples, stamps

        yield SimpleNamespace(pull_chunk=pull_chunk), {}

    def wait(self, service, capture_id, analyses):
        deadline = monotonic() + 15
        while monotonic() < deadline:
            state = service.capture_status(capture_id)
            if state.get("analysis", {}).get("status") in analyses:
                return state
            sleep(0.03)
        self.fail(f"Capture analysis did not reach {analyses}: {state}")

    def test_recover_after_seal_then_reuse_same_run_for_concurrent_retries(self):
        request = LiveRequest(project="p", operation="recover", record="fixture", sample_count=51, auto_analyze="rms")
        capture_id = self.captures.submit_live(request)
        with patch("eeg_memory.capture.open_lsl", side_effect=lambda _source: self.source()):
            sealed = self.captures.live("p", capture_id)
        self.assertEqual(sealed["state"], "completed")
        # A receiver previously exited after commit, before an application job existed.
        service, peer = self.service(), self.service()
        retry = LiveCaptureStart(operation=request.operation, source=request.record, sample_count=request.sample_count,
                                 auto_analyze=request.auto_analyze)
        with ThreadPoolExecutor(max_workers=2) as pool:
            for result in pool.map(lambda app: app.start_live_capture(retry), (service, peer)):
                self.assertEqual(result["id"], capture_id)
        completed = self.wait(service, capture_id, {"succeeded", "failed"})
        run_id = completed["analysis"]["run_id"]
        self.assertEqual(completed["analysis"], {"run_id": run_id, "status": "succeeded",
                                                "window": {"start_s": 2, "window_s": 10}})
        conclusion = service.current_conclusion(run_id)
        self.assertEqual(conclusion["status"], "ready")
        self.assertEqual(conclusion["capture_source"]["version"], sealed["version"])
        measurement, = conclusion["evidence"]["measurements"]
        self.assertEqual(measurement["window"], {"start_s": 2, "end_s": 12})
        self.assertEqual(measurement["rms_uv"], {"C3": 3.0, "C4": 4.0})
        with service.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 1)
        reopened = self.service()
        self.assertEqual(reopened.capture_status(capture_id)["analysis"], completed["analysis"])
        report = reopened.create_report(run_id, ReportRequest(operation="report"))
        self.assertEqual(report["status"], "draft")
        self.assertEqual(report["content"]["capture_source"]["version"], sealed["version"])

    def test_short_and_interrupted_captures_never_start_analysis(self):
        service = self.service()
        for operation, count, gap, expected in (("short", 2, False, "insufficient_samples"),
                                                ("gap", 9, True, "capture_unavailable")):
            with patch("eeg_memory.capture.open_lsl", side_effect=lambda _source: self.source(gap=gap)):
                created = service.start_live_capture(LiveCaptureStart(operation=operation, source="fixture",
                                                                       sample_count=count, auto_analyze="rms"))
                finished = self.wait(service, created["id"], {expected})
            self.assertEqual(finished["analysis"], {"status": expected})
        with service.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
