"""Freeze six predeclared local identity comparisons from an existing study."""

from argparse import ArgumentParser
import hashlib
import json
from pathlib import Path
import shutil

import numpy as np


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    src, out = args.source.resolve(), args.output.resolve()
    root = src/"output/brainprint_competition/round01_20261030"
    model = root/"reference_session_training_20261106/mixed_car_full/cnn.pt"
    probe = root/"origin_session_probe_20261106"
    verification = root/"reference_session_verification_20261106"
    variant = verification/"mixed_car_full"
    protocol = json.loads((verification/"protocol.json").read_text(encoding="utf-8"))
    scale = probe/"enrollment_scale.npy"
    if sha(model) != protocol["models"]["mixed_car_full"] or sha(scale) != protocol["scale_sha256"]:
        raise ValueError("Frozen identity model or channel scale differs from the original study.")
    cached = json.loads((variant/"query_embeddings.json").read_text(encoding="utf-8"))
    signal_path = probe/"dataset/signals.npy"
    if sha(signal_path) != cached["fingerprint"]["input"] or sha(variant/"query_embeddings.npy") != cached["sha256"]:
        raise ValueError("Frozen query inputs differ from their recorded hashes.")
    signals = np.load(signal_path, mmap_mode="r", allow_pickle=False)
    labels = np.load(probe/"dataset/labels.npy", allow_pickle=False)
    sessions = np.load(probe/"dataset/sessions.npy", allow_pickle=False)
    embeddings = np.load(variant/"query_embeddings.npy", mmap_mode="r", allow_pickle=False)
    params = np.load(variant/"cosine_parameters.npz", allow_pickle=False)
    threshold = json.loads((variant/"cosine_fit.json").read_text(encoding="utf-8"))["calibration"]["threshold"]
    # Choose fixed offsets, independent of similarity. Source labels stay in this utility.
    scenarios = (("same-1",0,0,0),("same-2",4,4,0),
                 ("different-1",1,0,0),("different-2",4,1,1),
                 ("unknown-1",10,0,0),("unknown-2",10,1,1))
    out.mkdir(parents=True, exist_ok=False)
    runtime_modules = ("reference_session_dsstan.py", "channel_normalized_dsstan.py",
                       "adapted_dsstan.py", "filtered_dsstan.py")
    files_to_copy = {"model.pt":model, "scale.npy":scale,
                     "training-protocol.json":verification/"protocol.json",
                     "calibration.json":variant/"cosine_fit.json",
                     **{name:src/"experiments/brainprint_competition"/name for name in runtime_modules},
                     **{name:src/name for name in ("models/iden_model.py","models/common/__init__.py",
                                                  "models/common/GNN.py","models/common/TCN.py")}}
    files = {}
    for name, source in files_to_copy.items():
        target = out/name
        target.parent.mkdir(exist_ok=True)
        shutil.copyfile(source, target)
        files[name] = sha(target)
    templates = out/"templates.npz"
    np.savez(templates, center=params["center"], matrix=params["matrix"], prototypes=params["prototypes"])
    files[templates.name] = sha(templates)
    records, expected = {}, []
    for number, (case, label, claim, offset) in enumerate(scenarios, 1):
        row = int(np.flatnonzero(labels == label)[offset])
        record = f"id-q{number:02d}"
        path = out/f"{record}.npy"
        np.save(path, np.asarray(signals[row]), allow_pickle=False)
        files[path.name] = sha(path)
        records[record] = {"file":path.name,"session":str(sessions[row]),"template":f"template-{claim+1}"}
        vector = (embeddings[row]-params["center"]) @ params["matrix"]
        score = float(vector @ params["prototypes"][claim] / max(np.linalg.norm(vector), 1e-8))
        expected.append({"record":record,"category":case.rsplit("-",1)[0],"cached_score":score,
                         "cached_decision":"verified" if score >= threshold else "rejected"})
    manifest = {"schema":"identity-car-v1", "python":str(src/".venv/Scripts/python.exe"),
                "threshold":threshold,"threshold_version":files["calibration.json"],
                "sampling_hz":300,"channels":18,"samples":1200,"files":files,"records":records,
                "templates":{f"template-{i+1}":i for i in range(len(params["prototypes"]))}}
    (out/"manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    (out/"evaluation.json").write_text(json.dumps(expected,indent=2),encoding="utf-8")
    print(json.dumps({"cases":len(expected),"manifest_sha256":sha(out/"manifest.json")}))


if __name__ == "__main__":
    main()
