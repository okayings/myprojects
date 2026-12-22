"""Immutable local recordings and prepared inputs shared by scientific recipes."""

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from .asset_tools import sha256_file


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class RecordingSnapshot:
    project: str
    recording_ref: str
    provenance: str
    channels: tuple[str, ...]
    sampling_hz: int
    unit: str
    reference: str
    sample_count: int
    paradigm: str
    events: tuple[tuple[int, int], ...]
    source_fingerprint: str
    samples_sha256: str
    schema: str = "eeg-recording-snapshot-v1"

    @property
    def version(self):
        return fingerprint(asdict(self))


@dataclass(frozen=True)
class PreparedEEGRef:
    snapshot_version: str
    source_sha256: str
    source_window: tuple[int, int]
    shape: tuple[int, int]
    sampling_hz: int
    channels: tuple[str, ...]
    unit: str
    recipe: str
    recipe_sha256: str
    model_manifest_sha256: str
    path: Path
    sha256: str
    dtype: str = "float32"


def _publish(path, write):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as staged:
        temporary = Path(staged.name)
        try:
            write(staged)
            staged.flush()
            os.fsync(staged.fileno())
        except BaseException:
            staged.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        checksum = sha256_file(temporary)
        try:
            # Atomic publication without replacing a concurrent writer's file.
            os.link(temporary, path)
        except FileExistsError:
            if sha256_file(path) != checksum:
                raise ValueError("Existing immutable artifact differs from this input.") from None
        return checksum
    finally:
        temporary.unlink(missing_ok=True)


def _check_layout(samples, channels):
    if (samples.ndim != 2 or samples.shape[0] != len(channels) or samples.shape[1] == 0
            or any(not name.strip() for name in channels)
            or len({name.casefold() for name in channels}) != len(channels)):
        raise ValueError("Recording must have named, distinct channels and nonempty data.")
    if not np.isfinite(samples).all():
        raise ValueError("Recording contains nonfinite samples.")


def seal_recording(root, samples, *, project, recording_ref, provenance, channels, sampling_hz, unit,
                   reference, source_fingerprint, paradigm="", events=()):
    root = Path(root).resolve()
    array = np.asarray(samples, dtype="<f8", order="C")
    channels = tuple(channels)
    _check_layout(array, channels)
    if type(sampling_hz) is not int or sampling_hz <= 0 or not project or not recording_ref or not unit or not reference:
        raise ValueError("Recording requires explicit project, source, sampling rate, units and reference.")
    events = tuple(tuple(marker) for marker in events)
    if (any(type(pos) is not int or type(code) is not int or not 0 <= pos <= array.shape[1] for pos, code in events)
            or any(second[0] < first[0] for first, second in zip(events, events[1:]))):
        raise ValueError("Recording event indices are invalid or out of order.")
    # Content-addressed samples can be shared by identical immutable snapshots.
    array_key = fingerprint([array.shape, hashlib.sha256(array.tobytes()).hexdigest()])
    checksum = _publish(root / f"{array_key}.npy", lambda stream: np.save(stream, array, allow_pickle=False))
    snapshot = RecordingSnapshot(project, recording_ref, provenance, channels, sampling_hz, unit, reference,
                                 array.shape[1], paradigm, events, source_fingerprint, checksum)
    content = {**asdict(snapshot), "samples_key": array_key}
    _publish(root / f"{snapshot.version}.json", lambda stream: stream.write(json.dumps(content, sort_keys=True).encode()))
    return snapshot


def read_recording(root, snapshot_version):
    if len(snapshot_version) != 64 or any(char not in "0123456789abcdef" for char in snapshot_version):
        raise ValueError("Invalid snapshot version.")
    root = Path(root).resolve()
    content = json.loads((root / f"{snapshot_version}.json").read_text(encoding="utf-8"))
    key = content.pop("samples_key")
    if len(key) != 64 or any(char not in "0123456789abcdef" for char in key):
        raise ValueError("Invalid sample content ID.")
    content["channels"] = tuple(content["channels"])
    content["events"] = tuple(tuple(marker) for marker in content["events"])
    snapshot = RecordingSnapshot(**content)
    if snapshot.schema != "eeg-recording-snapshot-v1" or snapshot.version != snapshot_version:
        raise ValueError("Recording snapshot fingerprint changed.")
    path = root / f"{key}.npy"
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != snapshot.samples_sha256:
            raise ValueError("Recording samples checksum changed.")
        stream.seek(0)
        array = np.load(stream, allow_pickle=False)
    if array.dtype != np.dtype("<f8") or array.shape != (len(snapshot.channels), snapshot.sample_count):
        raise ValueError("Recording sample layout changed.")
    _check_layout(array, snapshot.channels)
    return snapshot, array


def channel_order(channels, required, aliases=None):
    aliases = aliases or {}
    positions = {}
    for index, name in enumerate(channels):
        label = aliases.get(name.casefold(), name.casefold())
        if label in positions:
            raise ValueError(f"Ambiguous EEG channel mapping: {label}.")
        positions[label] = index
    try:
        return [positions[name.casefold()] for name in required]
    except KeyError as exc:
        raise ValueError(f"Required EEG channel is missing: {exc.args[0]}.") from None


def write_prepared(root, snapshot, profile, recipe_settings, start, stop, samples):
    values = np.asarray(samples, dtype="<f4", order="C")
    if (values.shape != (len(profile.channels), profile.samples) or not np.isfinite(values).all()
            or np.any(np.ptp(values.astype(np.float64), axis=1) == 0)):
        raise ValueError("Prepared EEG has the wrong shape, nonfinite data or a constant channel.")
    recipe_sha256 = fingerprint([profile.recipe, profile.channels, profile.sampling_hz, recipe_settings])
    key = fingerprint([snapshot.version, profile.manifest_sha256, recipe_sha256, start, stop])
    path = Path(root).resolve() / f"{key}.npy"
    digest = _publish(path, lambda stream: np.save(stream, values, allow_pickle=False))
    return PreparedEEGRef(snapshot.version, snapshot.samples_sha256, (start, stop), values.shape,
                          profile.sampling_hz, profile.channels, snapshot.unit, profile.recipe, recipe_sha256,
                          profile.manifest_sha256, path, digest)
