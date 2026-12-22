"""Read an explicitly configured EEG stream using Lab Streaming Layer."""

from contextlib import contextmanager
import math
from typing import Literal

from pydantic import Field, field_validator

from .contracts import ContractModel


class LSLSource(ContractModel):
    source_id: str = Field(min_length=1, max_length=160)
    channels: tuple[str, ...] = Field(min_length=1, max_length=256, strict=False)
    sampling_hz: int = Field(ge=1, le=8192)
    unit: Literal["uV", "mV", "V"]
    input_kind: Literal["synthetic", "hardware"]
    connect_timeout_s: float = Field(default=4.0, ge=0.5, le=30.0)
    idle_timeout_s: float = Field(default=3.0, ge=0.5, le=30.0)

    @field_validator("channels")
    @classmethod
    def channel_order(cls, values):
        if len(set(values)) != len(values) or any(not label.strip() or len(label) > 32 for label in values):
            raise ValueError("LSL channels must have distinct, nonempty labels.")
        return values


def check_metadata(inlet, source):
    info = inlet.info(timeout=source.connect_timeout_s)
    if (info.type().casefold() != "eeg" or info.source_id() != source.source_id
            or info.nominal_srate() != source.sampling_hz or info.channel_count() != len(source.channels)):
        raise ValueError("LSL source does not match the registered EEG type, rate or channel count.")
    channel = info.desc().child("channels").child("channel")
    if channel.empty():
        return "configured"
    expected_units = {"uV": {"uv", "μv", "microvolts", "microvolt"},
                      "mV": {"mv", "millivolts", "millivolt"}, "V": {"v", "volts", "volt"}}
    metadata_complete = True
    for expected in source.channels:
        if channel.empty() or channel.child_value("label") != expected:
            raise ValueError("LSL channel order does not match the registration.")
        unit = channel.child_value("unit").strip().casefold()
        if unit and unit not in expected_units[source.unit]:
            raise ValueError("LSL measurement units do not match the registration.")
        metadata_complete &= bool(unit)
        channel = channel.next_sibling("channel")
    if not channel.empty():
        raise ValueError("LSL description lists unexpected extra channels.")
    return "advertised" if metadata_complete else "configured"


@contextmanager
def open_lsl(source):
    try:
        from pylsl import StreamInlet, resolve_byprop
        from pylsl.util import LostError, TimeoutError as LSLTimeout
    except (ImportError, RuntimeError) as exc:
        raise ValueError("Install the project's capture extra and the supported liblsl runtime.") from exc

    matches = resolve_byprop("source_id", source.source_id, minimum=1, timeout=source.connect_timeout_s)
    if len(matches) != 1:
        raise OSError("Registered LSL source was not resolved uniquely.")
    inlet = StreamInlet(matches[0], max_buflen=10, recover=False)
    try:
        inlet.open_stream(timeout=source.connect_timeout_s)
        metadata = check_metadata(inlet, source)
        try:
            correction = inlet.time_correction(timeout=source.connect_timeout_s)
        except (LSLTimeout, LostError):
            correction = None
        if correction is not None and not math.isfinite(correction):
            correction = None
        yield inlet, {"clock_correction_s": correction, "clock": "lsl_source_monotonic", "metadata": metadata}
    except (LSLTimeout, LostError) as exc:
        raise OSError("LSL stream was lost or timed out.") from exc
    finally:
        inlet.close_stream()
