"""Deterministic patient assessment and feedback-authorized training adaptation.

No detector grades are changed. Timing uses the source clock, never processing
FPS. The initial reference remains available alongside every adaptive version.
"""
import json
import copy
import math
import sys
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))
from patient_training_score import score_pair


DEFAULT_TRAINING = {"duration_seconds": 300.0, "reference_seconds": None,
                    "reference_cycles": 5, "slowdown_percent": 15.0,
                    "duration_reduction_percent": 20.0, "max_reference_increase_percent": 20.0,
                    "auto_adapt": True, "question_cooldown_seconds": 30.0,
                    "comparison_context": None}
FEEDBACK_LABELS = {"not_tired": "不累", "mild_fatigue": "有点累", "rest": "想休息",
                   "discomfort": "不舒服", "recovered": "休息好了"}


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def training_config(config=None):
    result = {**copy.deepcopy(DEFAULT_TRAINING), **(config or {})}
    for key, low, high in (("duration_seconds", 1, 7200), ("slowdown_percent", 1, 60),
                           ("duration_reduction_percent", 0, 50), ("max_reference_increase_percent", 0, 50),
                           ("question_cooldown_seconds", 0, 600)):
        if not number(result[key]) or not low <= result[key] <= high:
            raise ValueError("Invalid training config: " + key)
    ref = result["reference_seconds"]
    if ref is not None and (not number(ref) or not 0 < ref <= 10):
        raise ValueError("Invalid training reference")
    if result["reference_cycles"] not in (5, 10) or not isinstance(result["auto_adapt"], bool):
        raise ValueError("Invalid training configuration")
    conditions = result["comparison_context"]
    if conditions is not None:
        if not isinstance(conditions, dict) or len(json.dumps(conditions, ensure_ascii=False)) > 1200:
            raise ValueError("Invalid comparison conditions")
        result["comparison_context"] = copy.deepcopy(conditions)
    return {k: result[k] for k in DEFAULT_TRAINING}


def assess_patient_state(cycles, context=None):
    """Cadence proxy, not calibrated walking velocity or a fatigue diagnosis."""
    context = context or {}
    unique = {}
    for item in cycles:
        duration = item.get("duration", item.get("circle"))
        if item.get("cycle_id") and number(duration) and duration > 0:
            unique[str(item["cycle_id"])] = {**item, "duration": duration}
    records = list(unique.values())
    result = {"metric": "cadence_estimated_from_cycle_time", "unit": "steps/min",
              "fatigue_confirmed_by_measurement": False, "ask_fatigue": False,
              "cadence_reference_source": None, "cadence_reference_cycle_ids": [],
              "evidence_cycle_ids": [r["cycle_id"] for r in records[-3:]], "sample_count": len(records)}
    if len(records) < 6:
        return {**result, "status": "insufficient_trend_history", "cadence": None, "cadence_drop_percent": None}
    previous = records[-6:-3]
    recent = records[-3:]
    before = context.get("trend_anchor_duration")
    if number(before) and before > 0:
        result["cadence_reference_source"] = "fatigue_feedback_anchor"
    else:
        before = sum(r["duration"] for r in previous) / 3
        result["cadence_reference_source"] = "previous_three_cycles"
        result["cadence_reference_cycle_ids"] = [r["cycle_id"] for r in previous]
    current = sum(r["duration"] for r in recent) / 3
    drop = 100 * (1 - before / current)
    threshold = context.get("config", {}).get("slowdown_percent", 15.0)
    paused = context.get("status") in ("resting", "review", "completed", "finished")
    return {**result, "status": "possible_slowing" if drop >= threshold else "stable",
            "cadence": 120 / current, "reference_cadence": 120 / before,
            "cadence_drop_percent": drop, "mean_cycle_seconds": current,
            "ask_fatigue": drop >= threshold and not paused}


