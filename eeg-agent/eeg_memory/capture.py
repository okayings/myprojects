"""Local capture sessions, immutable blocks and registered EDF replay analysis."""

from contextlib import closing, contextmanager
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryFile
from time import monotonic
from typing import Literal
from uuid import uuid4

from pydantic import Field

from .asset_tools import sha256_file
from .contracts import ContractModel, Identifier
from .delegation_store import RunBusy, encoded, fingerprint, process_lease, timestamp
from .live_lsl import LSLSource, open_lsl
from .memory import RevisionConflict
from .signals import Recording, SignalTools


class CaptureConfig(ContractModel):
    database: Path
    signal_dir: Path
    lsl_streams: dict[Identifier, LSLSource] = Field(default_factory=dict)

    @classmethod
    def load(cls, path):
        path = Path(path).resolve()
        parsed = cls.model_validate_json(path.read_text(encoding="utf-8-sig"))
        return parsed.model_copy(update={"database": (path.parent / parsed.database).resolve(),
                                         "signal_dir": (path.parent / parsed.signal_dir).resolve()})


class ReplayRequest(ContractModel):
    project: Identifier
    operation: Identifier
    record: Identifier
    first_sample: int = Field(default=0, ge=0)
    sample_count: int = Field(gt=0)


class LiveRequest(ReplayRequest):
    first_sample: Literal[0] = 0
    kind: Literal["lsl"] = "lsl"
    auto_analyze: Literal["rms"] | None = None


class LiveCaptureStart(ContractModel):
    operation: Identifier
    source: Identifier
    sample_count: int = Field(gt=0, le=4_915_200)
    auto_analyze: Literal["rms"] | None = None


class CaptureIntegrityError(ValueError):
    pass


class StreamGap(OSError):
    def __init__(self, after_sample, previous_time, next_time):
        super().__init__("LSL timestamps are discontinuous; the unverified interval was excluded.")
        self.diagnostic = {"kind": "timestamp_gap", "after_sample": after_sample, "previous_time": previous_time,
                           "next_time": next_time, "delta_s": next_time - previous_time}


