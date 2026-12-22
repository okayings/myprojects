import json
import math
from dataclasses import dataclass
from pathlib import Path
import subprocess


@dataclass(frozen=True)
class Recording:
    sampling_hz: int
    montage: str
    duration_s: int
    channels: tuple[str, ...]
    implementation: str

    @property
    def scope(self) -> str:
        return f"amplitude/{self.implementation}/{self.montage}/{self.sampling_hz}Hz"


class SignalTools:
    """Bundled synthetic data plus an explicitly enabled legacy process."""

    def __init__(self, legacy_python: str | None = None):
        self.legacy_python = legacy_python

    @property
    def registered_records(self) -> frozenset[str]:
        records = {"demo-a", "demo-a2", "demo-b"}
        if self.legacy_python:
            records.add("legacy-demo")
        return frozenset(records)

    def inspect(self, record_id: str) -> Recording:
        if record_id in {"demo-a", "demo-a2"}:
            return Recording(64, "demo-bipolar", 120, ("FP1-F7", "F7-T3"), "synth-v1")
        if record_id == "demo-b":
            return Recording(128, "demo-referential", 120, ("FP1-REF", "F7-REF"), "synth-v1")
        if record_id == "legacy-demo" and self.legacy_python:
            metadata = self._legacy("inspect")
            return Recording(**metadata)
        raise ValueError(f"Recording unavailable: {record_id}")

    def measure(self, record: str, details: Recording, start: int, end: int) -> dict[str, float]:
        if not 0 <= start < end <= details.duration_s or end - start > 60:
            raise ValueError("Window must be within the recording and at most 60 seconds.")
        if details.implementation != "synth-v1":
            return self._legacy("measure", str(start), str(end), details.implementation)

        first = start * details.sampling_hz
        stop = end * details.sampling_hz
        result = {}
        for index, channel in enumerate(details.channels):
            hz = 7 + index + int(record == "demo-a2")
            samples = (12 * math.sin(math.tau * hz * n / details.sampling_hz) for n in range(first, stop))
            result[channel] = round(math.sqrt(sum(value * value for value in samples) / (stop - first)), 4)
        return result

    def _legacy(self, *arguments: str) -> dict:
        worker = Path(__file__).with_name("legacy_worker.py")
        try:
            process = subprocess.run(
                [self.legacy_python, str(worker), *arguments], capture_output=True,
                encoding="utf-8", errors="replace", timeout=90,
            )
        except subprocess.TimeoutExpired as exc:
            raise ValueError("Legacy worker timed out.") from exc
        except OSError as exc:
            raise ValueError("Cannot launch the configured legacy interpreter.") from exc
        if process.returncode:
            raise ValueError(f"Legacy worker failed: {process.stderr.strip().splitlines()[-1:]}")
        return json.loads(process.stdout)
