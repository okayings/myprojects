"""Pin the approved model archive and existing local scientific registries."""

from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eeg_memory.model_assets import EMOTION_ARCHIVE_SHA256, load_model_profiles, read_json, sha256_file


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--emotion-archive", type=Path, required=True)
    parser.add_argument("--emotion-assets", type=Path, required=True)
    parser.add_argument("--identity-manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if sha256_file(args.emotion_archive) != EMOTION_ARCHIVE_SHA256:
        raise ValueError("Unexpected source emotion archive.")
    old = read_json(args.emotion_assets)
    with ZipFile(args.emotion_archive) as bundle:
        manifests = [name for name in bundle.namelist() if Path(name).name == "SHA256SUMS.json"]
        if (len(manifests) != 1
                or hashlib.sha256(bundle.read(manifests[0])).hexdigest() != old["model_manifest_sha256"]):
            raise ValueError("Local emotion model manifest differs from the approved source archive.")
    config = {"schema": "eeg-model-profiles-v1",
              "emotion": {"root": str(Path(old["model_root"]).resolve()), "worker": old["python"],
                          "dependencies": old["dependency_dir"], "manifest_sha256": old["model_manifest_sha256"]},
              "identity": {"root": str(args.identity_manifest.resolve().parent),
                           "manifest_sha256": sha256_file(args.identity_manifest)}}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(config, indent=2)
    with NamedTemporaryFile(dir=args.output.parent, delete=False, mode="w", encoding="utf-8") as stream:
        staged = Path(stream.name)
        stream.write(serialized)
    try:
        profiles = load_model_profiles(staged)
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(serialized)
    finally:
        staged.unlink(missing_ok=True)
    print(json.dumps({key: value.manifest_sha256 for key, value in profiles.items()}))


if __name__ == "__main__":
    main()
