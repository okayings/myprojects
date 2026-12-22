"""Read-only, offline preflight of the application and scientific interpreters."""

from argparse import ArgumentParser
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eeg_memory.model_assets import load_model_profiles, probe_worker


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", required=True)
    args = parser.parse_args()
    profiles = load_model_profiles(args.config)
    packages = {"emotion": ("numpy", "scipy", "torch", "h5py", "mne", "transformers", "sklearn"),
                "identity": ("numpy", "scipy", "torch")}
    result = {"application": probe_worker(sys.executable, None, ("numpy", "langgraph", "pydantic", "fastapi", "mcp"))}
    for family, profile in profiles.items():
        result[family] = {"model": profile.model_id, "manifest": profile.manifest_sha256,
                          **probe_worker(profile.worker, profile.dependencies, packages[family])}
    print(json.dumps(result, indent=2))
