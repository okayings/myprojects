"""Live adapter for the previously verified experimental walking score.

The scoring core below is reused unchanged from the user's offline replay
(stride_rehab_replay/replay.py, 2026-11-24). It is distinct from the gait
DETECTOR quality score. Only finalized records enter this adapter.
"""
import math
import statistics
from collections import deque
from dataclasses import dataclass, field

RULES = {"components_94_80": (94.0, 80.0), "components_94_90": (94.0, 90.0),
         "geometric_80": None}
CONFIRMATION_WINDOWS = (1, 3, 5)


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def reject_nonfinite_json_number(value):
    raise ValueError(f"non-finite JSON number: {value}")


def score_pair(left, right, baseline, tau=0.20):
    if not all(finite(x) and x > 0 for x in (left, right, baseline, tau)):
        raise ValueError("support times, baseline and tau must be finite and positive")
    symmetry = min(left, right) / max(left, right)
    deviation = (abs(left - baseline) + abs(right - baseline)) / (2 * baseline)
    proximity = max(0.0, 1 - deviation / tau)
    if math.isclose(deviation, tau, rel_tol=1e-12, abs_tol=1e-12):
        proximity = 0.0
    return {"symmetry": symmetry, "deviation": deviation, "proximity": proximity,
            "score_100": 100 * math.sqrt(symmetry * proximity)}


@dataclass(frozen=True)
class StageReference:
    reference_seconds: float
    source: str
    version: str
    start_seconds: float = 0.0
    end_seconds: float | None = None
    session_id: str | None = None
    kind: str = "hypothesis"

    def __post_init__(self):
        if not finite(self.reference_seconds) or self.reference_seconds <= 0:
            raise ValueError("stage reference_seconds must be positive")
        if not finite(self.start_seconds) or self.start_seconds < 0:
            raise ValueError("stage start_seconds must be nonnegative")
        if self.end_seconds is not None and (not finite(self.end_seconds) or self.end_seconds <= self.start_seconds):
            raise ValueError("stage end_seconds must be later than start_seconds")
        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("stage source is required")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("stage version is required")
        if self.session_id is not None and (not isinstance(self.session_id, str) or not self.session_id):
            raise ValueError("stage session_id must be a nonempty string")
        if self.kind not in ("hypothesis", "configured"):
            raise ValueError("stage kind must be hypothesis or configured")

    def applies(self, session, seconds):
        return (self.session_id in (None, session) and self.start_seconds <= seconds
                and (self.end_seconds is None or seconds < self.end_seconds))


def validate_stages(stages):
    for i, first in enumerate(stages):
        for second in stages[i + 1:]:
            same_session = (first.session_id is None or second.session_id is None
                            or first.session_id == second.session_id)
            overlap = max(first.start_seconds, second.start_seconds) < min(
                first.end_seconds if first.end_seconds is not None else math.inf,
                second.end_seconds if second.end_seconds is not None else math.inf)
            if same_session and overlap:
                raise ValueError("stage reference intervals overlap for the same session")


def phase_evidence(record):
    phases = record.get("foot_phases")
    if not isinstance(phases, dict):
        return None, "missing_foot_phases"
    pair = []
    for side in ("left", "right"):
        item = phases.get(side)
        if not isinstance(item, dict):
            return None, f"missing_{side}_phase"
        start, end, duration = (item.get(k) for k in ("initial_contact", "toe_off", "stance_seconds"))
        if not all(finite(v) for v in (start, end, duration)):
            return None, f"invalid_{side}_phase_numbers"
        if duration <= 0 or end <= start:
            return None, f"nonpositive_{side}_stance"
        if not math.isclose(end - start, duration, rel_tol=0, abs_tol=1e-6):
            return None, f"{side}_endpoint_mismatch"
        pair.append((start, end, duration))
    return pair, None


