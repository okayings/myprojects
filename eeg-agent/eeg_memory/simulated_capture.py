"""Deterministic local EEG inputs for exercising real scientific tools."""

import numpy as np

from .preprocessing import fingerprint, seal_recording


def simulate_recording(root, profile, *, project, recording_ref, seed):
    if profile.model_id == "mixed_car_full":
        rate, count = 500, 6000
        unit, reference = "identity_native", "dataset-native"
        paradigm = "mi_left_right_hand"
        events = ((200, 1), (2700, 2))
    elif profile.model_id == "frozen-best8271-independent-v1":
        rate, count = 250, 2500
        unit, reference = "source_native_unspecified", "dataset-native"
        paradigm, events = "", ()
    else:
        raise ValueError("No simulation recipe for this profile.")
    rng = np.random.default_rng(seed)
    timeline = np.arange(count) / rate
    frequencies = np.linspace(4, 28, len(profile.channels))
    signal = (12 * np.sin(2 * np.pi * frequencies[:, None] * timeline)
              + 3 * np.cos(2 * np.pi * (frequencies[:, None] + 2) * timeline)
              + rng.normal(0, 1, (len(profile.channels), count)))
    return seal_recording(root, signal, project=project, recording_ref=recording_ref, provenance="synthetic",
                          channels=profile.channels, sampling_hz=rate, unit=unit, reference=reference,
                          source_fingerprint=fingerprint(["eeg-simulation-v1", profile.model_id, seed]),
                          paradigm=paradigm, events=events)
