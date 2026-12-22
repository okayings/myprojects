"""Pinned local scientific assets for the two EEG input recipes."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import subprocess

from .asset_tools import sha256_file


IDENTITY_CHANNELS = ("P3", "C3", "F3", "Fz", "F4", "C4", "P4", "Cz", "Fp1", "Fp2",
                     "T3", "T5", "O1", "O2", "F7", "F8", "T6", "T4")
EMOTION_ARCHIVE_SHA256 = "6fce4c0ddaa1520b59553d457d97c423d694bba29e03eba1a8b407aaa94274b5"


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def checked_file(root, name, expected):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or not re.fullmatch("[0-9a-f]{64}", expected):
        raise ValueError("Invalid path or fingerprint in frozen asset manifest.")
    if sha256_file(path) != expected:
        raise ValueError(f"Frozen asset checksum changed: {path.relative_to(root)}")
    return path


@dataclass(frozen=True)
class ModelProfile:
    model_id: str
    root: Path
    worker: Path
    dependencies: Path | None
    manifest_sha256: str
    recipe: str
    channels: tuple[str, ...]
    sampling_hz: int
    samples: int
    policies: tuple[str, ...]
    calibration_sha256: str | None = None


def load_model_profiles(path):
    config = read_json(path)
    if config["schema"] != "eeg-model-profiles-v1":
        raise ValueError("Unsupported model profiles schema.")
    emotion = config["emotion"]
    root = Path(emotion["root"]).resolve()
    manifest = checked_file(root, "SHA256SUMS.json", emotion["manifest_sha256"])
    files = read_json(manifest)
    for name, expected in files.items():
        checked_file(root, name, expected)
    settings = read_json(checked_file(root, "configs/model.json", files["configs/model.json"]))
    channels = tuple(settings["input_native_channels"])
    if len(channels) != 30 or len(set(channels)) != 30:
        raise ValueError("Frozen emotion input channel order is invalid.")
    emotion_profile = ModelProfile("frozen-best8271-independent-v1", root,
                                   Path(emotion["worker"]).resolve(), Path(emotion["dependencies"]).resolve(),
                                   emotion["manifest_sha256"], "frozen8271-native10s-v1", channels, 250, 2500,
                                   ("owning-held-fold-independent-window", "unseen-independent-window"))
    identity = config["identity"]
    root = Path(identity["root"]).resolve()
    manifest = checked_file(root, "manifest.json", identity["manifest_sha256"])
    settings = read_json(manifest)
    if (settings["schema"], settings["channels"], settings["sampling_hz"], settings["samples"]) != (
            "identity-car-v1", 18, 300, 1200):
        raise ValueError("Unsupported frozen identity calibration format.")
    files = settings["files"]
    # Preflight the frozen model, its code, and calibration, without loading private query data.
    queries = {row["file"] for row in settings["records"].values()}
    for name, expected in files.items():
        if name not in queries:
            checked_file(root, name, expected)
    protocol = read_json(checked_file(root, "training-protocol.json", files["training-protocol.json"]))
    calibration = read_json(checked_file(root, "calibration.json", files["calibration.json"]))
    if (protocol["models"]["mixed_car_full"] != files["model.pt"]
            or protocol["scale_sha256"] != files["scale.npy"]
            or settings["threshold_version"] != files["calibration.json"]
            or settings["threshold"] != calibration["calibration"]["threshold"]
            or not -1 <= settings["threshold"] <= 1):
        raise ValueError("Identity model, scale or calibrated threshold differs from the approved protocol.")
    identity_profile = ModelProfile("mixed_car_full", root, Path(settings["python"]).resolve(), None,
                                   identity["manifest_sha256"], "identity-500hz-run-v1", IDENTITY_CHANNELS, 300, 1200,
                                   ("declared-template",), settings["threshold_version"])
    for profile in (emotion_profile, identity_profile):
        if not profile.worker.is_file() or (profile.dependencies is not None and not profile.dependencies.is_dir()):
            raise ValueError(f"Scientific interpreter or dependency directory unavailable for {profile.model_id}.")
    return {"emotion": emotion_profile, "identity": identity_profile}


def probe_worker(executable, dependencies, modules):
    code = """import importlib, json, sys
if sys.argv[1]:
    sys.path.insert(0, sys.argv[1])
versions = {name: str(getattr(importlib.import_module(name), "__version__", "available")) for name in sys.argv[2:]}
print(json.dumps({"python":sys.executable, "version":sys.version.split()[0], "dependencies":versions}))
"""
    proc = subprocess.run([str(executable), "-B", "-c", code, str(dependencies or ""), *modules],
                          capture_output=True, encoding="utf-8", timeout=90)
    if proc.returncode:
        raise ValueError(f"Dependency check failed for {executable}: {proc.stderr.strip().splitlines()[-1:]}")
    return json.loads(proc.stdout)
