"""Read-only EEG/locked-model worker, run in the scientific Python environment."""

import contextlib
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sys


MAT_CLASSES = {"double", "single", "int8", "uint8", "int16", "uint16",
               "int32", "uint32", "int64", "uint64"}
MAT_MAX_VALUES = 16 * 1024 * 1024
VOLTAGE_TO_UV = {"uV": 1, "mV": 1000, "V": 1_000_000}


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified_model_root(request):
    root = Path(request["model_root"]).resolve()
    if sha(root/"SHA256SUMS.json") != request["model_manifest_sha256"]:
        raise ValueError("Frozen model manifest changed.")
    manifest = json.loads((root/"SHA256SUMS.json").read_text(encoding="utf-8-sig"))
    for relative, expected in manifest.items():
        item = (root/relative).resolve()
        if not item.is_relative_to(root) or sha(item) != expected:
            raise ValueError("Frozen bundle file integrity failed.")
    return root


def frozen_model(root):
    sys.path.insert(0, str(root))
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    from portable_runtime import FrozenModel
    return FrozenModel(device="cpu")


def probability_result(probability, request, artifact):
    if not 0 <= probability <= 1:
        raise ValueError("Model returned an invalid probability.")
    return {"positive_probability": probability, "neutral_probability": 1-probability,
            "predicted_label": "positive" if probability >= .5 else "neutral", "threshold": .5,
            "model_id": "frozen-best8271-independent-v1", "model_manifest_sha256": request["model_manifest_sha256"],
            "batch_prior_applied": False, "new_fits": 0, "record_id": request["record_id"],
            "input_sha256": artifact["sha256"], "recipe": artifact["recipe"]}


def validate_edf_layout(path):
    with path.open("rb") as stream:
        fixed = stream.read(256)
        if len(fixed) != 256 or fixed[:8] != b"0       ":
            raise ValueError("The input does not have an EDF header.")
        header_bytes = int(fixed[184:192])
        records = int(fixed[236:244])
        channels = int(fixed[252:256])
        if not 1 <= channels <= 512 or header_bytes != 256 * (channels + 1):
            raise ValueError("The EDF header has an invalid signal table.")
        stream.seek(256 + 216 * channels)
        counts = stream.read(8 * channels)
        if len(counts) != 8 * channels:
            raise ValueError("The EDF signal table is truncated.")
        samples = [int(counts[i:i+8]) for i in range(0, len(counts), 8)]
        if any(count <= 0 for count in samples):
            raise ValueError("An EDF signal has an invalid sample count.")
        data_bytes = path.stat().st_size - header_bytes
        full_records, tail = divmod(data_bytes, 2 * sum(samples))
        if tail or full_records <= 0 or records not in {-1, full_records}:
            raise ValueError("The EDF recording is incomplete or truncated.")


def mat_catalog(path):
    with path.open("rb") as stream:
        header = stream.read(128)
    hdf = header.startswith((b"MATLAB 7.3 MAT-file", b"\x89HDF\r\n\x1a\n"))
    if hdf:
        import h5py

        rows = []
        with h5py.File(path, "r") as file:
            for name in file.keys():
                if name.startswith("#") or not isinstance(file.get(name, getlink=True), h5py.HardLink):
                    continue
                item = file[name]
                if isinstance(item, h5py.Dataset) and item.dtype.kind in "iuf" and not item.is_virtual and not item.external:
                    rows.append((name, item.shape, str(item.dtype)))
    else:
        from scipy.io import whosmat

        rows = [(name, shape, dtype) for name, shape, dtype in whosmat(path) if dtype in MAT_CLASSES]
    variables = [{"name": name, "shape": list(shape), "dtype": dtype} for name, shape, dtype in rows
                 if 0 < len(name) <= 64 and shape is not None and len(shape) == 2
                 and 0 < min(shape) <= 512 and max(shape) >= 2 and shape[0]*shape[1] <= MAT_MAX_VALUES]
    if not variables:
        raise ValueError("MAT has no supported top-level numeric signal matrix.")
    return {"format": "v7.3" if hdf else "classic", "variables": variables}