def propose_adjustment(context, feedback, recent_pair_mean):
    """Adapt feedback scoring; duration changes remain a clinician-only draft."""
    config = training_config(context.get("config"))
    if feedback != "mild_fatigue" or not config["auto_adapt"]:
        return {"allowed": False, "reason": "feedback_or_configuration_does_not_authorize_adaptation"}
    elapsed = context.get("active_elapsed_seconds", 0.0)
    old_duration = context.get("target_duration_seconds", config["duration_seconds"])
    remaining = max(0, old_duration - elapsed)
    new_duration = elapsed + remaining * (1 - config["duration_reduction_percent"] / 100)
    old_reference = context.get("reference_seconds")
    anchor = context.get("initial_reference_seconds")
    new_reference = old_reference
    if number(anchor) and anchor > 0 and number(old_reference) and number(recent_pair_mean):
        # Fatigue adaptation never demands a faster stance and never exceeds the session envelope.
        new_reference = min(anchor * (1 + config["max_reference_increase_percent"] / 100),
                            max(old_reference, min(recent_pair_mean, old_reference * 1.10)))
    return {"allowed": True, "reference_seconds": new_reference,
            "target_duration_seconds": old_duration,
            "duration_proposal": {"proposed_seconds": min(old_duration, new_duration),
                                  "status": "awaiting_clinician_confirmation",
                                  "based_on_version": context.get("version", 0)},
            "reason": "patient_confirmed_mild_fatigue", "based_on_version": context.get("version", 0)}


