"""Run the repository's amplitude tool in its own interpreter and process."""

from contextlib import redirect_stdout
from hashlib import sha256
import json
from pathlib import Path
import sys


def run(action: str, *arguments: str) -> dict:
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root))
    sys.dont_write_bytecode = True

    import mne
    from tools.dataLoad import get_data, match_channel
    from tools.polar import bipolar_pairs, index2name
    from tools.preprocessing import preprocessing
    from tools.registerData import registerData
    from tools.windowInfo import compute_amplitude

    config_path = root / "config/config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    tool_sources = ("windowInfo.py", "dataLoad.py", "registerData.py", "preprocessing.py", "polar.py")
    inputs = (config_path, *(root / "tools" / name for name in tool_sources))
    digest = sha256(b"".join(sha256(path.read_bytes()).digest() for path in inputs)).hexdigest()[:12]
    version = f"legacy-amplitude-{digest}"
    raw = mne.io.read_raw_edf(root / "data/gped_049_a_6.edf", preload=action == "measure", verbose=False)
    missing = sorted({name for pair in bipolar_pairs for name in pair if not match_channel("EEG " + name, raw.ch_names)})
    # Original loader skips missing rows. Its fixed name-to-row map would then silently shift.
    if missing:
        raise ValueError(f"Missing electrodes in legacy montage: {', '.join(missing)}")
    channels = list(index2name.values())
    duration = int(raw.n_times / raw.info["sfreq"])
    if action == "inspect":
        return {
            "sampling_hz": config["fs"], "montage": "legacy-bipolar", "duration_s": duration,
            "channels": channels, "implementation": version,
        }
    if action != "measure" or len(arguments) != 3 or arguments[2] != version:
        raise ValueError("Unsupported action or changed preprocessing/tool version.")
    start, end = map(int, arguments[:2])
    if not 0 <= start < end <= duration or end - start > 60:
        raise ValueError("Invalid measurement window.")
    matrix = get_data(preprocessing(raw, config))
    if matrix.shape[0] != len(channels) or matrix.shape[1] < end * config["fs"]:
        raise ValueError("Legacy matrix does not match the declared montage/window.")
    registerData(matrix)
    report = compute_amplitude(channels, start, end, config)
    return {channel: round(float(values["rms"]) * 1_000_000, 4) for channel, values in report.items()}


if __name__ == "__main__":
    with redirect_stdout(sys.stderr):
        result = run(*sys.argv[1:])
    print(json.dumps(result, allow_nan=False))