def mat_measurement(path, record, request, np):
    catalog = mat_catalog(path)
    action = request["action"]
    if action == "mat_variables":
        return catalog
    config = record["mat"]
    selected = [row for row in catalog["variables"] if row["name"] == config["variable"]]
    if len(selected) != 1:
        raise ValueError("MAT signal variable is missing or ambiguous.")
    first_is_channel = config["layout"] == "channels_first"
    shape = selected[0]["shape"]
    count, samples = shape if first_is_channel else shape[::-1]
    hz = config["sampling_hz"]
    duration = samples // hz
    names = config.get("channel_names") or [f"CH{i + 1}" for i in range(count)]
    if (not 1 <= count <= 512 or duration < 1 or len(names) != count
            or len({name.casefold() for name in names}) != count):
        raise ValueError("MAT matrix, sampling rate or channel names do not match the configuration.")
    montage = hashlib.sha256(json.dumps(names, ensure_ascii=False).encode()).hexdigest()[:12]
    details = {"sampling_hz": hz, "montage": "mat-"+montage, "duration_s": duration,
               "channels": names, "implementation": "mat-input-v1"}
    if action == "inspect":
        start, stop = 0, min(duration, 10)
    elif action == "rms" and config["unit"] in VOLTAGE_TO_UV:
        start, stop = request["start_s"], request["end_s"]
        if not 0 <= start < stop <= duration or stop - start > 60:
            raise ValueError("MAT RMS window falls outside the recording.")
    else:
        raise ValueError("MAT RMS requires a known voltage unit.")
    indices = slice(start*hz, stop*hz)
    window = (slice(None), indices) if first_is_channel else (indices, slice(None))
    name = config["variable"]
    if catalog["format"] == "v7.3":
        import h5py

        with h5py.File(path, "r") as file:
            raw = file[name][window]
    else:
        from scipy.io import loadmat

        raw = loadmat(path, variable_names=[name])[name][window]
    if not np.isrealobj(raw) or raw.dtype.kind not in "iuf":
        raise ValueError("MAT signal must be a real numeric matrix.")
    values = np.asarray(raw if first_is_channel else raw.T, dtype=np.float64)
    unit = config["unit"]
    with np.errstate(over="ignore", invalid="ignore"):
        converted = values * VOLTAGE_TO_UV.get(unit, 1)
    finite = bool(np.isfinite(converted).all())
    if not finite:
        raise ValueError("MAT signal has nonfinite or unrepresentable samples.")
    flat = int(np.count_nonzero(converted.min(axis=1) == converted.max(axis=1)))
    if action == "inspect":
        if flat == count:
            raise ValueError("MAT signal is constant in all channels in the first window.")
        return {"recording": details, "quality": {"finite": finite, "flat_channels": flat, "window_s": stop}}
    peak = np.max(np.abs(converted), axis=1)
    denominator = np.where(peak > 0, peak, 1)
    rms = peak * np.sqrt(np.mean((converted / denominator[:, None]) ** 2, axis=1))
    return {"rms_uv": dict(zip(names, rms.tolist()))}