class TrainingSession:
    def __init__(self, config=None):
        self.config = training_config(config)
        self.status = "running"
        self.activity_intervals = [{"start_source_seconds": 0.0, "end_source_seconds": None}]
        self.source_seconds = self.active_elapsed = 0.0
        self.clock_available = False
        self.target_duration = self.config["duration_seconds"]
        self.reference = self.initial_reference = self.config["reference_seconds"]
        self.observations, self.seen, self.feedback_seen, self.scores = [], set(), set(), []
        self.pending_question = None
        self.last_question_source = -1e9
        self.trend_anchor_duration = None
        self.pending_duration_proposal = None
        self.last_not_tired = None
        self.fatigue_points = []
        self.versions = [dict(version=0, effective_after_source_seconds=-1.0,
                              reference_seconds=self.reference, duration_seconds=self.target_duration,
                              source="clinician_config", feedback_id=None)]
        self.last_assessment = assess_patient_state([])

    @property
    def version(self):
        return self.versions[-1]["version"]

    def tick(self, source_seconds):
        if not number(source_seconds) or source_seconds < self.source_seconds:
            return
        # Video workers may supply numpy scalars. Domain state must remain JSON-native.
        source_seconds = float(source_seconds)
        previous_source = self.source_seconds
        self.clock_available = True
        delta = source_seconds - previous_source
        self.source_seconds = source_seconds
        if self.status == "running":
            remaining = max(0, self.target_duration - self.active_elapsed)
            self.active_elapsed = min(self.target_duration, self.active_elapsed + delta)
            if self.active_elapsed >= self.target_duration:
                self.activity_intervals[-1]["end_source_seconds"] = previous_source + remaining
                self.status = "completed"

    def set_status(self, status):
        if self.status == status:
            return
        if self.status == "running" and self.activity_intervals[-1]["end_source_seconds"] is None:
            self.activity_intervals[-1]["end_source_seconds"] = self.source_seconds
        elif status == "running":
            self.activity_intervals.append({"start_source_seconds": self.source_seconds, "end_source_seconds": None})
        self.status = status

    def context(self):
        return {"config": self.config, "status": self.status, "source_seconds": self.source_seconds,
                "clock_available": self.clock_available,
                "active_elapsed_seconds": self.active_elapsed, "target_duration_seconds": self.target_duration,
                "remaining_seconds": max(0, self.target_duration - self.active_elapsed),
                "reference_seconds": self.reference, "initial_reference_seconds": self.initial_reference,
                "version": self.version, "versions": self.versions, "fatigue_points": self.fatigue_points,
                "activity_intervals": self.activity_intervals,
                "pending_question": self.pending_question, "trend_anchor_duration": self.trend_anchor_duration,
                "pending_duration_proposal": self.pending_duration_proposal,
                "fatigue_measurement": self.fatigue_measurement()}

    def observe(self, record, end_seconds=None):
        key = str(record.get("cycle_id", ""))
        if not key or key in self.seen:
            return False
        phases = record.get("foot_phases") or {}
        pair = [(phases.get(s) or {}).get("stance_seconds") for s in ("left", "right")]
        duration = record.get("circle")
        if not all(number(v) and v > 0 for v in (*pair, duration)):
            return False
        pair, duration = [float(v) for v in pair], float(duration)
        end_seconds = float(end_seconds) if number(end_seconds) else None
        self.seen.add(key)
        self.observations.append({"cycle_id": key, "duration": duration, "pair": pair,
                                  "source_end_seconds": end_seconds})
        if self.initial_reference is None and len(self.observations) == self.config["reference_cycles"]:
            self.initial_reference = self.reference = sum(sum(r["pair"]) for r in self.observations) / (2 * len(self.observations))
            self._version("initial_observed_reference", None, end_seconds)
        self.last_assessment = assess_patient_state(self.observations[-30:], self.context())
        return True

    def question(self, force=False):
        if self.pending_question or self.status != "running":
            return None
        if not force and (not self.last_assessment.get("ask_fatigue") or
                          self.source_seconds - self.last_question_source < self.config["question_cooldown_seconds"]):
            return None
        self.pending_question = {"question_id": uuid.uuid4().hex, "source_seconds": self.source_seconds,
                                 "active_elapsed_seconds": self.active_elapsed,
                                 "text": "最近脚步变慢了一些，您是否感到疲惫？" if self.last_assessment.get("ask_fatigue") else "您现在感觉疲惫吗？",
                                 "assessment": self.last_assessment}
        self.last_question_source = self.source_seconds
        return self.pending_question

    def feedback(self, kind, feedback_id=None):
        if kind not in FEEDBACK_LABELS:
            raise ValueError("Unsupported patient feedback")
        feedback_id = feedback_id or uuid.uuid4().hex
        if feedback_id in self.feedback_seen:
            return {"duplicate": True, "feedback_id": feedback_id}
        self.feedback_seen.add(feedback_id)
        event = {"feedback_id": feedback_id, "kind": kind, "label": FEEDBACK_LABELS[kind],
                 "source_seconds": self.source_seconds if self.clock_available else None, "active_elapsed_seconds": self.active_elapsed,
                 "occurred_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds"),
                 "question_id": self.pending_question["question_id"] if self.pending_question else None,
                 "assessment": self.last_assessment, "before_version": self.version}
        event["response_origin"] = "prompted" if self.pending_question else "spontaneous"
        event["last_not_tired_active_seconds"] = self.last_not_tired
        event["before_context"] = {k: self.context()[k] for k in ("config", "status", "active_elapsed_seconds",
            "target_duration_seconds", "reference_seconds", "initial_reference_seconds", "version")}
        self.pending_question = None
        if kind in ("mild_fatigue", "rest", "discomfort"):
            self.fatigue_points.append(event)
        if kind == "mild_fatigue":
            recent = self.observations[-3:]
            mean = sum(sum(r["pair"]) for r in recent) / (2 * len(recent)) if recent else None
            proposal = propose_adjustment(self.context(), kind, mean)
            if proposal["allowed"] and self.status == "running":
                self.reference = proposal["reference_seconds"]
                self.target_duration = proposal["target_duration_seconds"]
                self._version("patient_feedback_policy", feedback_id)
                self.pending_duration_proposal = {**proposal["duration_proposal"],
                    "feedback_id": feedback_id, "based_on_version": self.version}
                event["adjustment"] = proposal
                if recent:
                    self.trend_anchor_duration = sum(r["duration"] for r in recent) / len(recent)
        elif kind == "rest":
            if self.status == "running":
                self.set_status("resting")
        elif kind == "discomfort":
            if self.status in ("running", "resting"):
                self.set_status("review")
        elif kind == "recovered":
            if self.status == "resting":
                self.set_status("running")
        elif kind == "not_tired" and self.clock_available:
            self.last_not_tired = self.active_elapsed
        event["after_version"] = self.version
        event["status"] = self.status
        return event

    def confirm_duration(self, *, actor, reason, expected_version, persist=None):
        """Publish a duration decision only after its optional storage callback succeeds."""
        if actor != "clinician":
            raise PermissionError("Only the clinician can confirm a training duration change")
        proposal = self.pending_duration_proposal
        if not proposal or proposal["based_on_version"] != expected_version or self.version != expected_version:
            raise ValueError("Duration proposal is missing or stale")
        if not reason.strip() or self.status not in ("running", "resting", "review"):
            raise ValueError("A clinician reason and an active training session are required")
        value = max(self.active_elapsed, proposal["proposed_seconds"])
        planned = copy.copy(self)
        planned.versions = self.versions.copy()
        planned.activity_intervals = [dict(interval) for interval in self.activity_intervals]
        planned.target_duration = value
        planned._version("clinician_duration_confirmation", proposal["feedback_id"])
        event = {"source_seconds": self.source_seconds, "active_elapsed_seconds": self.active_elapsed,
                 "target_duration_seconds": value, "version": planned.version,
                 "actor": actor, "reason": reason.strip()[:300], "feedback_id": proposal["feedback_id"]}
        planned.pending_duration_proposal = None
        if value <= self.active_elapsed and self.status == "running":
            planned.set_status("completed")
        if persist is not None and not persist(event, planned.context()):
            raise OSError("Clinician decision could not be stored locally")
        self.target_duration = planned.target_duration
        self.versions = planned.versions
        self.pending_duration_proposal = planned.pending_duration_proposal
        self.status = planned.status
        self.activity_intervals = planned.activity_intervals
        return event

    def fatigue_measurement(self):
        points = [p for p in self.fatigue_points if p.get("kind") == "mild_fatigue"]
        first = points[0] if points and number(points[0].get("source_seconds")) else None
        return {"metric": "time_to_first_reported_fatigue", "first_active_seconds": first["active_elapsed_seconds"] if first else None,
                "first_source_seconds": first["source_seconds"] if first else None,
                "response_origin": first.get("response_origin") if first else None,
                "onset_interval_active_seconds": [first.get("last_not_tired_active_seconds"), first["active_elapsed_seconds"]] if first else None,
                "observation_seconds": self.active_elapsed, "clock_available": self.clock_available,
                "right_censored": not points and self.clock_available and self.active_elapsed > 0,
                "timing_unknown": bool(points and first is None),
                "interpretation": "self_reported_tolerance_observation_not_causal_recovery_proof"}

    def _version(self, source, feedback_id, effective_after=None):
        effective_after = effective_after if number(effective_after) else self.source_seconds
        effective_after = float(effective_after)
        self.versions.append(dict(version=self.version + 1, effective_after_source_seconds=effective_after,
            reference_seconds=self.reference, duration_seconds=self.target_duration, source=source, feedback_id=feedback_id))

    def accept_scored_cycle(self, record, media_end):
        """Called only after the baseline final-score adapter accepts the record."""
        if any(r["cycle_id"] == str(record["cycle_id"]) for r in self.scores):
            return
        phases = record["foot_phases"]
        pair = [phases[s]["stance_seconds"] for s in ("left", "right")]
        selected = next((v for v in reversed(self.versions) if media_end > v["effective_after_source_seconds"] + 1e-9), self.versions[0])
        reference = selected["reference_seconds"]
        initial_version = next((v for v in self.versions if v["reference_seconds"] is not None), None)
        initial_available = initial_version is not None and media_end > initial_version["effective_after_source_seconds"] + 1e-9
        begin = media_end - record["circle"]
        active = any(begin >= interval["start_source_seconds"] - 1e-6 and
                     (interval["end_source_seconds"] is None or media_end <= interval["end_source_seconds"] + 1e-6)
                     for interval in self.activity_intervals)
        self.scores.append({"cycle_id": str(record["cycle_id"]), "media_end": media_end,
            "version": selected["version"], "reference_seconds": reference,
            "score_100": score_pair(*pair, reference)["score_100"] if reference and active else None,
            "initial_reference_score_100": score_pair(*pair, self.initial_reference)["score_100"] if self.initial_reference and active and initial_available else None,
            "training_evidence": "complete_active_cycle" if active else "outside_or_crossing_active_interval"})

    def score_snapshot(self, original):
        latest = self.scores[-1] if self.scores else {}
        current = latest.get("version") == self.version
        return {**original, "adaptive": {"version": self.version, "reference_seconds": self.reference,
                  "initial_reference_seconds": self.initial_reference,
                  "initial_reference_score_100": latest.get("initial_reference_score_100")},
                "recent": original.get("recent", {}),
                "stage": {"status": "scored" if current and latest.get("score_100") is not None else "awaiting_cycle",
                    "score_100": latest.get("score_100") if current else None, "reference_seconds": self.reference,
                    "source": "patient_feedback_adaptive_training_target", "version": self.version}}


