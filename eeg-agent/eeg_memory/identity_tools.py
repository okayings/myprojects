"""Backend registry for versioned, single-template EEG identity verification."""

from dataclasses import asdict
import json
from pathlib import Path
import re
import subprocess

from .asset_tools import sha256_file
from .model_assets import IDENTITY_CHANNELS


class IdentityTools:
    def __init__(self, manifest):
        self.manifest = Path(manifest).resolve()
        self.manifest_sha256 = sha256_file(self.manifest)
        config = json.loads(self.manifest.read_text(encoding="utf-8"))
        if config["schema"] != "identity-car-v1" or (config["channels"],config["sampling_hz"],config["samples"]) != (18,300,1200):
            raise ValueError("Unsupported identity input format.")
        if not -1 <= config["threshold"] <= 1 or not Path(config["python"]).is_file():
            raise ValueError("Identity calibration or worker is unavailable.")
        for name, checksum in config["files"].items():
            path = (self.manifest.parent/name).resolve()
            if not path.is_relative_to(self.manifest.parent) or not re.fullmatch(r"[a-f0-9]{64}",checksum):
                raise ValueError("Invalid identity asset reference.")
        for record, value in config["records"].items():
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", record) or value["file"] not in config["files"]:
                raise ValueError("Invalid identity recording declaration.")
        self.registry = config
        self.config = self  # Fixed runtime pins the worker's public configuration.

    @property
    def registered_records(self):
        return frozenset(self.registry["records"])

    def public(self):
        return {"identity_manifest_sha256":self.manifest_sha256,"threshold_version":self.registry["threshold_version"]}

    def _run(self, record, action, **kwargs):
        if record not in self.registered_records:
            raise ValueError("Identity query is not registered.")
        body = {"manifest":str(self.manifest),"manifest_sha256":self.manifest_sha256,
                "record":record,"action":action,**kwargs}
        return self._invoke(body)

    def _invoke(self, body):
        try:
            reply = subprocess.run(
                [self.registry["python"],"-B",str(Path(__file__).with_name("identity_worker.py"))],
                input=json.dumps(body),capture_output=True,encoding="utf-8",timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError("Identity worker timed out.") from None
        if reply.returncode:
            raise ValueError("Identity worker could not validate the frozen input or model.")
        return json.loads(reply.stdout)

    def inspect_quality(self, record):
        return self._run(record,"inspect")

    def verify(self, record, input_sha256):
        return self._run(record,"verify",input_sha256=input_sha256)

    def verify_prepared(self, record, prepared, template):
        if tuple(prepared.channels) != IDENTITY_CHANNELS:
            raise ValueError("Prepared EEG channels differ from the frozen identity order.")
        artifact = {**asdict(prepared), "path": str(prepared.path)}
        return self._invoke({"manifest": str(self.manifest), "manifest_sha256": self.manifest_sha256,
                             "record": record, "action": "verify_prepared", "artifact": artifact, "template": template})


class SealedIdentityTools(IdentityTools):
    """Local harness adapter for one sealed run and one backend-selected claim."""

    def __init__(self, config, store, snapshot, profile, output, template):
        super().__init__(profile.root/"manifest.json")
        if self.manifest_sha256 != profile.manifest_sha256:
            raise ValueError("Identity profile differs from the registered frozen model.")
        self.profile, self.snapshot, self.template = profile, snapshot, template
        self.input_location = (config, store, output)
        self.prepared = None

    @property
    def registered_records(self):
        return frozenset((self.snapshot.recording_ref,))

    def public(self):
        return {**super().public(), "recording_ref": self.snapshot.recording_ref, "version": self.snapshot.version,
                "origin": "simulated_capture" if self.snapshot.provenance == "synthetic" else "registered_replay",
                "recipe": self.profile.recipe}

    def _prepared(self, record):
        if record not in self.registered_records:
            raise ValueError("Identity query is outside the sealed recording scope.")
        if self.prepared is None:
            from .identity_preprocessing import prepare_identity_in_worker

            config, store, output = self.input_location
            self.prepared = prepare_identity_in_worker(config, self.profile, store, self.snapshot.version, output)
        return self.prepared

    def inspect_quality(self, record):
        from .identity_preprocessing import ALIASES, window_starts
        from .preprocessing import channel_order, read_recording
        import numpy as np

        if record not in self.registered_records:
            raise ValueError("Identity query is outside the sealed recording scope.")
        _, store, _ = self.input_location
        snapshot, samples = read_recording(store, self.snapshot.version)
        order = channel_order(snapshot.channels, self.profile.channels, ALIASES)
        window_starts(snapshot.paradigm, snapshot.events, snapshot.sample_count)
        compatible = (snapshot.sampling_hz == 500 and snapshot.unit == "identity_native"
                      and snapshot.reference == "dataset-native" and not np.any(np.ptp(samples[order], axis=1) == 0))
        return {"record_id": record, "shape": list(samples.shape), "input_sha256": snapshot.samples_sha256,
                "sampling_hz": snapshot.sampling_hz, "recipe": self.profile.recipe,
                "capture_version": snapshot.version, "quality": {"pass": bool(compatible)}}

    def prepare_query(self, record):
        prepared = self._prepared(record)
        return {"record_id": record, "shape": list(prepared.shape), "input_sha256": prepared.sha256,
                "sampling_hz": prepared.sampling_hz, "recipe": prepared.recipe,
                "capture_version": prepared.snapshot_version, "recipe_sha256": prepared.recipe_sha256,
                "quality": {"pass": True}}

    def verify(self, record, input_sha256):
        prepared = self._prepared(record)
        if prepared.sha256 != input_sha256:
            raise ValueError("Identity artifact belongs to a different prepared query.")
        return self.verify_prepared(record, prepared, self.template)