def main(request):
    if request["dependency_dir"]:
        sys.path.insert(0, request["dependency_dir"])
    import numpy as np
    action = request["action"]
    if action == "classify_prepared":
        artifact = request["artifact"]
        root = verified_model_root(request)
        channels = json.loads((root/"configs/model.json").read_text(encoding="utf-8-sig"))["input_native_channels"]
        data = Path(artifact["path"]).read_bytes()
        if (artifact["model_manifest_sha256"] != request["model_manifest_sha256"]
                or artifact["recipe"] != "frozen8271-native10s-v1"
                or artifact["unit"] != "source_native_unspecified"
                or artifact["shape"] != [30, 2500] or artifact["sampling_hz"] != 250
                or artifact["channels"] != channels or hashlib.sha256(data).hexdigest() != artifact["sha256"]):
            raise ValueError("Prepared emotion EEG does not match the frozen profile.")
        prepared = np.load(BytesIO(data), allow_pickle=False)
        if (prepared.dtype != np.float32 or prepared.shape != (30, 2500) or not np.isfinite(prepared).all()
                or np.any(np.ptp(prepared, axis=1) == 0)):
            raise ValueError("Prepared emotion EEG content is invalid.")
        probability = float(frozen_model(root).predict_proba_independent(prepared[None])[0])
        return {**probability_result(probability, request, artifact), "inference_policy": "unseen-independent-window",
                "capture_version": artifact["snapshot_version"], "recipe_sha256": artifact["recipe_sha256"]}
    if action == "sealed_rms":
        channels = request["channels"]
        windows = []
        for chunk in request["chunks"]:
            payload = Path(chunk["path"]).read_bytes()
            if hashlib.sha256(payload).hexdigest() != chunk["sha256"]:
                raise ValueError("EEG sealed chunk checksum changed.")
            samples = np.load(BytesIO(payload), allow_pickle=False)
            if samples.dtype != np.dtype("<f8") or samples.shape != (len(channels), chunk["sample_count"]):
                raise ValueError("EEG sealed chunk layout is invalid.")
            windows.append(samples[:, chunk["start"]:chunk["end"]])
        samples = np.concatenate(windows, axis=1)
        if not np.isfinite(samples).all():
            raise ValueError("EEG window has nonfinite samples.")
        return {"rms_uv": dict(zip(channels, np.sqrt(np.mean(samples*samples, axis=1)).tolist()))}
    record = request["record"]
    path = Path(record["path"])
    if sha(path) != record["sha256"]:
        raise ValueError("Registered EEG file checksum changed.")
    if record["kind"] == "mat_input":
        return mat_measurement(path, record, request, np)
    if record["kind"] == "edf":
        import mne
        direct = record.get("direct_input", False)
        if direct:
            validate_edf_layout(path)
        with mne.io.read_raw_edf(path, preload=False, infer_types=direct, verbose="ERROR") as raw:
            picks = mne.pick_types(raw.info, eeg=True, exclude=[])
            hz = float(raw.info["sfreq"])
            channels = [raw.ch_names[n] for n in picks]
            if not channels or not hz.is_integer():
                raise ValueError("Unsupported EEG channels or sampling rate.")
            if direct and (hz <= 0 or any(raw._orig_units.get(name, "").casefold().replace("μ", "u").replace("µ", "u")
                                         not in {"v", "mv", "uv"} for name in channels)):
                raise ValueError("The EDF EEG channels require an explicit voltage unit.")
            channel_hash = hashlib.sha256(json.dumps(channels).encode()).hexdigest()[:12]
            details = {"sampling_hz": int(hz), "montage": "native-"+channel_hash,
                       "duration_s": int(raw.n_times / hz), "channels": channels,
                       "implementation": "mne-edf-v1"}
            if action == "inspect":
                if direct:
                    if details["duration_s"] < 1:
                        raise ValueError("The EDF input requires at least one full second.")
                    window = min(details["duration_s"], 10)
                    first = raw.get_data(picks=picks, start=0, stop=window*int(hz))
                    finite = bool(np.isfinite(first).all())
                    flat_count = int(np.count_nonzero(np.ptp(first, axis=1) == 0))
                    if not finite or flat_count == len(channels):
                        raise ValueError("The initial EEG window is nonfinite or all channels are constant.")
                    return {"recording": details, "quality": {"finite": finite, "flat_channels": flat_count,
                                                               "window_s": window}}
                return {"recording": details, "quality": {"kind": "metadata_only"}}
            if action == "edf_info":
                return {"recording": details, "sample_count": int(raw.n_times), "sha256": record["sha256"]}
            if action == "edf_block":
                start, end = request["start_sample"], request["end_sample"]
                if not 0 <= start < end <= raw.n_times or end - start > hz:
                    raise ValueError("Invalid EDF replay block range.")
                samples = raw.get_data(picks=picks, start=start, stop=end) * 1e6
                if not np.isfinite(samples).all():
                    raise ValueError("EEG replay block has nonfinite samples.")
                with Path(request["output"]).open("wb") as output:
                    np.save(output, samples.astype("<f8", copy=False), allow_pickle=False)
                return {"samples": end - start}
            if action != "rms" or not 0 <= request["start_s"] < request["end_s"] <= details["duration_s"]:
                raise ValueError("Invalid EEG analysis window.")
            if request["end_s"]-request["start_s"] > 60:
                raise ValueError("EEG window exceeds 60 seconds.")
            samples = raw.get_data(picks=picks, start=int(request["start_s"]*hz),
                                   stop=int(request["end_s"]*hz)) * 1e6
            if not np.isfinite(samples).all():
                raise ValueError("EEG window has nonfinite samples.")
            return {"rms_uv": dict(zip(channels, np.sqrt(np.mean(samples*samples, axis=1)).tolist()))}

    import h5py
    with h5py.File(path, "r") as file:
        dataset = file[record["variable"]]
        if dataset.shape != (50000, 30) or dataset.dtype != np.dtype("float32"):
            raise ValueError("Emotion MAT shape/dtype does not match the fixed model.")
        offset = record["sample_start"]
        if type(offset) is not int or offset < 0 or offset % 2500 or offset + 2500 > 50000:
            raise ValueError("Invalid registered ten-second window.")
        samples = np.asarray(dataset[offset:offset+2500], dtype=np.float32).T.copy()
    root = Path(request["model_root"])
    if sha(root/"SHA256SUMS.json") != request["model_manifest_sha256"]:
        raise ValueError("Frozen model manifest changed.")
    config = json.loads((root/"configs/model.json").read_text(encoding="utf-8-sig"))
    channels = config["input_native_channels"]
    quality = {"finite": bool(np.isfinite(samples).all()),
               "constant_channels": np.flatnonzero(np.ptp(samples, axis=1)==0).tolist()}
    quality["pass"] = quality["finite"] and not quality["constant_channels"]
    details = {"sampling_hz": 250, "montage": "emotion-native30", "duration_s": 10,
               "channels": channels, "implementation": "frozen8271-"+request["model_manifest_sha256"][:12]}
    scope = f"emotion/{request['model_manifest_sha256']}/native30/250Hz"
    metadata = {"recording": details, "quality": quality, "unit": "source_native_unspecified",
                "required_shape": [30,2500], "protocol_scope": scope}
    if action == "inspect":
        return metadata
    if not quality["pass"]:
        raise ValueError("EEG quality failed: nonfinite or constant-channel input.")
    sample_hash = hashlib.sha256(samples.tobytes()).hexdigest()
    if action == "prepare":
        output = Path(request["output"])
        output.parent.mkdir(parents=True, exist_ok=True)
        # Recovery may reproduce the same immutable bytes; never fit, resample or infer boundaries.
        if output.exists():
            old = np.load(output, allow_pickle=False)
            if not np.array_equal(old, samples):
                raise ValueError("Prepared EEG artifact already exists with different content.")
        else:
            with output.open("xb") as stream:
                np.save(stream, samples, allow_pickle=False)
        return {"path": str(output), "sha256": sha(output), "samples_sha256": sample_hash,
                "record_id": request["record_id"], "shape": [30,2500], "sampling_hz": 250,
                "channels": channels, "unit": metadata["unit"],
                "model_manifest_sha256": request["model_manifest_sha256"], "quality": quality,
                "recipe": "frozen8271-native10s-v1"}
    if action != "classify":
        raise ValueError("Unsupported EEG worker action.")
    artifact = request["artifact"]
    if (artifact["record_id"] != request["record_id"]
            or artifact["model_manifest_sha256"] != request["model_manifest_sha256"]
            or artifact["shape"] != [30,2500] or artifact["sampling_hz"] != 250
            or artifact["channels"] != channels or artifact["samples_sha256"] != sample_hash
            or artifact["sha256"] != sha(artifact["path"])):
        raise ValueError("Prepared EEG artifact does not match this record/model.")
    prepared = np.load(artifact["path"], allow_pickle=False)
    if not np.array_equal(samples, prepared):
        raise ValueError("Prepared samples differ from the registered EEG window.")
    # Validate every bundled file before executing model code or loading joblib objects.
    root = verified_model_root(request)
    plans = json.loads((root/"configs/folds70.json").read_text(encoding="utf-8-sig"))
    training_files = json.loads((root/"provenance/training_files.json").read_text(encoding="utf-8-sig"))
    if {row["subject_id"]: row["sha256"] for row in training_files}.get(record["subject_id"]) != record["sha256"]:
        raise ValueError("Registered EEG subject/file mapping differs from the frozen model provenance.")
    eligible = [plan for plan in plans if record["subject_id"] in plan["held_subjects"]
                and record["subject_id"] not in plan["fit_subjects"]]
    if len(eligible) != 1:
        raise ValueError("No unambiguous held-fold member for this registered subject.")
    fold = eligible[0]["fold"]
    for head in config["extra_heads"]:
        if head["fold"] == fold and record["subject_id"] in head["fit_subjects"]:
            raise ValueError("Selected model member saw this subject.")
    model = frozen_model(root)
    from portable_runtime import legacy, expit
    with legacy.locked():
        probability = float(expit(model.score(model.features(prepared[None]), fold))[0])
    return {**probability_result(probability, request, artifact), "fold": fold,
            "inference_policy": "owning-held-fold-independent-window"}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        data = json.loads(sys.stdin.read())
        # Libraries may print model diagnostics; only our envelope reaches the parent.
        with contextlib.redirect_stdout(sys.stderr):
            result = main(data)
        print(json.dumps(result, allow_nan=False))
    except Exception as exc:
        known = isinstance(exc, ValueError) and str(exc).startswith((
            "Registered", "Unsupported", "Invalid", "Emotion", "EEG", "Frozen", "Prepared", "No unambiguous", "Selected", "Model returned", "MAT ",
        ))
        print(json.dumps({"error": str(exc) if known else f"EEG/model worker failed ({type(exc).__name__}).",
                          "io_failure": isinstance(exc, OSError)}))
        sys.exit(1)