class TrainingJournal:
    """Append-only local event log with one writer per patient/session."""
    def __init__(self, directory, patient, session):
        from rehab_memory import identity, thread_id
        self.patient, self.session = identity(patient), identity(session)
        self.path = Path(directory) / "journal" / (thread_id(patient, session) + ".jsonl")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._scan()

    def _scan(self):
        from rehab_memory import read_journal_item
        self.sequence = self._complete_size = self._file_size = 0
        if self.path.is_file():
            with self.path.open("rb") as source:
                for line in source:
                    self._file_size += len(line)
                    if not line.endswith(b"\n"):
                        break
                    item = read_journal_item(line, self.patient, self.session, self.sequence)
                    self.sequence = item["sequence"]
                    self._complete_size = self._file_size
        self._needs_scan = False

    def append(self, kind, data):
        from rehab_memory import JOURNAL_SCHEMA_VERSION
        if not isinstance(kind, str) or not isinstance(data, dict):
            raise ValueError("Invalid journal event")
        if self._needs_scan:
            self._scan()
        sequence = self.sequence + 1
        item = {"schema_version": JOURNAL_SCHEMA_VERSION,
                "sequence": sequence, "patient": self.patient, "session": self.session,
                "event_id": uuid.uuid4().hex, "kind": kind, "data": data, "recorded_at_epoch": time.time(),
                "recorded_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="milliseconds")}
        payload = (json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        self._needs_scan = True  # If I/O fails, validate the file again before any further write.
        with self.path.open("a+b", buffering=0) as output:
            if output.seek(0, 2) != self._file_size:
                raise OSError("Journal changed since the last write")
            if self._complete_size < self._file_size:
                output.seek(self._complete_size)
                tail = output.read(self._file_size - self._complete_size)
                backup = self.path.with_name(f"{self.path.stem}.{uuid.uuid4().hex}.partial")
                with backup.open("xb") as preserved:
                    preserved.write(tail)
                output.truncate(self._complete_size)
            if output.write(payload) != len(payload):
                raise OSError("Incomplete journal write")
        self.sequence = sequence
        self._complete_size += len(payload)
        self._file_size = self._complete_size
        self._needs_scan = False
        return item["event_id"]
