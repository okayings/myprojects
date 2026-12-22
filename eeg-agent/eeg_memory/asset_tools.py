"""Backend-owned local EEG/model assets; no paths or raw arrays in LLM inputs."""

from dataclasses import asdict, dataclass, replace
import hashlib
import json
from pathlib import Path
import re
import subprocess

from .signals import Recording, SignalTools


def sha256_file(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@dataclass(frozen=True)
class AssetConfig:
    python: Path
    model_root: Path | None
    dependency_dir: Path | None
    records: dict
    model_manifest_sha256: str | None
    timeout_s: int = 180

    @classmethod
    def load(cls, path, *, verify_record_paths=True):
        source = Path(path).resolve()
        data = json.loads(source.read_text(encoding="utf-8-sig"))
        config = cls(**{**data, "python": Path(data["python"]),
                        "model_root": Path(data["model_root"]),
                        "dependency_dir": Path(data["dependency_dir"])})
        if not config.python.is_file() or not config.model_root.is_dir():
            raise ValueError("Configured EEG worker or frozen model is unavailable.")
        if not 1 <= config.timeout_s <= 300:
            raise ValueError("Worker timeout must be within 300 seconds.")
        if sha256_file(config.model_root / "SHA256SUMS.json") != config.model_manifest_sha256:
            raise ValueError("Frozen model manifest changed.")
        for name, record in config.records.items():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
                raise ValueError("Invalid registered record ID.")
            if record.get("kind") not in {"emotion", "edf"}:
                raise ValueError("Unsupported registered recording kind.")
            if (verify_record_paths and not Path(record["path"]).is_file()) or not re.fullmatch(r"[a-f0-9]{64}", record["sha256"]):
                raise ValueError("Registered recording or hash is unavailable.")
        return config

    def public(self):
        return {"model_manifest_sha256": self.model_manifest_sha256,
                "record_spec_sha256": hashlib.sha256(json.dumps(self.records, sort_keys=True).encode()).hexdigest(),
                "record_hashes": {name: record["sha256"] for name, record in self.records.items()}}


class AssetTools(SignalTools):
    def __init__(self, config: AssetConfig):
        self.config = config

    @property
    def registered_records(self):
        return frozenset(self.config.records)

    def for_input(self, record, path, checksum, *, mat=None):
        entry = {"kind": "edf", "path": str(path), "sha256": checksum, "direct_input": True}
        if mat is not None:
            entry.update(kind="mat_input", mat=mat)
        return AssetTools(replace(self.config, records={record: entry}))

    def inspect_mat(self, path, checksum):
        return self.for_input("mat-intake", path, checksum, mat={})._worker("mat_variables", "mat-intake")

    @classmethod
    def edf_only(cls, python):
        return cls(AssetConfig(Path(python), None, None, {}, None))

    def _worker(self, action, record, **arguments):
        if record not in self.registered_records:
            raise ValueError("Recording is not registered.")
        payload = {"action": action, "record_id": record, "record": self.config.records[record],
                   "model_root": str(self.config.model_root),
                   "dependency_dir": str(self.config.dependency_dir) if self.config.dependency_dir else "",
                   "model_manifest_sha256": self.config.model_manifest_sha256, **arguments}
        return self._invoke(payload)

    def _invoke(self, payload):
        try:
            process = subprocess.run(
                [str(self.config.python), "-B", str(Path(__file__).with_name("asset_worker.py"))],
                input=json.dumps(payload), capture_output=True, encoding="utf-8", errors="replace",
                timeout=self.config.timeout_s,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("EEG/model worker timed out.") from None
        if process.returncode:
            # Raw library errors can contain filesystem paths; return a bounded public envelope.
            try:
                failure = json.loads(process.stdout)
                error = failure.get("error", "EEG/model worker failed.")
            except (ValueError, AttributeError):
                error = "EEG/model worker failed. Check the isolated runtime dependencies."
                failure = {}
            if payload["action"] == "edf_block" and failure.get("io_failure"):
                raise OSError(error)
            raise ValueError(error)
        return json.loads(process.stdout)

    def inspect(self, record_id):
        return Recording(**self._worker("inspect", record_id)["recording"])

    def inspect_quality(self, record_id):
        return self._worker("inspect", record_id)

    def prepare(self, record_id, output: Path):
        return self._worker("prepare", record_id, output=str(output.resolve()))

    def classify(self, record_id, artifact: dict):
        return self._worker("classify", record_id, artifact=artifact)

    def classify_prepared(self, record_id, prepared):
        artifact = {**asdict(prepared), "path": str(prepared.path)}
        return self._invoke({"action": "classify_prepared", "record_id": record_id, "artifact": artifact,
                             "model_root": str(self.config.model_root), "dependency_dir": str(self.config.dependency_dir),
                             "model_manifest_sha256": self.config.model_manifest_sha256})

    def measure(self, record, details, start, end):
        if self.config.records[record]["kind"] not in {"edf", "mat_input"}:
            raise ValueError("Native-scale emotion records are not registered as microvolt RMS inputs.")
        return self._worker("rms", record, start_s=start, end_s=end)["rms_uv"]

    def replay_info(self, record):
        return self._worker("edf_info", record)

    def replay_block(self, record, start, end, output):
        self._worker("edf_block", record, start_sample=start, end_sample=end, output=str(output))

    def replay_rms(self, channels, chunks):
        return self._invoke({"action": "sealed_rms", "dependency_dir": str(self.config.dependency_dir),
                             "channels": channels, "chunks": chunks})["rms_uv"]
