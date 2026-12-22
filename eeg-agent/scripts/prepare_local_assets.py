"""Register the user-selected frozen emotion bundle and a few read-only EEG records.

No training, downloads, public-test inference or modification of source projects.
"""
import argparse
import hashlib
import json
from pathlib import Path
import zipfile


ARCHIVE_SHA256 = "6fce4c0ddaa1520b59553d457d97c423d694bba29e03eba1a8b407aaa94274b5"
BUNDLE = "best_auc08271_portable_20261105"


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def prepare(emotion_root, emotion_data_root, raw_data_root, worker_python, output_root):
    emotion_root, emotion_data_root = Path(emotion_root).resolve(), Path(emotion_data_root).resolve()
    worker_python, output_root = Path(worker_python).resolve(), Path(output_root).resolve()
    if not worker_python.is_file():
        raise ValueError("The configured scientific Python interpreter is unavailable.")
    archive = emotion_root/"handoffs"/(BUNDLE+".zip")
    if digest(archive) != ARCHIVE_SHA256:
        raise ValueError("The selected frozen model archive changed; audit before replacing it.")
    destination = output_root/"model"
    model_root = destination/BUNDLE
    with zipfile.ZipFile(archive) as package:
        for entry in package.infolist():
            if not (destination/entry.filename).resolve().is_relative_to(destination.resolve()):
                raise ValueError("Unsafe archive entry.")
        if not model_root.exists():
            destination.mkdir(parents=True, exist_ok=True)
            package.extractall(destination)
    manifest = json.loads((model_root/"SHA256SUMS.json").read_text(encoding="utf-8-sig"))
    for relative, expected in manifest.items():
        path = (model_root/relative).resolve()
        if not path.is_relative_to(model_root) or digest(path) != expected:
            raise ValueError("The extracted model bundle failed integrity verification.")
    train = emotion_data_root/"第二届脑机接口大赛数据_训练集"/"训练集"
    records = {}
    for number, (subject, cohort, variable) in enumerate((
        ("HC02", "正常人", "EEG_data_neu"), ("HC02", "正常人", "EEG_data_pos"),
        ("DEP03", "抑郁症患者", "EEG_data_neu"), ("DEP03", "抑郁症患者", "EEG_data_pos"),
    ), 1):
        path = (train/cohort/(subject+".mat")).resolve()
        if not path.is_relative_to(emotion_data_root):
            raise ValueError("Registered emotion file escapes the selected dataset root.")
        records[f"emo-{number:03d}"] = {
            "kind": "emotion", "path": str(path), "sha256": digest(path),
            "subject_id": subject, "variable": variable, "sample_start": 0,
        }
    if raw_data_root:
        raw_root = Path(raw_data_root).resolve()
        path = (raw_root/"PhysioNet_MI/S001/S001R04.edf").resolve()
        if not path.is_relative_to(raw_root):
            raise ValueError("Registered EDF escapes the selected dataset root.")
        records["raw-eeg-001"] = {"kind": "edf", "path": str(path), "sha256": digest(path)}
    config = {"python": str(worker_python), "model_root": str(model_root),
              "dependency_dir": str(output_root/"runtime-deps"), "records": records,
              "model_manifest_sha256": digest(model_root/"SHA256SUMS.json"), "timeout_s": 180}
    output_root.mkdir(parents=True, exist_ok=True)
    target = output_root/"assets.json"
    if target.exists() and json.loads(target.read_text(encoding="utf-8-sig")) != config:
        raise ValueError("An existing asset registry differs; use a new output root.")
    target.write_text(json.dumps(config, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--emotion-root", type=Path, required=True)
    parser.add_argument("--emotion-data-root", type=Path, required=True)
    parser.add_argument("--raw-data-root", type=Path)
    parser.add_argument("--worker-python", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, default=Path(".run/i03"))
    args = parser.parse_args()
    print(prepare(**vars(args)))