class CaptureService:
    def __init__(self, config, assets, *, fault=None):
        self.config = config
        self.assets = assets
        self.fault = fault
        self.root = config.signal_dir.resolve()
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with TemporaryFile(dir=self.root):
                pass
        except OSError as exc:
            raise ValueError("Capture signal directory is not writable.") from exc
        try:
            config.database.parent.mkdir(parents=True, exist_ok=True)
            self._initialize()
        except (OSError, sqlite3.Error) as exc:
            raise ValueError("Capture database is not writable or is invalid.") from exc

    @contextmanager
    def _db(self, *, write=False):
        with closing(sqlite3.connect(self.config.database, timeout=15, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()

    def _initialize(self):
        with self._db(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            application = db.execute("PRAGMA application_id").fetchone()[0]
            if version == 0 and application == 0 and not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                db.execute("CREATE TABLE capture_storage (signal_dir TEXT NOT NULL)")
                db.execute("INSERT INTO capture_storage VALUES (?)", (str(self.root),))
                db.execute("""CREATE TABLE captures (
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, operation TEXT NOT NULL, request TEXT NOT NULL,
                    source TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'created', committed INTEGER NOT NULL DEFAULT 0,
                    version TEXT, error TEXT, UNIQUE(project, operation))""")
                db.execute("""CREATE TABLE capture_chunks (
                    capture_id TEXT REFERENCES captures(id), seq INTEGER, first_sample INTEGER NOT NULL,
                    sample_count INTEGER NOT NULL, sha256 TEXT NOT NULL, received_at TEXT NOT NULL,
                    PRIMARY KEY(capture_id, seq))""")
                db.execute("PRAGMA application_id=1162168129")
                version, application = 1, 1162168129
            if version not in {1, 2} or application != 1162168129:
                raise ValueError("Unsupported capture database schema.")
            if db.execute("SELECT signal_dir FROM capture_storage").fetchone()[0] != str(self.root):
                raise ValueError("Capture database belongs to a different signal directory.")
            if version == 1:
                db.execute("""CREATE TABLE capture_live_info (
                    capture_id TEXT PRIMARY KEY REFERENCES captures(id), stop_requested INTEGER NOT NULL DEFAULT 0,
                    clock TEXT, fault TEXT)""")
                db.execute("""CREATE TABLE capture_timing (
                    capture_id TEXT, seq INTEGER, source_start REAL NOT NULL, source_end REAL NOT NULL,
                    timestamps TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(capture_id,seq),
                    FOREIGN KEY(capture_id,seq) REFERENCES capture_chunks(capture_id,seq))""")
                db.execute("PRAGMA user_version=2")

    def _snapshot(self, project, capture_id):
        with self._db() as db:
            row = db.execute("SELECT * FROM captures WHERE project=? AND id=?", (project, capture_id)).fetchone()
            if row is None:
                raise KeyError("Capture session was not found in this project.")
            blocks = db.execute("""SELECT c.seq,c.first_sample,c.sample_count,c.sha256,c.received_at,
                                t.source_start,t.source_end,t.digest AS timing_sha256 FROM capture_chunks c
                                LEFT JOIN capture_timing t USING(capture_id,seq)
                                WHERE c.capture_id=? ORDER BY c.seq""", (capture_id,)).fetchall()
        session = dict(row)
        for key in ("request", "source"):
            session[key] = json.loads(session[key])
        return session, [dict(block) for block in blocks]

    def status(self, project, capture_id):
        session, blocks = self._snapshot(project, capture_id)
        if session["state"] == "recording" and session["source"].get("origin") == "lsl_stream":
            try:
                with process_lease(self.root / ".locks", project, capture_id):
                    session, blocks = self._snapshot(project, capture_id)
                    if session["state"] == "recording":
                        self._state(capture_id, "interrupted", error="LSL receiver process stopped before sealing.")
                        session, blocks = self._snapshot(project, capture_id)
            except RunBusy:
                pass
        rate = session["source"]["recording"]["sampling_hz"]
        origin = session["source"].get("origin", "edf_replay")
        if origin == "lsl_stream":
            with self._db() as db:
                row = db.execute("SELECT * FROM capture_live_info WHERE capture_id=?", (capture_id,)).fetchone()
            session.update(stop_requested=bool(row["stop_requested"]), clock=json.loads(row["clock"]) if row["clock"] else None,
                           fault=json.loads(row["fault"]) if row["fault"] else None)
        else:
            blocks = [{key: value for key, value in block.items() if value is not None} for block in blocks]
            for block in blocks:
                block["source_time_s"] = block["first_sample"] / rate
        return {**session, "origin": origin, "unit": "uV",
                "recording_ref": capture_id if session["state"] == "completed" else None,
                "chunks": blocks}

    def completed_for_analysis(self, project):
        with self._db() as db:
            rows = db.execute("""SELECT id FROM captures WHERE project=? AND state='completed'
                                 AND json_extract(request, '$.auto_analyze')='rms' ORDER BY rowid""", (project,))
            return [row["id"] for row in rows]

    def _registered(self, record):
        source = self.assets.config.records.get(record)
        if not source or source["kind"] != "edf":
            raise ValueError("Replay requires a registered EDF recording.")
        return self.assets.replay_info(record)

    def submit(self, request):
        return self._submit(request)

    def submit_live(self, request):
        settings = self.config.lsl_streams.get(request.record)
        if settings is None:
            raise ValueError("LSL source is not registered in the capture configuration.")
        snapshot = settings.model_dump(mode="json")
        source = {"origin": "lsl_stream", "input_kind": settings.input_kind, "registration": snapshot,
                  "sha256": fingerprint(snapshot), "recording": {"channels": list(settings.channels),
                  "sampling_hz": settings.sampling_hz, "montage": "lsl-" + fingerprint(settings.channels)[:12]}}
        return self._submit(request, source)

    def _submit(self, request, live_source=None):
        payload = encoded(request.model_dump(mode="json", exclude_none=True))
        with self._db() as db:
            existing = db.execute("SELECT id,request FROM captures WHERE project=? AND operation=?",
                                  (request.project, request.operation)).fetchone()
        if existing is None:
            source = live_source if live_source is not None else self._registered(request.record)
            if live_source is None and request.first_sample + request.sample_count > source["sample_count"]:
                raise ValueError("Requested sample range exceeds the registered EDF recording.")
            with self._db(write=True) as db:
                db.execute("INSERT OR IGNORE INTO captures (id,project,operation,request,source) VALUES (?,?,?,?,?)",
                           ("cap-" + uuid4().hex, request.project, request.operation, payload, encoded(source)))
                existing = db.execute("SELECT id,request FROM captures WHERE project=? AND operation=?",
                                      (request.project, request.operation)).fetchone()
                if live_source is not None and existing["request"] == payload:
                    db.execute("INSERT OR IGNORE INTO capture_live_info(capture_id) VALUES (?)", (existing["id"],))
        if existing["request"] != payload:
            raise RevisionConflict("Operation already names another capture request.")
        return existing["id"]

    def _block_path(self, capture_id, seq):
        return self.root / capture_id / f"{seq:08d}.npy"

    def _validate_blocks(self, session, blocks):
        request = session["request"]
        offset = request["first_sample"]
        rate = session["source"]["recording"]["sampling_hz"]
        live = session["source"].get("origin") == "lsl_stream"
        limit = offset + request["sample_count"]
        for seq, block in enumerate(blocks):
            path = self._block_path(session["id"], seq)
            size = block["sample_count"] if live else min(rate, limit - offset)
            try:
                digest = sha256_file(path)
            except OSError as exc:
                raise CaptureIntegrityError("A committed replay block is unreadable.") from exc
            if (not 0 < size <= min(rate, limit - offset)
                    or (block["seq"], block["first_sample"], block["sample_count"]) != (seq, offset, size)
                    or (live and block["timing_sha256"] is None)
                    or digest != block["sha256"]):
                raise CaptureIntegrityError("A committed replay block failed continuity or checksum validation.")
            offset += size
        if offset - request["first_sample"] != session["committed"]:
            raise CaptureIntegrityError("Committed replay progress does not match the block index.")

    @staticmethod
    def _version(session, blocks):
        content = [(block["first_sample"], block["sample_count"], block["sha256"]) for block in blocks]
        if session["source"].get("origin") == "lsl_stream":
            return fingerprint(["lsl-capture-v1", session["source"], content, [block["timing_sha256"] for block in blocks]])
        return fingerprint(["edf-replay-v1", session["source"], content])

    def _state(self, capture_id, state, *, error=None, version=None):
        with self._db(write=True) as db:
            db.execute("UPDATE captures SET state=?, error=?, version=COALESCE(?,version) WHERE id=?",
                       (state, error, version, capture_id))

    def _write_block(self, capture_id, record, seq, first, end):
        self._publish_block(capture_id, seq, first, end - first,
                            lambda path: self.assets.replay_block(record, first, end, path))

    def _publish_block(self, capture_id, seq, first, count, write, times=None):
        path = self._block_path(capture_id, seq)
        path.parent.mkdir(exist_ok=True)
        staged = path.with_suffix(".tmp")
        try:
            write(staged)
            with staged.open("r+b") as handle:
                os.fsync(handle.fileno())
            digest = sha256_file(staged)
            if path.exists():
                if sha256_file(path) != digest:
                    raise CaptureIntegrityError("Uncommitted replay block does not match the registered EDF.")
            else:
                staged.replace(path)
            if self.fault:
                self.fault("file_published", seq)
            with self._db(write=True) as db:
                db.execute("INSERT INTO capture_chunks VALUES (?,?,?,?,?,?)",
                           (capture_id, seq, first, count, digest, timestamp()))
                if times is not None:
                    db.execute("INSERT INTO capture_timing VALUES (?,?,?,?,?,?)",
                               (capture_id, seq, times[0], times[-1], encoded(times), fingerprint(times)))
                db.execute("UPDATE captures SET committed=committed+? WHERE id=?", (count, capture_id))
            if self.fault:
                self.fault("block_committed", seq)
        finally:
            staged.unlink(missing_ok=True)

    def replay(self, project, capture_id):
        with process_lease(self.root / ".locks", project, capture_id):
            session, blocks = self._snapshot(project, capture_id)
            request = session["request"]
            if request.get("kind") == "lsl":
                raise ValueError("LSL interruptions require a new capture operation to verify continuity.")
            if session["state"] in {"completed", "failed"}:
                return self.status(project, capture_id)
            rate = session["source"]["recording"]["sampling_hz"]
            first = request["first_sample"] + session["committed"]
            limit = request["first_sample"] + request["sample_count"]
            try:
                self._validate_blocks(session, blocks)
                if self._registered(request["record"]) != session["source"]:
                    raise CaptureIntegrityError("Registered EDF source changed since capture began.")
                self._state(capture_id, "replaying")
                for seq, start in enumerate(range(first, limit, rate), start=len(blocks)):
                    self._write_block(capture_id, request["record"], seq, start, min(start + rate, limit))
                current, manifest = self._snapshot(project, capture_id)
                self._validate_blocks(current, manifest)
                self._state(capture_id, "completed", version=self._version(current, manifest))
            except KeyboardInterrupt:
                self._state(capture_id, "interrupted", error="Replay was stopped by the operator.")
                raise
            except (OSError, TimeoutError):
                self._state(capture_id, "interrupted", error="Replay storage or worker is unavailable.")
            except ValueError as exc:
                self._state(capture_id, "failed", error=str(exc))
        return self.status(project, capture_id)

    def _live_control(self, capture_id, **fields):
        if fields:
            with self._db(write=True) as db:
                for key, value in fields.items():
                    db.execute(f"UPDATE capture_live_info SET {key}=? WHERE capture_id=?", (value, capture_id))
        with self._db() as db:
            return db.execute("SELECT * FROM capture_live_info WHERE capture_id=?", (capture_id,)).fetchone()

    def stop(self, project, capture_id):
        session, _ = self._snapshot(project, capture_id)
        if session["source"].get("origin") != "lsl_stream":
            raise ValueError("Use a live LSL capture ID when requesting a stop.")
        if session["state"] in {"created", "recording"}:
            self._live_control(capture_id, stop_requested=1)
        return self.status(project, capture_id)

    def preview(self, project, capture_id):
        try:
            import numpy as np
        except ImportError as exc:
            raise ValueError("Install the capture extra to enable the local wave preview.") from exc
        session, blocks = self._snapshot(project, capture_id)
        channels = session["source"]["recording"]["channels"]
        rate = session["source"]["recording"]["sampling_hz"]
        values = []
        for block in blocks[-2:]:
            data = self._block_path(capture_id, block["seq"]).read_bytes()
            if hashlib.sha256(data).hexdigest() != block["sha256"]:
                raise CaptureIntegrityError("Committed capture preview checksum changed.")
            samples = np.load(BytesIO(data), allow_pickle=False)
            if samples.dtype != np.dtype("<f8") or samples.shape != (len(channels), block["sample_count"]):
                raise CaptureIntegrityError("Committed capture preview layout is invalid.")
            values.append(samples[:8])
        traces = []
        stride = 1
        if values:
            joined = np.concatenate(values, axis=1)
            stride = max(1, math.ceil(joined.shape[1] / 128))
            traces = [{"channel": channel, "uv": samples[::stride].tolist()}
                      for channel, samples in zip(channels, joined)]
        return {"capture_id": capture_id, "committed": session["committed"], "unit": "uV", "sample_rate": rate,
                "display_stride": stride, "traces": traces}

    def _write_live_block(self, capture_id, seq, first, samples, times, source):
        import numpy as np

        values = np.asarray(samples, dtype="<f8").T
        values *= {"uV": 1, "mV": 1000, "V": 1_000_000}[source.unit]
        if values.shape != (len(source.channels), len(times)) or not np.isfinite(values).all():
            raise CaptureIntegrityError("LSL sample shape or values are invalid.")

        def write(path):
            with path.open("wb") as stream:
                np.save(stream, values, allow_pickle=False)

        self._publish_block(capture_id, seq, first, len(times), write, times)

    def _record_stream(self, capture_id, request, source, inlet):
        limit, rate = request["sample_count"], source.sampling_hz
        first = seq = 0
        previous, last_data = None, monotonic()
        samples, times = [], []
        while first + len(times) < limit and not self._live_control(capture_id)["stop_requested"]:
            target = min(rate, limit - first) - len(times)
            chunk, stamps = inlet.pull_chunk(timeout=0.2, max_samples=target)
            if not stamps:
                if monotonic() - last_data >= source.idle_timeout_s:
                    raise TimeoutError("No EEG samples arrived before the LSL idle timeout.")
                continue
            last_data = monotonic()
            if len(chunk) != len(stamps) or not all(math.isfinite(stamp) for stamp in stamps):
                raise CaptureIntegrityError("LSL returned invalid samples or source timestamps.")
            for index, stamp in enumerate(stamps):
                if previous is not None and not 0 < stamp - previous <= 2.5 / rate:
                    raise StreamGap(first + len(times) + index - 1, previous, stamp)
                previous = stamp
            samples.extend(chunk)
            times.extend(stamps)
            if len(times) == min(rate, limit - first):
                self._write_live_block(capture_id, seq, first, samples, times, source)
                first, seq = first + len(times), seq + 1
                samples, times = [], []
        if times:
            self._write_live_block(capture_id, seq, first, samples, times, source)
            first += len(times)
        return first

    def live(self, project, capture_id):
        with process_lease(self.root / ".locks", project, capture_id):
            session, _ = self._snapshot(project, capture_id)
            request = session["request"]
            if request.get("kind") != "lsl":
                raise ValueError("The selected capture does not use LSL.")
            if session["state"] != "created":
                if session["state"] == "recording":
                    self._state(capture_id, "interrupted", error="Previous LSL receiver stopped before sealing.")
                return self.status(project, capture_id)
            source = LSLSource.model_validate(session["source"]["registration"])
            try:
                if self.config.lsl_streams.get(request["record"]) != source:
                    raise CaptureIntegrityError("LSL registration changed before capture started.")
                self._state(capture_id, "recording")
                if self._live_control(capture_id)["stop_requested"]:
                    raise OSError("Stopped before any EEG samples were received.")
                with open_lsl(source) as (inlet, clock):
                    self._live_control(capture_id, clock=encoded(clock))
                    if not self._record_stream(capture_id, request, source, inlet):
                        raise OSError("Stopped before any EEG samples were received.")
                current, manifest = self._snapshot(project, capture_id)
                self._validate_blocks(current, manifest)
                self._state(capture_id, "completed", version=self._version(current, manifest))
            except KeyboardInterrupt:
                self._state(capture_id, "interrupted", error="LSL receiver was interrupted by the operator.")
                raise
            except StreamGap as exc:
                self._live_control(capture_id, fault=encoded(exc.diagnostic))
                self._state(capture_id, "interrupted", error=str(exc))
            except OSError as exc:
                self._state(capture_id, "interrupted", error=str(exc))
            except (ValueError, ImportError) as exc:
                self._state(capture_id, "failed", error=str(exc))
        return self.status(project, capture_id)

    def sealed(self, project, capture_id):
        session, blocks = self._snapshot(project, capture_id)
        if session["state"] != "completed":
            raise ValueError("Analysis requires a completed replay recording.")
        try:
            self._validate_blocks(session, blocks)
            if session["version"] != self._version(session, blocks):
                raise CaptureIntegrityError("Sealed recording version does not match its block manifest.")
        except CaptureIntegrityError as exc:
            self._state(capture_id, "failed", error=str(exc))
            raise
        return session, blocks


class CaptureSignals(SignalTools):
    def __init__(self, service, project, recording_ref):
        self.service, self.project, self.recording_ref = service, project, recording_ref

    @property
    def registered_records(self):
        return frozenset((self.recording_ref,))

    @property
    def config(self):
        return self

    def public(self):
        session, _ = self.service.sealed(self.project, self.recording_ref)
        return self.source(session)

    @staticmethod
    def source(session):
        origin = session["source"].get("origin", "edf_replay")
        source = {"recording_ref": session["id"], "version": session["version"], "origin": origin,
                  "source_record": session["request"]["record"], "source_first_sample": session["request"]["first_sample"],
                  "sample_count": session["committed"]}
        if origin == "edf_replay":
            return {**source, "source_sha256": session["source"]["sha256"]}
        return {**source, "registration_sha256": session["source"]["sha256"], "input_kind": session["source"]["input_kind"]}

    def inspect(self, record_id):
        if record_id != self.recording_ref:
            raise ValueError("Recording is outside the bound capture scope.")
        session, _ = self.service.sealed(self.project, record_id)
        details = session["source"]["recording"]
        return Recording(sampling_hz=details["sampling_hz"], montage=details["montage"],
                         duration_s=session["committed"] // details["sampling_hz"],
                         channels=tuple(details["channels"]), implementation="lsl-capture-v1"
                         if session["source"].get("origin") == "lsl_stream" else "edf-replay-v1")

    def measure(self, record, details, start, end):
        if record != self.recording_ref or not 0 <= start < end <= details.duration_s or end - start > 60:
            raise ValueError("RMS window falls outside the sealed replay recording.")
        session, manifest = self.service.sealed(self.project, record)
        origin = session["request"]["first_sample"]
        start, end = origin + start * details.sampling_hz, origin + end * details.sampling_hz
        chunks = []
        for block in manifest:
            first = block["first_sample"]
            stop = first + block["sample_count"]
            if stop > start and first < end:
                chunks.append({"path": str(self.service._block_path(record, block["seq"])),
                               "sha256": block["sha256"], "sample_count": block["sample_count"],
                               "start": max(start, first) - first, "end": min(end, stop) - first})
        return self.service.assets.replay_rms(details.channels, chunks)


def run_command(args):
    from .asset_tools import AssetConfig, AssetTools
    from .orchestrator import DelegationRequest, open_runtime

    if not args.capture_config:
        raise ValueError("Capture commands require --capture-config.")
    assets = None
    if args.command in {"capture-replay", "capture-resume", "capture-analyze"}:
        if not args.assets:
            raise ValueError("Replay and analysis require the scientific runtime registry via --assets.")
        assets = AssetTools(AssetConfig.load(args.assets, verify_record_paths=False))
    service = CaptureService(CaptureConfig.load(args.capture_config), assets)
    if args.command == "capture-replay":
        request = ReplayRequest(project=args.project, operation=args.operation, record=args.record,
                                first_sample=args.first_sample, sample_count=args.samples)
        return service.replay(args.project, service.submit(request))
    if args.command == "capture-live":
        request = LiveRequest(project=args.project, operation=args.operation, record=args.record, sample_count=args.samples)
        return service.live(args.project, service.submit_live(request))
    if args.command == "capture-stop":
        return service.stop(args.project, args.capture_id)
    if args.command == "capture-resume":
        return service.replay(args.project, args.capture_id)
    if args.command == "capture-status":
        return service.status(args.project, args.capture_id)

    sealed, _ = service.sealed(args.project, args.capture_id)
    if args.mode in {"emotion", "identity"}:
        details = sealed["source"]["recording"]
        expected = "30 native channels at 250 Hz" if args.mode == "emotion" else "18 native channels at 300 Hz"
        raise ValueError(f"Capture has {len(details['channels'])} channels at {details['sampling_hz']} Hz. "
                         f"{args.mode} requires {expected} and its validated native input recipe.")
    signals = CaptureSignals(service, args.project, args.capture_id)
    recording = signals.inspect(args.capture_id)
    if args.window is None and recording.duration_s <= args.start:
        raise ValueError("Analysis requires at least one full second in the sealed window.")
    window = args.window if args.window is not None else min(60, recording.duration_s - args.start)
    request = DelegationRequest(project=args.project, thread=args.thread or args.capture_id,
                                record=args.capture_id, mode=args.mode, start_s=args.start, window_s=window)
    source = signals.source(sealed)
    with open_runtime(args.db_dir, signals=signals) as runtime:
        runtime.store.create(request.project, request.thread, request.model_dump(mode="json"))
        runtime.store.put_object(request.project, request.thread, "runtime", "capture-source", {}, source)
        return {**runtime.run(request), "capture_source": source}