def cycle_key(value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    if finite(value) and int(value) == value:
        return str(int(value))
    return None


@dataclass
class SessionState:
    windows: tuple
    tau: float
    timeout: float | None
    stages: list
    histories: dict = field(init=False)
    confirmation: dict = field(init=False)
    seen: set = field(default_factory=set)
    last_time: float | None = None
    last_exits: tuple | None = None
    stage: StageReference | None = None
    accepted: int = 0

    def __post_init__(self):
        self.histories = {n: deque(maxlen=n) for n in self.windows}
        self.confirmation = {(rule, n): deque(maxlen=n)
                             for rule in RULES for n in CONFIRMATION_WINDOWS}

    def process(self, record, session, seconds, input_reason=None):
        output = {"accepted": False, "reason": input_reason, "accepted_index": None,
                  "gap_reset": False, "elapsed_since_last_valid": None,
                  "stage_status": "invalid", "stage_reference": None,
                  "stage_source": None, "stage_version": None, "stage_kind": None,
                  "stage_start": None, "stage_end": None}
        for n in self.windows:
            output.update({f"recent_{n}_status": "invalid", f"recent_{n}_history_before": len(self.histories[n]),
                           f"recent_{n}_baseline": None, f"recent_{n}_history_after": len(self.histories[n])})
            for component in ("symmetry", "deviation", "proximity", "score_100"):
                output[f"recent_{n}_{component}"] = None
        for component in ("symmetry", "deviation", "proximity", "score_100"):
            output[f"stage_{component}"] = None
        decisions = [{"rule": rule, "confirmation_window": n, "status": "invalid",
                      "single_pass": None, "confirmation_count": None,
                      "stage_reference": None, "stage_version": None, "stage_source": None,
                      "stage_kind": None} for rule in RULES for n in CONFIRMATION_WINDOWS]
        key = cycle_key(record.get("cycle_id"))
        reason = input_reason
        if key is None:
            reason = reason or "missing_cycle_id"
        elif key in self.seen:
            reason = "duplicate_cycle_id"
        else:
            # Final outcomes are immutable, including invalid final outcomes.
            self.seen.add(key)
        if record.get("type") != "cycle_validated":
            reason = reason or "not_cycle_validated"
        if record.get("confidence") != "VALID":
            reason = reason or "quality_not_valid"
        if record.get("audit_exclusion"):
            reason = reason or "audit_exclusion"
        if not finite(seconds):
            reason = reason or "missing_cycle_time"
        pair, phase_reason = phase_evidence(record)
        reason = reason or phase_reason
        if reason is None and self.last_time is not None and seconds < self.last_time:
            reason = "nonmonotonic_valid_time"
        if reason is None and self.last_exits is not None:
            if any(item[0] < last - 1e-6 for item, last in zip(pair, self.last_exits)):
                reason = "overlapping_same_foot_phase"
        if reason:
            output["reason"] = reason
            return output, decisions

        elapsed = seconds - self.last_time if self.last_time is not None else None
        gap_reset = self.timeout is not None and elapsed is not None and elapsed >= self.timeout
        if gap_reset:
            for history in self.histories.values():
                history.clear()
            for history in self.confirmation.values():
                history.clear()
        left, right = (item[2] for item in pair)
        self.accepted += 1
        output.update(accepted=True, reason="accepted", left_seconds=left, right_seconds=right,
                      accepted_index=self.accepted, gap_reset=gap_reset, elapsed_since_last_valid=elapsed)
        for n, history in self.histories.items():
            output[f"recent_{n}_history_before"] = len(history)
            output[f"recent_{n}_status"] = "warming_up"
            if len(history) == n:
                baseline = statistics.fmean(history)
                output[f"recent_{n}_baseline"] = baseline
                output[f"recent_{n}_status"] = "scored"
                output.update({f"recent_{n}_{k}": v for k, v in score_pair(left, right, baseline, self.tau).items()})
            history.append((left + right) / 2)
            output[f"recent_{n}_history_after"] = len(history)

        stage = next((s for s in self.stages if s.applies(session, seconds)), None)
        if stage != self.stage:
            for history in self.confirmation.values():
                history.clear()
            self.stage = stage
        output["stage_status"] = "scored" if stage else "no_stage_reference"
        if stage:
            measured = score_pair(left, right, stage.reference_seconds, self.tau)
            output.update({f"stage_{k}": v for k, v in measured.items()})
            output.update(stage_reference=stage.reference_seconds, stage_version=stage.version,
                          stage_source=stage.source, stage_kind=stage.kind,
                          stage_start=stage.start_seconds, stage_end=stage.end_seconds)
        for decision in decisions:
            if stage is None:
                decision["status"] = "no_stage_reference"
                continue
            rule, n = decision["rule"], decision["confirmation_window"]
            floor = RULES[rule]
            passed = measured["score_100"] >= 80 - 1e-10 if floor is None else (
                measured["symmetry"] * 100 >= floor[0] - 1e-10
                and measured["proximity"] * 100 >= floor[1] - 1e-10)
            history = self.confirmation[(rule, n)]
            history.append(passed)
            status = "warming_up"
            if len(history) == n:
                status = "passed" if sum(history) > n // 2 else "not_passed"
            decision.update(single_pass=passed, confirmation_count=len(history), status=status,
                            stage_reference=stage.reference_seconds, stage_version=stage.version,
                            stage_source=stage.source, stage_kind=stage.kind)
        self.last_time = seconds
        self.last_exits = tuple(item[1] for item in pair)
        return output, decisions


def default_config():
    return {"window": 5, "tau": 0.20, "timeout_seconds": 5.0, "stage": None}


def validate_config(config):
    result = {**default_config(), **config}
    if result["window"] not in (5, 10):
        raise ValueError("评分历史窗口必须为 5 或 10 个周期")
    if not finite(result["tau"]) or result["tau"] <= 0:
        raise ValueError("评分容许偏差必须为正数")
    timeout = result["timeout_seconds"]
    if timeout is not None and (not finite(timeout) or timeout <= 0):
        raise ValueError("评分中断时长必须为正数")
    if result["stage"] is not None:
        stage = StageReference(**result["stage"])
        result["stage"] = dict(reference_seconds=stage.reference_seconds, source=stage.source,
                               version=stage.version, kind=stage.kind,
                               start_seconds=stage.start_seconds, end_seconds=stage.end_seconds)
    return result


class WalkingScoreTracker:
    """One live measurement session, using finalized quality records only."""
    def __init__(self, config, session):
        self.config = validate_config(config)
        stages = [StageReference(**self.config["stage"])] if self.config["stage"] else []
        self.engine = SessionState((5, 10), self.config["tau"], self.config["timeout_seconds"], stages)
        self.session = session
        self.latest = None
        self.latest_cycle_id = None
        self.last_seconds = None
        self.audit_count = self.invalid_count = 0

    def process_final(self, record, epoch_origin):
        quality = record.get("cycle_confidence", record.get("confidence"))
        # This entry point is called by the final-record queue. Never promote
        # a provisional observation just because it currently has a high score.
        if record.get("cycle_observation") or record.get("final") is False:
            output = {"accepted": False, "reason": "not_final_cycle"}
            return output, []
        normalized = {**record, "type": record.get("type") or ("cycle_rejected" if quality == "REJECT" else "cycle_validated"),
                      "confidence": quality}
        if finite(record.get("media_end")):
            seconds = record["media_end"]
        elif finite(record.get("ed")) and finite(epoch_origin):
            seconds = record["ed"] - epoch_origin
        else:
            seconds = None
        output, decisions = self.engine.process(normalized, self.session, seconds)
        self.audit_count += 1
        if output["accepted"]:
            self.latest = output
            self.latest_cycle_id = record.get("cycle_id")
            self.last_seconds = seconds
        else:
            self.invalid_count += 1
        return output, decisions

    def snapshot(self):
        window = self.config["window"]
        latest = self.latest or {}
        stage = self.config["stage"]
        return {
            "window": window, "accepted_count": self.engine.accepted,
            "cycle_id": self.latest_cycle_id, "source_seconds": self.last_seconds,
            "recent": {
                "status": latest.get(f"recent_{window}_status", "warming_up"),
                "score_100": latest.get(f"recent_{window}_score_100"),
                "baseline_seconds": latest.get(f"recent_{window}_baseline"),
                "history_count": len(self.engine.histories[window]),
                "symmetry": latest.get(f"recent_{window}_symmetry"),
                "proximity": latest.get(f"recent_{window}_proximity"),
            },
            "stage": {
                "status": latest.get("stage_status", "awaiting_cycle" if stage else "no_stage_reference"),
                "score_100": latest.get("stage_score_100"),
                "reference_seconds": stage["reference_seconds"] if stage else None,
                "source": stage["source"] if stage else None,
                "version": stage["version"] if stage else None,
            },
        }

