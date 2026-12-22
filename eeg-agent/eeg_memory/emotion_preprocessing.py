"""Frozen emotion input preparation on the recorded native numerical scale."""

from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from .asset_tools import AssetConfig, AssetTools
from .preprocessing import PreparedEEGRef, channel_order, read_recording, write_prepared


def prepare_emotion(store, version, profile, output, start=0):
    snapshot, samples = read_recording(store, version)
    if (snapshot.sampling_hz != profile.sampling_hz or snapshot.unit != "source_native_unspecified"
            or snapshot.reference != "dataset-native"):
        raise ValueError("Emotion input needs 250 Hz and the registered native scale and reference.")
    if type(start) is not int or not 0 <= start <= snapshot.sample_count - profile.samples:
        raise ValueError("Emotion input requires a complete ten-second window.")
    stop = start + profile.samples
    if snapshot.provenance != "synthetic":
        raise ValueError("New emotion windows need trusted out-of-training provenance; recorded MAT uses its held fold.")
    order = channel_order(snapshot.channels, profile.channels)
    settings = {"window_seconds": 10, "policy": "unseen-independent-window", "unit": snapshot.unit}
    return write_prepared(output, snapshot, profile, settings, start, stop, samples[order, start:stop])


class SealedEmotionTools:
    """Bind the existing emotion harness to an immutable synthetic recording."""

    def __init__(self, store, snapshot, profile):
        if snapshot.provenance != "synthetic":
            raise ValueError("Sealed emotion requires confirmed out-of-training provenance.")
        self.store, self.snapshot, self.profile = Path(store), snapshot, profile
        self.model = AssetTools(AssetConfig(profile.worker, profile.root, profile.dependencies, {},
                                            profile.manifest_sha256))
        self.config = SimpleNamespace(records={snapshot.recording_ref: {"kind": "emotion", "subject_id": "synthetic"}},
                                      model_manifest_sha256=profile.manifest_sha256, public=self.public)

    @property
    def registered_records(self):
        return frozenset(self.config.records)

    def public(self):
        return {"recording_ref": self.snapshot.recording_ref, "version": self.snapshot.version,
                "origin": "simulated_capture", "model_manifest_sha256": self.profile.manifest_sha256,
                "recipe": self.profile.recipe}

    def inspect_quality(self, record):
        if record not in self.registered_records:
            raise ValueError("Emotion query is outside the sealed recording scope.")
        snapshot, samples = read_recording(self.store, self.snapshot.version)
        order = channel_order(snapshot.channels, self.profile.channels)
        duration = snapshot.sample_count // snapshot.sampling_hz
        constant = np.flatnonzero(np.ptp(samples[order, :self.profile.samples], axis=1) == 0).tolist()
        compatible = (snapshot.sampling_hz == self.profile.sampling_hz and duration >= 10
                      and snapshot.unit == "source_native_unspecified" and snapshot.reference == "dataset-native")
        return {"recording": {"sampling_hz": snapshot.sampling_hz, "duration_s": duration,
                              "montage": "emotion-native30", "channels": list(self.profile.channels)},
                "unit": snapshot.unit, "quality": {"pass": compatible and not constant, "constant_channels": constant},
                "protocol_scope": "emotion/" + self.profile.manifest_sha256 + "/native30/250Hz"}

    def prepare(self, record, output):
        if record not in self.registered_records:
            raise ValueError("Emotion query is outside the sealed recording scope.")
        artifact = prepare_emotion(self.store, self.snapshot.version, self.profile, output.parent)
        return {**asdict(artifact), "path": str(artifact.path), "quality": {"pass": True}}

    def classify(self, record, artifact):
        if record not in self.registered_records or artifact["snapshot_version"] != self.snapshot.version:
            raise ValueError("Emotion artifact belongs to a different sealed recording.")
        fields = {key: value for key, value in artifact.items() if key != "quality"}
        return self.model.classify_prepared(record, PreparedEEGRef(**{**fields, "path": Path(fields["path"])}))
