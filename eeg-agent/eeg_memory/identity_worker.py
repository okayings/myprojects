"""Isolated CPU inference for a single frozen claimed-template comparison."""

import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def execute(request):
    import numpy as np

    manifest_path = Path(request["manifest"])
    if sha(manifest_path) != request["manifest_sha256"]:
        raise ValueError("manifest mismatch")
    pack = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    shape = [manifest["channels"], manifest["samples"]]
    action = request["action"]
    lineage = {}
    if action == "verify_prepared":
        artifact = request["artifact"]
        payload = Path(artifact["path"]).read_bytes()
        checksum = hashlib.sha256(payload).hexdigest()
        if (artifact["sha256"] != checksum or artifact["shape"] != shape or artifact["sampling_hz"] != 300
                or artifact["unit"] != "identity_native" or artifact["recipe"] != "identity-500hz-run-v1"
                or artifact["model_manifest_sha256"] != request["manifest_sha256"]):
            raise ValueError("prepared identity input mismatch")
        data = np.load(BytesIO(payload), allow_pickle=False)
        if data.dtype != np.float32:
            raise ValueError("expected prepared float32 identity data")
        template = request["template"]
        recipe = artifact["recipe"]
        lineage = {"capture_version": artifact["snapshot_version"], "recipe_sha256": artifact["recipe_sha256"],
                   "model_manifest_sha256": request["manifest_sha256"]}
    else:
        record = manifest["records"][request["record"]]
        signal = pack/record["file"]
        checksum = sha(signal)
        if checksum != manifest["files"][record["file"]]:
            raise ValueError("signal mismatch")
        data = np.load(signal, allow_pickle=False)
        template = record["template"]
        recipe = "identity-car-v1"
    if list(data.shape) != shape or not np.isfinite(data).all() or np.any(np.ptp(data,axis=1)==0):
        raise ValueError("invalid input")
    observation = {"record_id":request["record"],"shape":shape,"sampling_hz":manifest["sampling_hz"],
                   "input_sha256":checksum,"quality":{"pass":True},"recipe":recipe,**lineage}
    if action == "inspect":
        return observation
    if action != "verify_prepared" and (action != "verify" or request["input_sha256"] != checksum):
        raise ValueError("input mismatch")
    if template not in manifest["templates"]:
        return {**observation,"decision":"unregistered","score":None,
                "threshold":manifest["threshold"],"threshold_version":manifest["threshold_version"]}
    for name, expected in manifest["files"].items():
        if not name.endswith(".npy") and sha(pack/name) != expected:
            raise ValueError("model input changed")
    if sha(pack/"scale.npy") != manifest["files"]["scale.npy"]:
        raise ValueError("scale changed")

    import torch

    sys.path.insert(0, str(pack))
    from reference_session_dsstan import ReferenceSessionDSSTAN

    torch.set_num_threads(2)
    model = ReferenceSessionDSSTAN(classes=16)
    model.load_state_dict(torch.load(pack/"model.pt", weights_only=True, map_location="cpu"), strict=True)
    model.eval()
    scale = np.load(pack/"scale.npy", allow_pickle=False)
    with np.load(pack/"templates.npz", allow_pickle=False) as params, torch.inference_mode():
        x = torch.from_numpy(data/scale[:, None]).to(torch.float32)[None,None].clamp(-12,12)
        vector = model(x, input_scale=scale)[3].numpy()[0]
        vector = vector / max(np.linalg.norm(vector),1e-8)
        shifted = (vector-params["center"]) @ params["matrix"]
        target = params["prototypes"][manifest["templates"][template]]
        score = float(shifted @ target / max(np.linalg.norm(shifted),1e-8))
    if not np.isfinite(score):
        raise ValueError("invalid model score")
    return {**observation,"decision":"verified" if score >= manifest["threshold"] else "rejected",
            "score":score,"threshold":manifest["threshold"],"threshold_version":manifest["threshold_version"]}


if __name__ == "__main__":
    try:
        print(json.dumps(execute(json.load(sys.stdin)), allow_nan=False))
    except Exception as exc:
        print(json.dumps({"error":type(exc).__name__}))
        sys.exit(1)
