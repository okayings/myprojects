"""The frozen identity study's single-run 500 Hz input recipe."""

from dataclasses import asdict
import json
from pathlib import Path
import subprocess

import numpy as np

from .preprocessing import PreparedEEGRef, channel_order, read_recording, write_prepared


ALIASES = {"t7": "t3", "t8": "t4", "p7": "t5", "p8": "t6"}
RECIPE = {"rate": 500, "notch_hz": 50, "notch_q": 30, "bandpass_hz": [1, 40],
          "order": 4, "resample": [3, 5], "remove_channel_mean": True}


def window_starts(paradigm, markers, count):
    if len(markers) < 2:
        raise ValueError("Identity preprocessing requires run event markers.")
    if paradigm == "mi_left_right_hand":
        starts = [point for point, code in markers if 0 <= code < 900000 and code % 100 < 90]
    elif paradigm in {"mental_arithmetic", "open_close_eyes_rest", "passive_audio"} and len(markers) >= 4:
        starts = range(markers[1][0], markers[-2][0] - 2000 + 1, 2000)
    else:
        raise ValueError("The identity paradigm or active interval is unsupported.")
    available = tuple(start for start in starts if 0 <= start and start + 2000 <= count)
    if not available or any(b - a < 2000 for a, b in zip(available, available[1:])):
        raise ValueError("Identity events do not identify complete, distinct four-second windows.")
    return available


def prepare_identity(store, version, profile, output, window_index=0):
    from scipy import signal

    snapshot, samples = read_recording(store, version)
    if (snapshot.sampling_hz != 500 or snapshot.unit != "identity_native"
            or snapshot.reference != "dataset-native"):
        raise ValueError("Identity preparation needs a registered 500 Hz run on the frozen native scale.")
    starts = window_starts(snapshot.paradigm, snapshot.events, snapshot.sample_count)
    if type(window_index) is not int or not 0 <= window_index < len(starts):
        raise ValueError("Identity window is outside the registered event sequence.")
    selected = samples[channel_order(snapshot.channels, profile.channels, ALIASES)]
    if np.any(np.ptp(selected, axis=1) == 0):
        raise ValueError("Identity input contains a constant channel.")
    b, a = signal.iirnotch(RECIPE["notch_hz"], RECIPE["notch_q"], fs=500)
    filtered = signal.filtfilt(b, a, selected, axis=-1)
    sos = signal.butter(RECIPE["order"], RECIPE["bandpass_hz"], fs=500, btype="bandpass", output="sos")
    filtered = signal.sosfiltfilt(sos, filtered, axis=-1)
    start, stop = starts[window_index], starts[window_index] + 2000
    prepared = signal.resample_poly(filtered[:, start:stop], 3, 5, axis=-1)
    prepared -= prepared.mean(axis=-1, keepdims=True)
    return write_prepared(output, snapshot, profile, RECIPE, start, stop, prepared)


def prepare_identity_in_worker(config, profile, store, version, output, window_index=0):
    command = [str(profile.worker), "-B", "-m", "eeg_memory.identity_preprocessing", "--config", str(Path(config).resolve()),
               "--store", str(Path(store).resolve()), "--version", version, "--output", str(Path(output).resolve()),
               "--window-index", str(window_index)]
    try:
        result = subprocess.run(command, cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, encoding="utf-8", timeout=45)
    except subprocess.TimeoutExpired:
        raise TimeoutError("Frozen identity prepare worker timed out.") from None
    if result.returncode:
        raise ValueError("Frozen identity prepare worker could not validate the sealed run.")
    entry = json.loads(result.stdout)
    return PreparedEEGRef(**{**entry, "path": Path(entry["path"])})


if __name__ == "__main__":
    from argparse import ArgumentParser
    from .model_assets import load_model_profiles

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window-index", type=int, default=0)
    args = parser.parse_args()
    profile = load_model_profiles(args.config)["identity"]
    print(json.dumps(asdict(prepare_identity(args.store, args.version, profile, args.output, args.window_index)),
                     default=str, allow_nan=False))
