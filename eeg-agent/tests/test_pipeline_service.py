from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from eeg_memory.analysis_policy import LocalReplayController
from eeg_memory.application import ApplicationService
from eeg_memory.asset_worker import validate_edf_layout
from eeg_memory.signals import SignalTools
from eeg_memory.web_ui import create_app


class ReplayWorkbenchTest(unittest.TestCase):
    @staticmethod
    def sign_in(client, email):
        account = {"name": "Replay Fixture", "email": email, "password": "valid-fixture-password"}
        created = client.post("/api/register", json=account)
        created.raise_for_status()
        client.post("/api/verify", json={"email": email, "code": created.json()["local_code"]}).raise_for_status()
        client.post("/api/login", json={key: account[key] for key in ("email", "password")}).raise_for_status()

    def test_selected_eeg_runs_real_tools_and_is_visible_only_to_owner(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assets = SignalTools()
            assets.config = SimpleNamespace(records={"demo-a": {"kind": "edf", "sha256": "a"*64}})
            app = ApplicationService(root/"service", "replay-test", LocalReplayController(), assets)
            with TestClient(create_app(root/"accounts", replay=app)) as client:
                self.assertEqual(client.get("/api/replay/sources").status_code, 401)
                self.sign_in(client, "replay-first@example.invalid")
                self.assertEqual(client.get("/api/replay/sources").json()["sources"][0]["mode"], "rms")
                match = client.post("/api/replay/match", json={"sha256": "a"*64}).json()
                self.assertEqual([item["source"] for item in match["sources"]], ["asset-demo-a"])
                body = {"operation": "selection", "source": "asset-demo-a", "file_sha256": "a"*64}
                mismatch = client.post("/api/replay/runs", json={**body, "file_sha256": "b"*64})
                self.assertEqual(mismatch.status_code, 409)
                self.assertEqual(client.get("/api/replay/runs").json(), {"runs": []})
                started = client.post("/api/replay/runs", json=body)
                started.raise_for_status()
                run = started.json()
                run_id = run["run_id"]
                deadline = monotonic()+15
                while run["status"] in {"queued", "running"} and monotonic() < deadline:
                    sleep(.03)
                    run = client.get(f"/api/replay/runs/{run_id}").json()
                self.assertEqual(run["status"], "succeeded", run)
                self.assertEqual(run["controller"], "offline_policy")
                self.assertEqual(run["source"]["record"], "demo-a")
                self.assertEqual([call["tool"] for call in run["trace"]],
                                 ["inspect_recording", "read_protocol", "measure_rms", "feature_summary"])
                self.assertIn("measurements", run["result"])
                self.assertEqual(client.post("/api/replay/runs", json=body).json()["run_id"], run_id)
                self.assertEqual(len(client.get("/api/replay/runs").json()["runs"]), 1)
                client.post("/api/logout").raise_for_status()
                self.sign_in(client, "replay-second@example.invalid")
                self.assertEqual(client.get(f"/api/replay/runs/{run_id}").status_code, 404)
                self.assertEqual(client.get("/api/replay/runs").json(), {"runs": []})

    def test_file_match_returns_all_registered_windows_without_exposing_paths(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assets = SignalTools()
            assets.config = SimpleNamespace(records={
                identifier: {"kind": "emotion", "sha256": "c"*64, "sample_start": start,
                             "path": "private.mat", "variable": "private-variable"}
                for identifier, start in (("window-1", 0), ("window-2", 2500))})
            app = ApplicationService(root/"service", "replay-test", LocalReplayController(), assets)
            with TestClient(create_app(root/"accounts", replay=app)) as client:
                self.assertEqual(client.post("/api/replay/match", json={"sha256": "c"*64}).status_code, 401)
                self.sign_in(client, "windows@example.invalid")
                self.assertEqual(client.post("/api/replay/match", json={"sha256": "private.mat"}).status_code, 422)
                self.assertEqual(client.post("/api/replay/match", json={"sha256": "d"*64}).json(), {"sources": []})
                reply = client.post("/api/replay/match", json={"sha256": "c"*64})
                reply.raise_for_status()
                self.assertNotIn("private", reply.text)
                self.assertEqual([(row["record"], row["start_sample"]) for row in reply.json()["sources"]],
                                 [("window-1", 0), ("window-2", 2500)])

    def test_edf_upload_requires_authentication_and_enforces_the_stream_limit(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            assets = SignalTools()
            assets.config = SimpleNamespace(records={})
            replay = ApplicationService(root/"operator", "replay-test", LocalReplayController(), assets)
            with TestClient(create_app(root/"accounts", replay=replay)) as client:
                url = "/api/replay/inputs/edf"
                headers = {"Content-Type": "application/octet-stream"}
                self.assertEqual(client.post(url, content=b"1234", headers=headers).status_code, 401)
                self.sign_in(client, "new-input@example.invalid")
                self.assertEqual(client.post(url, json={"path": "record.edf"}).status_code, 415)
                self.assertEqual(client.post(url, content=b"", headers=headers).status_code, 422)
                with patch("eeg_memory.web_ui.MAX_EEG_FILE_BYTES", 3):
                    self.assertEqual(client.post(url, content=b"1234", headers=headers).status_code, 413)
                self.assertEqual(list(replay.input_folder.iterdir()), [])

    def test_fresh_edf_layout_detects_a_truncated_last_record(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/"session.edf"
            header = bytearray(b" " * 512)
            header[:8] = b"0       "
            header[184:192] = b"512     "
            header[236:244] = b"2       "
            header[252:256] = b"1   "
            header[472:480] = b"64      "
            payload = bytes(header) + bytes(2 * 2 * 64)
            path.write_bytes(payload)
            validate_edf_layout(path)
            path.write_bytes(payload[:-2])
            with self.assertRaisesRegex(ValueError, "truncated"):
                validate_edf_layout(path)

    def test_mat_draft_is_account_bound_and_configuration_versions_are_distinct(self):
        class MatFixture(SignalTools):
            config = SimpleNamespace(records={})

            def inspect_mat(self, path, checksum):
                return {"format": "classic", "variables": [{"name": "eeg", "shape": [2, 128], "dtype": "single"}]}

            def for_input(self, record, path, checksum, *, mat=None):
                if mat["channel_names"] and len(mat["channel_names"]) != 2:
                    raise ValueError("MAT channel count differs.")
                return self

            def inspect_quality(self, record):
                return {"recording": {"sampling_hz": 64, "channels": ["C3", "C4"], "duration_s": 2},
                        "quality": {"finite": True, "flat_channels": 0, "window_s": 2}}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            replay = ApplicationService(root/"operator", "replay-test", LocalReplayController(), MatFixture())
            with TestClient(create_app(root/"accounts", replay=replay)) as client:
                base = "/api/replay/inputs/mat"
                headers = {"Content-Type": "application/octet-stream"}
                self.assertEqual(client.post(base, content=b"fixture", headers=headers).status_code, 401)
                self.sign_in(client, "mat-owner@example.invalid")
                upload = client.post(base, content=b"fixture", headers=headers)
                upload.raise_for_status()
                self.assertEqual(upload.json()["variables"][0]["shape"], [2, 128])
                config = {"sha256": upload.json()["sha256"], "variable": "eeg", "layout": "channels_first",
                          "sampling_hz": 64, "unit": "uV", "channel_names": ["C3", "C4"]}
                self.assertEqual(client.post(base+"/configure", json={**config, "channel_names": ["C3"]}).status_code, 422)
                source = client.post(base+"/configure", json=config)
                source.raise_for_status()
                first = source.json()["source"]
                self.assertEqual(first["mode"], "rms")
                self.assertEqual(client.post(base+"/configure", json=config).json()["source"], first)
                quality = client.post(base+"/configure", json={**config, "unit": "unknown"}).json()["source"]
                self.assertEqual(quality["mode"], "quality")
                self.assertNotEqual(quality["version"], first["version"])
                client.post("/api/logout").raise_for_status()
                self.sign_in(client, "mat-other@example.invalid")
                self.assertEqual(client.post(base+"/configure", json=config).status_code, 404)
                self.assertEqual(client.post("/api/replay/runs", json={"operation": "wrong-owner",
                                                                       "source": first["source"]}).status_code, 404)
