import os.path
import json
import logging
from collections import deque
from contextvars import ContextVar
from copy import deepcopy

import numpy as np
import sensormotion as sm
import matplotlib.pyplot as plt
from scipy.signal import find_peaks, savgol_filter


# Seconds, independent of rendering/processing throughput. These are configurable
# engineering limits, not a diagnosis or a target number of cycles.
MIN_CYCLE_SECONDS = 0.7
MAX_CYCLE_SECONDS = 2.4
MIN_EVENT_PERIOD_SECONDS = 0.4
MAX_EVENT_PERIOD_SECONDS = 2.5
MAX_CADENCE_DEVIATION = 0.2
# V3.1: grades are derived from a score, never from a single weak observation.
VALID_SCORE_THRESHOLD = 75.0
CANDIDATE_SCORE_THRESHOLD = 50.0
QUALITY_SCORE_WEIGHTS = {"duration": 25.0, "phase": 30.0,
                         "continuity": 25.0, "half_cycle_risk": 20.0}
_PERIOD_HINTS = ContextVar("stride_v3_period_hints", default=None)
MAX_OCCLUSION_SECONDS = 0.2
CONTACT_EVENTS = ("stance_start", "heel_strike", "initial_contact", "down")
LIFT_EVENTS = ("swing_start", "toe_off", "up")
SUPPORT_HISTORY_WINDOWS = (5, 10)
# Image-plane sagittal distances use torso lengths. Timing remains in seconds.
SAGITTAL_SOURCE = "sagittal_foot_events"
SAGITTAL_MIN_VISIBILITY = 0.35
SAGITTAL_MAX_PERIOD_SECONDS = 3.0
SAGITTAL_PROJECTION_COLUMNS = 11
DEBUG_EVENTS = deque(maxlen=10000)
_debug_logger = logging.getLogger("stride.version3.gait")
_debug_logger.addHandler(logging.NullHandler())
_debug_logger.setLevel(logging.DEBUG)
_debug_logger.propagate = False


def configure_gait_debug(output_path=None):
    """Optionally persist JSONL diagnostics; the bounded memory log is always on."""
    for handler in list(_debug_logger.handlers):
        if isinstance(handler, logging.FileHandler):
            _debug_logger.removeHandler(handler)
            handler.close()
    if output_path is not None:
        handler = logging.FileHandler(output_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(message)s"))
        _debug_logger.addHandler(handler)


def get_debug_events(clear=False):
    events = list(DEBUG_EVENTS)
    if clear:
        DEBUG_EVENTS.clear()
    return events


def _debug(kind, **details):
    event = {"type": kind, **details}
    DEBUG_EVENTS.append(event)
    _debug_logger.debug(json.dumps(event, ensure_ascii=False, allow_nan=False))


def draw_lines(line1, line2, label1, label2, save_path):
    # 创建时间轴
    time_axis = np.arange(len(line1))

    # 创建图表
    plt.figure(figsize=(14, 8))

    # 绘制两条曲线
    plt.plot(time_axis, line1, label=label1,
             color='blue', linewidth=2, alpha=0.8)
    plt.plot(time_axis, line2, label=label2,
             color='red', linewidth=2, alpha=0.8)

    # 设置图表属性
    plt.xlabel('Time point', fontsize=12)
    plt.ylabel('Signal Value', fontsize=12)
    plt.legend(fontsize=12)
    plt.grid(True, alpha=0.3)

    # if save_path is not None:
    #     plt.savefig(save_path, dpi=300)
    # 显示图表
    plt.tight_layout()
    plt.show()


def pixel_coordinates(norm_x, norm_y, width, height):
    """
       坐标转换
       :param norm_x: 归一化后x坐标
       :param norm_y: 归一化后y坐标
       :param width: 图像宽度
       :param height: 图像高度
       :return:
       """
    if not (0 <= norm_x <= 1) or not (0 <= norm_y <= 1):
        return None
    x_px = min(int(norm_x * width), width - 1)
    y_px = min(int(norm_y * height), height - 1)
    return x_px, y_px


def pixel_camera_coords(x, y, Z, fx, fy, cx, cy):
    X = (x - cx) * Z / fx
    Y = (y - cy) * Z / fy
    return X, Y, Z


def vectors_to_angle(vector1, vector2) -> float:
    """
    计算两个向量之间的夹角
    :param vector1:
    :param vector2:
    :return:
    """
    x = np.dot(vector1, -vector2) / (np.linalg.norm(vector1) * np.linalg.norm(vector2))
    if x == 0.0:
        return 90
    theta = np.degrees(np.arccos(x))
    return 180 - theta


def landmark_to_angle(pose_param):
    """
    计算单次姿态的所有点的检测夹角
    :param pose_param: 单次姿态的所有节点
    :return:
    """
    (NOSE, LEFT_EYE_INNER, LEFT_EYE, LEFT_EYE_OUTER, RIGHT_EYE_INNER, RIGHT_EYE, RIGHT_EYE_OUTER, LEFT_EAR,
     RIGHT_EAR, MOUTH_LEFT, MOUTH_RIGHT, LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST,
     RIGHT_WRIST, LEFT_PINKY, RIGHT_PINKY, LEFT_INDEX, RIGHT_INDEX, LEFT_THUMB, RIGHT_THUMB, LEFT_HIP, RIGHT_HIP,
     LEFT_KNEE, RIGHT_KNEE, LEFT_ANKLE, RIGHT_ANKLE, LEFT_HEEL, RIGHT_HEEL, LEFT_FOOT_INDEX, RIGHT_FOOT_INDEX) = range(
        33)

    # x轴左右肩关节角度:
    tag_LShouder = 1
    tag_RShouder = 1
    LShouder_coor = pose_param[LEFT_SHOULDER]
    RShouder_coor = pose_param[RIGHT_SHOULDER]
    LElbow_coor = pose_param[LEFT_ELBOW]
    RElbow_coor = pose_param[RIGHT_ELBOW]

    if LShouder_coor[0] > LElbow_coor[0]:
        tag_LShouder = -1
    if RShouder_coor[0] < RElbow_coor[0]:
        tag_RShouder = -1

    LShouder_RShouder_vector = LShouder_coor - RShouder_coor
    RShouder_LShouder_vector = RShouder_coor - LShouder_coor
    LShouder_LElbow_coor_vector = LShouder_coor - LElbow_coor
    RShouder_RElbow_coor_vector = RShouder_coor - RElbow_coor
    LShouderX_angle = vectors_to_angle(LShouder_RShouder_vector, LShouder_LElbow_coor_vector) * tag_LShouder
    RShouderX_angle = vectors_to_angle(RShouder_LShouder_vector, RShouder_RElbow_coor_vector) * tag_RShouder

    # y轴左右肩关节角度:
    Nose_coor = pose_param[NOSE]
    LHip_coor = pose_param[LEFT_HIP]
    RHip_coor = pose_param[RIGHT_HIP]
    midHip_coor = (LHip_coor + RHip_coor) / 2

    Nose_midHip_vector = Nose_coor - midHip_coor
    LShouderY_angle = vectors_to_angle(Nose_midHip_vector, LShouder_LElbow_coor_vector)
    RShouderY_angle = vectors_to_angle(Nose_midHip_vector, RShouder_RElbow_coor_vector)

    # 左右肘关节角度:
    LWrist_coor = pose_param[LEFT_WRIST]
    RWrist_coor = pose_param[RIGHT_WRIST]
    LElbow_LShouder_coor_vector = LElbow_coor - LShouder_coor
    RElbow_RShouder_coor_vector = RElbow_coor - RShouder_coor
    LElbow_LWrist_coor_vector = LElbow_coor - LWrist_coor
    RElbow_RWrist_coor_vector = RElbow_coor - RWrist_coor

    LWrist_angle = 180 - vectors_to_angle(LElbow_LShouder_coor_vector, LElbow_LWrist_coor_vector)
    RWrist_angle = 180 - vectors_to_angle(RElbow_RShouder_coor_vector, RElbow_RWrist_coor_vector)

    # 左右髋关节角度:
    tag_LHip = 1
    tag_RHip = 1
    LKnee_coor = pose_param[LEFT_KNEE]
    RKnee_coor = pose_param[RIGHT_KNEE]

    if LHip_coor[0] > LKnee_coor[0]:
        tag_LHip = -1
    if RHip_coor[0] < RKnee_coor[0]:
        tag_RHip = -1

    Nose_midHip_vector = Nose_coor - midHip_coor
    LHip_LKnee_vector = LHip_coor - LKnee_coor
    RHip_RKnee_vector = RHip_coor - RKnee_coor
    LHip_angle = vectors_to_angle(Nose_midHip_vector, LHip_LKnee_vector) * tag_LHip
    RHip_angle = vectors_to_angle(Nose_midHip_vector, RHip_RKnee_vector) * tag_RHip

    # 左右膝关节角度:
    LAnkle_coor = pose_param[LEFT_ANKLE]
    RAnkle_coor = pose_param[RIGHT_ANKLE]

    LKnee_LHip_vector = LKnee_coor - LHip_coor
    LKnee_LAnkle_vector = LKnee_coor - LAnkle_coor
    RKnee_RHip_vector = RKnee_coor - RHip_coor
    RKnee_RAnkle_vector = RKnee_coor - RAnkle_coor

    LAnkle_angle = 180 - vectors_to_angle(LKnee_LHip_vector, LKnee_LAnkle_vector)
    RAnkle_angle = 180 - vectors_to_angle(RKnee_RHip_vector, RKnee_RAnkle_vector)

    dict_angles = {"LHip_angle": LHip_angle, "RHip_angle": RHip_angle,
                   "LAnkle_angle": LAnkle_angle, "RAnkle_angle": RAnkle_angle,
                   "LShouderX_angle": LShouderX_angle, "RShouderX_angle": RShouderX_angle,
                   "LShouderY_angle": LShouderY_angle, "RShouderY_angle": RShouderY_angle,
                   "LWrist_angle": LWrist_angle, "RWrist_angle": RWrist_angle}

    return dict_angles


def landmark_to_distance(pose_param):
    """
    计算单次姿态的所有点的检测夹角
    :param pose_param: 单次姿态的所有节点
    :return:
    """
    (NOSE, LEFT_EYE_INNER, LEFT_EYE, LEFT_EYE_OUTER, RIGHT_EYE_INNER, RIGHT_EYE, RIGHT_EYE_OUTER, LEFT_EAR,
     RIGHT_EAR, MOUTH_LEFT, MOUTH_RIGHT, LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST,
     RIGHT_WRIST, LEFT_PINKY, RIGHT_PINKY, LEFT_INDEX, RIGHT_INDEX, LEFT_THUMB, RIGHT_THUMB, LEFT_HIP, RIGHT_HIP,
     LEFT_KNEE, RIGHT_KNEE, LEFT_ANKLE, RIGHT_ANKLE, LEFT_HEEL, RIGHT_HEEL, LEFT_FOOT_INDEX, RIGHT_FOOT_INDEX) = range(
        33)

    # 计算足尖距离
    LFOOT_coor = pose_param[LEFT_FOOT_INDEX]
    RFOOT_coor = pose_param[RIGHT_FOOT_INDEX]
    distance_foot = np.linalg.norm(LFOOT_coor - RFOOT_coor)

    # 计算足跟距离
    LHEEL_coor = pose_param[LEFT_HEEL]
    RHEEL_coor = pose_param[RIGHT_HEEL]
    distance_heel = np.linalg.norm(LHEEL_coor - RHEEL_coor)

    dict_distances = {"distance_foot": distance_foot, "distance_heel": distance_heel}

    return dict_distances


def calculateAccelerationList(y_list, sampling_rate):
    y = np.asarray(y_list, dtype=np.float32)
    if len(y) < 3:
        return np.zeros(max(0, len(y) - 1), dtype=np.float32)
    dt = 1 / sampling_rate
    velocity = np.gradient(y, dt)
    acceleration = np.gradient(velocity, dt)
    return np.abs(acceleration)


def lowpass_or_smooth(values, sampling_rate):
    values = np.asarray(values, dtype=np.float32)
    if len(values) < 8:
        return values

    cutoff = min(10.0, sampling_rate * 0.35)
    if cutoff <= 0 or cutoff >= sampling_rate / 2:
        window = max(3, int(sampling_rate * 0.08))
        kernel = np.ones(window, dtype=np.float32) / window
        return np.convolve(values, kernel, mode="same")

    try:
        b, a = sm.signal.build_filter(cutoff, sampling_rate, 'low', filter_order=2)
        return sm.signal.filter_signal(b, a, values)
    except Exception:
        window = max(3, int(sampling_rate * 0.08))
        kernel = np.ones(window, dtype=np.float32) / window
        return np.convolve(values, kernel, mode="same")


def adaptive_binary(signal):
    y = np.asarray(signal, dtype=np.float32)
    if len(y) == 0:
        return y.astype(int)

    median = np.median(y)
    mad = np.median(np.abs(y - median))
    p50, p90 = np.percentile(y, [50, 90])
    threshold = median + max(1.4826 * mad * 1.5, (p90 - p50) * 0.35, np.max(y) * 0.08)
    active = y > threshold

    active_ratio = np.mean(active)
    if active_ratio < 0.03:
        active = y > np.percentile(y, 70)
    elif active_ratio > 0.70:
        active = y > np.percentile(y, 85)

    return active.astype(int)


def repair_y_hf(y_hf, threshold):
    """
    修复y_hf数组，确保只包含0,1,2且满足状态转移规则
    规则: 0→1→2 || 2→1→0 || 0->2 || 2->0
    删除: 过小的步态区间
    """
    points = []
    repaired = y_hf.copy()
    for i in range(1, len(y_hf)):
        if y_hf[i - 1] != y_hf[i]:
            points.append(i)

    for i in range(1, len(points) - 1):
        if y_hf[points[i]] == 1:
            if y_hf[points[i - 1]] == 0 and y_hf[points[i + 1]] == 0:
                repaired[points[i]:points[i + 1]] = 0
            if y_hf[points[i - 1]] == 2 and y_hf[points[i + 1]] == 2:
                repaired[points[i]:points[i + 1]] = 2

    return repaired


def remove_short_ones(y_hf, min_length=10):
    y = y_hf.copy()
    n = len(y)
    start = None

    for i in range(n):
        if y[i] == 2:
            if start is None:
                start = i  # 连续1段的开始
        else:
            if start is not None:
                length = i - start
                if length < min_length:
                    y[start:i] = 0  # 将这一段短的1置为0
                start = None
    # 处理数组末尾如果还有连续1
    if start is not None:
        length = n - start
        if length < min_length:
            y[start:n] = 0

    return y


def find_edges(y):
    y_up = []  # 0 to 2
    y_down = []  # 2 to 0

    for i in range(1, len(y)):
        if y[i - 1] == 0 and y[i] == 2:
            y_up.append(i)
        elif y[i - 1] == 2 and y[i] == 0:
            y_down.append(i)
    return y_up, y_down


def _cycle_debug(kind, record, reason=None, **details):
    """Retain V3 fields/events and add the score audit to every cycle message."""
    payload = {"start": float(record["st"]), "end": float(record["ed"]),
               "duration": float(record["circle"]), "confidence": record["cycle_confidence"],
               "reason": reason or record["reason"], "cycle_id": record.get("cycle_id"),
               "score": record.get("score"), "level": record["cycle_confidence"],
               "cycle_side": record.get("cycle_side"),
               "anchor_turn_start": record.get("anchor_turn_start"),
               "anchor_turn_end": record.get("anchor_turn_end"),
               "penalty_reason": record.get("penalty_reason", []),
               "source": record.get("cycle_source", "event_candidates"),
               "score_components": record.get("score_components", {}),
               "raw_score": record.get("raw_score"),
               "audit_penalty": record.get("audit_penalty", 0.0),
               "audit_exclusion": record.get("audit_exclusion"),
               "foot_phases": record.get("foot_phases", {})}
    for side in ("left", "right"):
        for phase, suffix in (("stance", "_st"), ("swing", "_sw")):
            value = record.get(side + suffix)
            payload[f"{side}_{phase}_seconds"] = float(value) if value is not None and np.isfinite(value) else None
    payload.update(details)
    _debug(kind, **payload)


def _set_quality(record, quality, reason):
    record["cycle_confidence"] = record["confidence"] = record["level"] = quality
    record["reason"] = reason
    if reason not in record["reasons"]:
        record["reasons"].append(reason)
    return record


def _foot_events(values, side, frame_time, start_time):
    """The FSM emits events only; it never emits a cycle or updates statistics."""
    state, observed, swing_start, unknown_start = -1, -1, None, None
    bundle = {"side": side, "events": [], "up": [], "down": [], "swings": [],
              "states": np.asarray(values), "frame_time": frame_time, "start_time": start_time,
              "period": None}
    for frame, value in enumerate(values):
        new = int(value) if np.isfinite(value) and value in (0, 2) else -1
        timestamp = float(start_time + frame * frame_time)
        if new != observed:
            _debug("state_change", side=side, frame=frame, time=timestamp, previous=observed, state=new)
        observed = new
        if new == -1:
            if unknown_start is None:
                unknown_start = frame
            if (frame - unknown_start + 1) * frame_time > MAX_OCCLUSION_SECONDS:
                state, swing_start = -1, None
            continue
        if unknown_start is not None:
            if (frame - unknown_start) * frame_time > MAX_OCCLUSION_SECONDS:
                state, swing_start = -1, None
            unknown_start = None
        event_type = None
        if state == 0 and new == 2:
            swing_start = frame
            bundle["up"].append(frame)
            event_type = "swing_start"
        elif state == 2 and new == 0:
            bundle["down"].append(frame)
            if swing_start is not None:
                bundle["swings"].append((swing_start, frame))
            event_type = "stance_start"
        if event_type:
            event = {"side": side, "event": event_type, "frame": frame, "time": timestamp,
                     "complete": swing_start is not None if event_type == "stance_start" else False}
            bundle["events"].append(event)
            _debug("foot_event", **event)
            if event_type == "stance_start":
                swing_start = None
        state = new
    return bundle


def _event_bundle(events, side):
    if isinstance(events, dict):
        return events
    # Public candidate generation also accepts event lists in media seconds.
    ordered = sorted(events, key=lambda e: e["time"])
    result = {"side": side, "events": ordered, "states": None, "period": None}
    return result


def _phase_evidence(bundle, begin, end):
    events = bundle["events"]
    complete = []
    opened = None
    for event in events:
        name = event.get("event", event.get("type"))
        if name in LIFT_EVENTS:
            opened = float(event["time"])
        elif name in CONTACT_EVENTS:
            close = float(event["time"])
            if opened is not None and begin - 1e-8 <= opened < close <= end + 1e-8:
                complete.append((opened, close))
            opened = None
    inside = [e for e in events if begin - 1e-8 <= e["time"] < end - 1e-8]
    peaks = sum(e.get("event", e.get("type")) in LIFT_EVENTS for e in inside)
    states = bundle.get("states")
    if states is None:
        # Sparse event lists cannot demonstrate per-frame coverage.
        return {"complete": len(complete), "support": len(inside), "peaks": peaks,
                "coverage": 0.0, "stance": float("nan"), "swing": float("nan")}
    step, origin = bundle["frame_time"], bundle["start_time"]
    first = max(0, int(round((begin - origin) / step)))
    last = min(len(states), int(round((end - origin) / step)))
    section = states[first:last]
    stance_frames = np.count_nonzero(section == 0)
    swing_frames = np.count_nonzero(section == 2)
    observed_frames = stance_frames + swing_frames
    coverage = float(observed_frames / max(1, last - first))
    stance = float(stance_frames * step) if observed_frames else float("nan")
    swing = float(swing_frames * step) if observed_frames else float("nan")
    # Independently measure both phases; never define stance as cycle - swing.
    return {"complete": len(complete), "support": len(inside), "peaks": peaks,
            "coverage": coverage, "stance": stance, "swing": swing,
            "toe_off_fraction": (complete[0][0] - begin) / (end - begin) if len(complete) == 1 else None}


def _observed_phase_times(bundle, first, last, state, source_times):
    """Check that both boundaries and enough of the phase were observed."""
    start, end = float(first["time"]), float(last["time"])
    if not (np.isfinite(start) and np.isfinite(end) and start < end):
        return None
    step = bundle.get("frame_time", 0.0)
    states = bundle.get("states")
    if states is not None:
        section = states[first["frame"]:last["frame"]]
        observed = section == state
        if not len(section) or np.mean(observed) < 0.80:
            return None
        if any((b - a) * step > MAX_OCCLUSION_SECONDS + 1e-6 for a, b in _finite_runs(~observed)):
            return None
    if source_times is None:
        return start, end
    if len(source_times) < 2:
        return None
    # The uniform grid only drives event detection. Measure durations between
    # the closest actual presentation or acquisition times.
    events = np.asarray((start, end))
    after = np.minimum(np.searchsorted(source_times, events), len(source_times) - 1)
    before = np.maximum(after - 1, 0)
    index = np.where(abs(source_times[before] - events) <= abs(source_times[after] - events), before, after)
    a, b = index
    if a >= b or np.any(abs(source_times[index] - events) > step + 1e-6):
        return None
    if np.any(np.diff(source_times[a:b + 1]) > MAX_OCCLUSION_SECONDS + 1e-6):
        return None
    return float(source_times[a]), float(source_times[b])


def _foot_phase_measurements(bundle, begin, end, source_times):
    """Associate the foot that contacts within one anchor stride with its next lift."""
    events = bundle["events"]
    names = [event.get("event", event.get("type")) for event in events]
    contacts = [i for i, event in enumerate(events) if names[i] in CONTACT_EVENTS
                and begin - 1e-6 <= event["time"] < end - 1e-6]
    if len(contacts) != 1:
        return None
    index = contacts[0]
    if index + 1 >= len(events) or names[index + 1] not in LIFT_EVENTS:
        return None
    stance = _observed_phase_times(bundle, events[index], events[index + 1], 0, source_times)
    if stance is None or stance[1] - stance[0] >= end - begin:
        return None
    # The opposite toe-off may be later than the end of the anchor stride.
    # The following initial contact is needed only for a full swing measurement.
    swing = None
    if index + 2 < len(events) and names[index + 2] in CONTACT_EVENTS:
        swing = _observed_phase_times(bundle, events[index + 1], events[index + 2], 2, source_times)
    return {"initial_contact": stance[0], "toe_off": stance[1], "stance_seconds": stance[1] - stance[0],
            "next_contact": swing[1] if swing else None,
            "swing_seconds": swing[1] - swing[0] if swing else None}


def calculate_cycle_quality_score(record, expected_period=None):
    """Return an explainable 0..100 score without altering the input record.

    Missing evidence loses points rather than inventing phases or vetoing a
    cycle. Identity exclusions are separate from the raw motion quality.
    """
    duration = float(record["circle"])
    weights = QUALITY_SCORE_WEIGHTS
    components = {key: 0.0 for key in weights}
    reasons = []
    if not np.isfinite(duration) or duration <= 0:
        return {"score": 0.0, "reason": ["invalid_duration"], "components": components,
                "raw_score": 0.0, "audit_penalty": 0.0, "phase_error": None}
    if MIN_CYCLE_SECONDS <= duration <= MAX_CYCLE_SECONDS:
        margin = max((MAX_CYCLE_SECONDS - MIN_CYCLE_SECONDS) * 0.1, 1e-9)
        edge = min(duration - MIN_CYCLE_SECONDS, MAX_CYCLE_SECONDS - duration)
        length_fraction = 0.8 + 0.2 * min(1.0, edge / margin)
        if length_fraction < 1.0:
            reasons.append("duration_near_boundary")
    else:
        boundary = MIN_CYCLE_SECONDS if duration < MIN_CYCLE_SECONDS else MAX_CYCLE_SECONDS
        length_fraction = 0.8 * max(0.0, 1.0 - abs(duration - boundary) / (boundary * 0.5))
        reasons.append("duration_out_of_range")
    components["duration"] = weights["duration"] * length_fraction

    evidence = record.get("evidence", {})
    errors, complete_sides, repeated = [], 0, 0
    for side in ("left", "right"):
        item = evidence.get(side, {})
        complete = item.get("complete", 0) > 0
        complete_sides += int(complete)
        repeated += max(0, item.get("peaks", 0) - 1)
        coverage = item.get("coverage", 0.0)
        coverage = float(np.clip(coverage, 0.0, 1.0)) if np.isfinite(coverage) else 0.0
        stance, swing = record.get(side + "_st"), record.get(side + "_sw")
        measured = (stance is not None and swing is not None
                    and np.isfinite(stance) and np.isfinite(swing) and min(stance, swing) >= 0)
        fidelity = 0.0
        if measured:
            error = abs(stance + swing - duration) / duration
            errors.append(float(error))
            balance = min(1.0, min(stance, swing) / (duration * 0.15))
            fidelity = max(0.0, 1.0 - error / 0.3) * balance
            if error >= 0.15:
                reasons.append("phase_sum_error")
        else:
            reasons.append("phase_measurement_missing")
        # Each foot contributes 15 points: complete event 9, independently
        # measured phases 4, observed state coverage 2. With neither complete
        # event, even perfect other evidence cannot reach VALID (maximum 74).
        fraction = 0.6 * complete + (4.0 / 15.0) * fidelity + (2.0 / 15.0) * coverage
        components["phase"] += weights["phase"] * 0.5 * fraction
        if not complete:
            reasons.append("weak_" + side + "_support")
        if coverage <= 0.8:
            reasons.append("insufficient_state_coverage")
    if complete_sides == 0:
        reasons.append("incomplete_foot_events")
    elif complete_sides == 1:
        reasons.append("single_side_only")

    change = record.get("temporal_change")
    if change is None or not np.isfinite(change):
        continuity = 0.5
        reasons.append("temporal_neighbor_missing")
    else:
        continuity = max(0.0, 1.0 - max(0.0, abs(float(change)) - 0.1) / 0.7)
        if change > 0.1:
            reasons.append("temporal_variation")
        if change >= 0.5:
            reasons.append("temporal_change_at_least_50_percent")
    components["continuity"] = weights["continuity"] * continuity

    risk_penalty = 0.0
    period = expected_period if expected_period is not None else record.get("expected_period")
    supported_period = period is not None and np.isfinite(period) and period > 0
    time_anomaly = not MIN_CYCLE_SECONDS <= duration <= MAX_CYCLE_SECONDS
    if not supported_period:
        risk_penalty += 3.0
        reasons.append("cadence_unconfirmed")
    elif duration < period * 0.7:
        risk_penalty += 16.0
        time_anomaly = True
        reasons.extend(["half_cycle", "possible_half_cycle"])
    elif duration > period * 1.6:
        risk_penalty += 14.0
        time_anomaly = True
        reasons.append("multiple_period_fragment")
    elif abs(duration - period) / period > MAX_CADENCE_DEVIATION:
        risk_penalty += min(10.0, 20.0 * (abs(duration - period) / period - MAX_CADENCE_DEVIATION))
        reasons.append("cadence_duration_mismatch")
    if repeated:
        risk_penalty += min(12.0, repeated * 6.0)
        reasons.append("repeated_peaks")
    if complete_sides == 0:
        risk_penalty += 8.0
    unstable_boundary = record.get("boundary_reconfirmed") is False
    if unstable_boundary:
        risk_penalty += 8.0
        reasons.append("boundary_not_reconfirmed")
    components["half_cycle_risk"] = weights["half_cycle_risk"] * max(0.0, 1.0 - risk_penalty / 20.0)
    raw_score = round(float(sum(components.values())), 6)
    score = raw_score
    # A half-cycle suspicion alone is a deduction. Only the conjunction of
    # anomalous timing, incomplete phase and a repeated boundary merits
    # this combined-anomaly cap. Preserve all contributing evidence.
    phase_incomplete = complete_sides < 2 or len(errors) < 2 or max(errors, default=1.0) >= 0.15
    if time_anomaly and phase_incomplete and (repeated or record.get("repeated_boundary", False)):
        score = min(score, max(0.0, CANDIDATE_SCORE_THRESHOLD - 1.0))
        reasons.append("combined_time_phase_boundary_anomaly")
    if record.get("cycle_source") == SAGITTAL_SOURCE:
        anchor = evidence.get(record.get("cycle_side"), {})
        fraction = anchor.get("toe_off_fraction")
        if (anchor.get("complete") != 1 or anchor.get("peaks") != 1
                or fraction is None or not 0.20 <= fraction <= 0.90
                or anchor.get("coverage", 0.0) < 0.65):
            score = min(score, VALID_SCORE_THRESHOLD - 1.0)
            reasons.append("anchor_phase_unconfirmed")
    if (supported_period and duration < period * 0.70 and
            (phase_incomplete or record.get("cycle_source") != SAGITTAL_SOURCE)):
        # Cadence by itself is imperfect, but a visual height fragment should
        # not enter the totals as a strongly supported full stride.
        score = min(score, VALID_SCORE_THRESHOLD - 1.0)
        reasons.append("short_cycle_needs_review")
    if unstable_boundary:
        score = min(score, VALID_SCORE_THRESHOLD - 1.0)
    if record.get("audit_exclusion"):
        score = 0.0
        reasons.append(record["audit_exclusion"])
    return {"score": float(np.clip(score, 0.0, 100.0)),
            "reason": list(dict.fromkeys(reasons)),
            "components": {key: round(value, 6) for key, value in components.items()},
            "raw_score": raw_score, "audit_penalty": round(raw_score - score, 6),
            "phase_error": max(errors) if errors else None}


def assess_cycle_quality(record, expected_period=None):
    """Compatibility entry point: attach score and derive the three grades."""
    if expected_period is not None:
        record["expected_period"] = expected_period
    result = calculate_cycle_quality_score(record)
    record.update(score=result["score"], raw_score=result["raw_score"],
                  score_components=result["components"], audit_penalty=result["audit_penalty"],
                  penalty_reason=result["reason"], phase_error=result["phase_error"])
    record.setdefault("reasons", [])
    for reason in result["reason"]:
        if reason not in record["reasons"]:
            record["reasons"].append(reason)
    quality = ("VALID" if record["score"] >= VALID_SCORE_THRESHOLD else
               "CANDIDATE" if record["score"] >= CANDIDATE_SCORE_THRESHOLD else "REJECT")
    return _set_quality(record, quality, ";".join(result["reason"]) or "all_quality_checks_passed")


def _exclude_cycle(record, reason):
    """Prevent duplicate statistics without hiding the pre-exclusion score."""
    record["audit_exclusion"] = reason
    return assess_cycle_quality(record)


def generate_cycle_candidates(left_events, right_events, *, source_times=None):
    """Create candidates from adjacent same-foot closing events, retaining failures."""
    streams = {"left": _event_bundle(left_events, "left"), "right": _event_bundle(right_events, "right")}
    periods = [b.get("period") for b in streams.values() if b.get("period") is not None]
    expected = float(np.median(periods)) if periods and max(periods) / min(periods) <= 1.3 else None
    candidates = []
    for side in ("right", "left"):
        source = streams[side].get("source", "event_candidates")
        side_period = (streams[side].get("period") or expected) if source == SAGITTAL_SOURCE else expected
        closings = [e for e in streams[side]["events"]
                    if e.get("event", e.get("type")) in CONTACT_EVENTS]
        for first_contact, last_contact in zip(closings[:-1], closings[1:]):
            begin, end = float(first_contact["time"]), float(last_contact["time"])
            evidence = {foot: _phase_evidence(bundle, begin, end) for foot, bundle in streams.items()}
            step = streams[side].get("frame_time")
            duration = end - begin
            if step and source != SAGITTAL_SOURCE:
                duration = round(duration / step) * step
            record = {"st": begin, "ed": end, "circle": float(duration), "start": begin, "end": end,
                      "duration": float(duration), "cycle_side": side, "cycle_source": source,
                      "cycle_confidence": "CANDIDATE", "confidence": "CANDIDATE", "reason": "created",
                      "reasons": [], "evidence": evidence, "expected_period": side_period,
                      "cycle_id": f"candidate:{side}:{begin:.6f}:{end:.6f}",
                      "state_coverage": min(e["coverage"] for e in evidence.values()), "phase_error": None,
                      "foot_phases": {foot: _foot_phase_measurements(bundle, begin, end, source_times)
                                      for foot, bundle in streams.items()}}
            if source == SAGITTAL_SOURCE:
                record["anchor_turn_start"] = first_contact.get("turn_time", begin)
                record["anchor_turn_end"] = last_contact.get("turn_time", end)
            for foot in ("left", "right"):
                record[foot + "_st"] = evidence[foot]["stance"]
                record[foot + "_sw"] = evidence[foot]["swing"]
            assess_cycle_quality(record)
            candidates.append(record)
            _cycle_debug("cycle_candidate_created", record)
    return candidates


def _quality_score(record):
    rank = {"VALID": 2, "CANDIDATE": 1, "REJECT": 0}
    evidence = record.get("evidence", {})
    complete = sum(e.get("complete", 0) > 0 for e in evidence.values())
    expected = record.get("expected_period")
    rhythm = -abs(record["circle"] / expected - 1) if expected else 0.0
    return (record.get("score", rank[record["cycle_confidence"]] * 25.0), record.get("state_coverage", 0), complete,
            rhythm, record.get("cycle_side") == "right", -record["st"])


def _overlap_ratio(first, second):
    intersection = max(0.0, min(first["ed"], second["ed"]) - max(first["st"], second["st"]))
    # Symmetric overlap against the longer interval. A nested half-cycle must
    # not be disguised as a duplicate of a full cycle.
    return intersection / max(first["circle"], second["circle"], 1e-9)


def merge_duplicate_cycles(candidates, return_rejected=False):
    kept, rejected = [], []
    for candidate in sorted(deepcopy(candidates), key=_quality_score, reverse=True):
        if candidate.get("audit_exclusion"):
            rejected.append(candidate)
            continue
        duplicate = next((old for old in kept if _overlap_ratio(candidate, old) > 0.7 + 1e-9), None)
        if duplicate is None:
            kept.append(candidate)
        else:
            _exclude_cycle(candidate, "duplicate_cycle")
            _cycle_debug("cycle_merge", duplicate, "overlap_above_70_percent",
                         discarded_start=candidate["st"], discarded_end=candidate["ed"],
                         overlap=_overlap_ratio(candidate, duplicate))
            _cycle_debug("cycle_rejected", candidate)
            rejected.append(candidate)
    kept.sort(key=lambda r: r["st"])
    return (kept, rejected) if return_rejected else kept


def _select_primary_cycles(candidates, preferred_side=None):
    chosen, alternatives = [], []

    def rank(record):
        valid = record["cycle_confidence"] == "VALID"
        return (valid, valid and record["cycle_side"] == preferred_side, _quality_score(record))

    for record in sorted(candidates, key=rank, reverse=True):
        overlap = any(min(record["ed"], old["ed"]) - max(record["st"], old["st"]) > 1e-6 for old in chosen)
        if overlap:
            _exclude_cycle(record, "overlapping_alternate_anchor")
            alternatives.append(record)
        else:
            chosen.append(record)
    return sorted(chosen, key=lambda r: r["st"]), alternatives


def validate_temporal_consistency(cycles, previous_cycle=None):
    """Update the 25-point continuity evidence and rescore without grade vetoes."""
    result = deepcopy(cycles)
    eligible = sorted((r for r in result if not r.get("audit_exclusion")), key=lambda r: r["st"])
    for index, record in enumerate(eligible):
        previous = eligible[index - 1] if index else previous_cycle
        if previous is not None and record["st"] - previous["ed"] > MAX_EVENT_PERIOD_SECONDS:
            previous = None
        neighbor = previous
        if neighbor is None and index + 1 < len(eligible):
            future = eligible[index + 1]
            if future["st"] - record["ed"] <= MAX_EVENT_PERIOD_SECONDS:
                neighbor = future
        if neighbor is None:
            record["temporal_change"] = None
            assess_cycle_quality(record)
            continue
        # For T(i)->T(i+1), always divide by the earlier duration.
        denominator = previous["circle"] if previous is not None else record["circle"]
        change = abs(record["circle"] - neighbor["circle"]) / max(denominator, 1e-9)
        record["temporal_change"] = float(change)
        assess_cycle_quality(record)
    return result


def _evaluate_events(left, right, preferred_side=None, *, source_times=None):
    generated = generate_cycle_candidates(left, right, source_times=source_times)
    # Compare adjacent strides of the same foot before competing for a single
    # session count. Otherwise the two phase-shifted anchors inflate variation.
    if preferred_side is not None:
        generated = [
            record for side in ("left", "right")
            for record in validate_temporal_consistency([r for r in generated if r["cycle_side"] == side])
        ]
    survivors, rejected = merge_duplicate_cycles(generated, return_rejected=True)
    primary, alternate = _select_primary_cycles(survivors, preferred_side)
    evaluated = primary if preferred_side is not None else validate_temporal_consistency(primary)
    evaluated.extend(rejected + alternate)
    for record in evaluated:
        _cycle_debug("cycle_rejected" if record["cycle_confidence"] == "REJECT" else "cycle_validated", record)
    return sorted(evaluated, key=lambda r: (r["st"], r["cycle_side"]))


def _cycle_result(records, frame_time, start_time):
    if not records:
        return False, start_time, False
    sp = max(0, int(round((max(r["ed"] for r in records) - start_time) / frame_time)) - 1)
    return sp, start_time + sp * frame_time, records


def get_gait_cycle(y_hf_1, y_hf_2, frame_time, start_time):
    """Legacy interface: right states, left states -> all quality-assessed outcomes."""
    if not np.isfinite(frame_time) or frame_time <= 0 or not np.isfinite(start_time):
        raise ValueError("frame_time and start_time must be finite; frame_time must be positive")
    if len(y_hf_1) != len(y_hf_2):
        raise ValueError("left/right state arrays must have equal lengths")
    if len(y_hf_1) < 3:
        return False, start_time, False
    right = _foot_events(y_hf_1, "right", frame_time, start_time)
    left = _foot_events(y_hf_2, "left", frame_time, start_time)
    return _cycle_result(_evaluate_events(left, right), frame_time, start_time)


def summarize_cycles(records):
    counts = {quality: sum(r["cycle_confidence"] == quality for r in records)
              for quality in ("VALID", "CANDIDATE", "REJECT")}
    durations = [r["circle"] for r in records if r["cycle_confidence"] == "VALID"]
    scores = [r["score"] for r in records if r.get("score") is not None and np.isfinite(r["score"])]
    return {"candidate_total": len(records), "cycle_count": counts["VALID"], **counts,
            "mean_cycle": float(np.mean(durations)) if durations else None,
            "std_cycle": float(np.std(durations, ddof=0)) if durations else None,
            "mean_score": float(np.mean(scores)) if scores else None,
            "latest_score": records[-1].get("score") if records else None}


class BilateralSupportHistory:
    """One pair of measured support episodes per committed stride."""
    def __init__(self, require_valid=True):
        self.require_valid = require_valid
        self.cycles = deque(maxlen=max(SUPPORT_HISTORY_WINDOWS))

    def append(self, record):
        if self.require_valid and (record.get("cycle_confidence") != "VALID" or record.get("audit_exclusion")):
            return False
        phases = record.get("foot_phases", {})
        pair = tuple(phases.get(side) for side in ("left", "right"))
        for phase in pair:
            if phase is None:
                return False
            start, end, seconds = (phase.get(key) for key in ("initial_contact", "toe_off", "stance_seconds"))
            if not all(value is not None and np.isfinite(value) for value in (start, end, seconds)):
                return False
            if seconds <= 0 or not np.isclose(end - start, seconds, rtol=0, atol=1e-6):
                return False
        if self.cycles:
            _, previous_exits = self.cycles[-1]
            if any(phase["initial_contact"] < last - 1e-6 for phase, last in zip(pair, previous_exits)):
                return False
        self.cycles.append((tuple(phase["stance_seconds"] for phase in pair),
                            tuple(phase["toe_off"] for phase in pair)))
        return True

    def snapshot(self, window):
        if window not in SUPPORT_HISTORY_WINDOWS:
            raise ValueError("supported history windows are 5 and 10 cycles")
        recent = list(self.cycles)[-window:]
        if not recent:
            return None, None, 0
        average = sum(sum(pair) for pair, _ in recent) / (2 * len(recent))
        return recent[-1][0], average, len(recent)


class LiveFootstepEvents:
    """Observe one foot lifting and returning, without a bilateral-cycle delay."""
    def __init__(self):
        self.last_events = {}
        self.next_id = 1

    def process(self, bundles, source_times=None):
        if source_times is not None:
            source_times = np.asarray(source_times, dtype=float)
            source_times = source_times[np.isfinite(source_times)]
        candidates = []
        for side, bundle in bundles.items():
            events = bundle["events"]
            for lift, contact in zip(events, events[1:]):
                if lift["event"] not in LIFT_EVENTS or contact["event"] not in CONTACT_EVENTS:
                    continue
                if not contact.get("complete"):
                    continue
                times = _observed_phase_times(bundle, lift, contact, 2, source_times)
                if times is None:
                    continue
                lift_turn = lift.get("turn_time", lift["time"])
                contact_turn = contact.get("turn_time", contact["time"])
                candidates.append((times[1], side, times[0], lift_turn, contact_turn))
        steps = []
        for contact_time, side, lift_time, lift_turn, contact_turn in sorted(candidates):
            previous = self.last_events.get(side)
            if previous is not None and (lift_turn <= previous[0] + 0.12 or contact_turn <= previous[1] + 0.12):
                continue
            self.last_events[side] = (lift_turn, contact_turn)
            steps.append({"step_id": f"step:{self.next_id}", "side": side,
                          "lift_off": lift_time, "contact_time": contact_time,
                          "swing_seconds": contact_time - lift_time})
            self.next_id += 1
        return steps


class LiveBilateralFeedback:
    """Publish observed bilateral cycles without waiting for quality finalization."""
    def __init__(self):
        self.history = BilateralSupportHistory(require_valid=False)
        self.anchor_side = None
        self.last_turn_end = None
        self.next_id = 1

    def process(self, records):
        output = []
        for record in sorted(records, key=lambda item: (item["ed"], item["cycle_side"])):
            if self.anchor_side is not None and record["cycle_side"] != self.anchor_side:
                continue
            begin = record.get("anchor_turn_start", record["st"])
            end = record.get("anchor_turn_end", record["ed"])
            if self.last_turn_end is not None:
                # Turning-point identity prevents a revised boundary or the
                # opposite foot from counting the same observed cycle twice.
                if end <= self.last_turn_end + 0.12 or begin < self.last_turn_end - 0.12:
                    continue
            if not self.history.append(record):
                continue
            self.anchor_side = record["cycle_side"]
            self.last_turn_end = end
            observation = deepcopy(record)
            observation["detector_cycle_id"] = record["cycle_id"]
            observation["cycle_id"] = f"observation:{self.next_id}"
            observation["cycle_observation"] = True
            self.next_id += 1
            output.append(observation)
        return output


class GaitCycleTracker:
    """Session-local cadence, provisional observations and immutable final outcomes."""
    def __init__(self):
        self.entries = []
        self.periods = {}
        self.period_seen = {}
        self.session_start = None
        self.last_valid = None
        self.next_id = 1
        self.reference_side = None
        self.observed_records = []
        self.observed_bundles = {}

    def _update_periods(self, signals, sampling_rate, now):
        for side, heel, toe in (("left", signals[0], signals[2]), ("right", signals[1], signals[3])):
            position = np.where(np.isfinite(heel) & np.isfinite(toe), (heel + toe) / 2,
                                np.where(np.isfinite(heel), heel, toe))
            supported = [_height_period(position[begin:end], sampling_rate)
                         for begin, end in _finite_runs(np.isfinite(position))]
            supported = [value for value in supported if value is not None]
            if supported:
                self.periods[side] = float(np.median(supported))
                self.period_seen[side] = now
            elif now - self.period_seen.get(side, float("-inf")) > 5.0:
                self.periods.pop(side, None)
        if len(self.periods) == 1:
            # A trusted contralateral period can support event timing, but it
            # cannot manufacture opposite-foot events or make a single side VALID.
            period = next(iter(self.periods.values()))
            return {"left": period, "right": period}
        return self.periods.copy()

    def _match(self, record, seen_ids):
        matches = [entry for entry in self.entries if entry["record"]["cycle_id"] not in seen_ids
                   and entry["record"]["cycle_side"] == record["cycle_side"]
                   and (_overlap_ratio(entry["record"], record) > 0.7
                        or max(abs(entry["record"]["st"] - record["st"]),
                               abs(entry["record"]["ed"] - record["ed"])) <= 0.12)]
        return max(matches, key=lambda entry: _overlap_ratio(entry["record"], record)) if matches else None

    def process(self, left_heel_y, right_heel_y, left_foot_y, right_foot_y,
                sampling_rate, start_time, final=False, *, sagittal=None, source_times=None):
        signals = np.asarray((left_heel_y, right_heel_y, left_foot_y, right_foot_y), dtype=float)
        if signals.ndim != 2 or signals.shape[1] < 8:
            return []
        if self.session_start is None:
            self.session_start = start_time
        now = start_time + (signals.shape[1] - 1) / sampling_rate
        hints = self._update_periods(signals, sampling_rate, now)
        token = _PERIOD_HINTS.set(hints)
        event_bundles = {}
        try:
            kwargs = ({"sagittal": sagittal, "preferred_side": self.reference_side,
                       "previous_cycle": self.last_valid} if sagittal is not None else {})
            if source_times is not None:
                kwargs["source_times"] = source_times
            kwargs["event_bundles"] = event_bundles
            _, _, records = realtime_analysis(*signals, sampling_rate, start_time, **kwargs)
        finally:
            _PERIOD_HINTS.reset(token)
        self.observed_records = deepcopy(records or [])
        self.observed_bundles = event_bundles
        seen_ids = set()
        for record in records or []:
            entry = self._match(record, seen_ids)
            if entry is None:
                record["cycle_id"] = self.next_id
                self.next_id += 1
                entry = {"record": record, "finalized": False}
                self.entries.append(entry)
            elif not entry["finalized"]:
                record["cycle_id"] = entry["record"]["cycle_id"]
                entry["record"] = record
            seen_ids.add(entry["record"]["cycle_id"])
        # Three maximum event periods allow startup evidence to settle before
        # provisional fragments are irrevocably counted.
        if not final and now - self.session_start < 3 * MAX_EVENT_PERIOD_SECONDS:
            return []
        cutoff = now if final else now - MAX_CYCLE_SECONDS - 0.25
        ready = [entry for entry in self.entries if not entry["finalized"] and entry["record"]["ed"] <= cutoff]
        output = []
        for entry in sorted(ready, key=lambda e: (e["record"]["st"], e["record"]["cycle_side"] != "right")):
            record = entry["record"]
            if record["cycle_id"] not in seen_ids and record["st"] >= start_time + 0.20:
                record["boundary_reconfirmed"] = False
                assess_cycle_quality(record)
            if not record.get("audit_exclusion"):
                committed = [old["record"] for old in self.entries if old["finalized"]
                             and old["record"]["cycle_confidence"] == "VALID"]
                if any(min(record["ed"], old["ed"]) - max(record["st"], old["st"]) > 1e-6
                       for old in committed):
                    _exclude_cycle(record, "overlap_with_finalized_cycle")
                else:
                    prior = [old for old in committed if old["ed"] <= record["st"] + 1e-6
                             and (record["cycle_source"] != SAGITTAL_SOURCE
                                  or old["cycle_side"] == record["cycle_side"])]
                    previous = max(prior, key=lambda old: old["ed"]) if prior else None
                    tested = validate_temporal_consistency([record], previous_cycle=previous)[0]
                    # A prior VALID, or an already checked future neighbor in this
                    # window, is sufficient; do not erase the latter at startup.
                    if (previous is not None
                            and record["st"] - previous["ed"] <= MAX_EVENT_PERIOD_SECONDS):
                        record = tested
                    if (record["cycle_confidence"] == "VALID"
                            and (self.last_valid is None or record["ed"] > self.last_valid["ed"])):
                        self.last_valid = deepcopy(record)
                        if self.reference_side is None and record["cycle_source"] == SAGITTAL_SOURCE:
                            self.reference_side = record["cycle_side"]
            entry["record"], entry["finalized"] = record, True
            _cycle_debug("cycle_rejected" if record["cycle_confidence"] == "REJECT" else "cycle_validated",
                         record, final=True, cycle_id=record["cycle_id"],
                         media_start=record["st"] - self.session_start,
                         media_end=record["ed"] - self.session_start)
            output.append(deepcopy(record))
        return output

    def results(self):
        return [deepcopy(e["record"]) for e in self.entries if e["finalized"]]

def _finite_runs(mask):
    edges = np.diff(np.r_[False, mask, False].astype(int))
    return list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))


def _prepare_signal(values, sampling_rate):
    y = np.asarray(values, dtype=float).copy()
    # Interpolate only bounded gaps. Long occlusions remain unknown and cannot
    # generate acceleration peaks at their boundaries.
    for begin, end in _finite_runs(~np.isfinite(y)):
        if begin > 0 and end < len(y) and (end - begin) / sampling_rate <= MAX_OCCLUSION_SECONDS:
            y[begin:end] = np.linspace(y[begin - 1], y[end], end - begin + 2)[1:-1]
            _debug("signal_repair", begin=int(begin), end=int(end), reason="short_occlusion")
    return y


def _foot_states(heel, toe, sampling_rate, side):
    """Directed height hysteresis; one lift/return sequence per oscillation.

    Unlike absolute acceleration, signed height distinguishes lifting from
    returning. The phase is tied to motion, not the first burst in a window.
    """
    position = np.where(np.isfinite(heel) & np.isfinite(toe), (heel + toe) / 2,
                        np.where(np.isfinite(heel), heel, toe))
    states = np.full(len(position), -1, dtype=int)
    for begin, end in _finite_runs(np.isfinite(position)):
        values = position[begin:end]
        if len(values) < 8:
            continue
        smooth_window = min(len(values) // 2 * 2 - 1, max(5, int(sampling_rate * 0.2) // 2 * 2 + 1))
        trend_window = min(len(values) // 2 * 2 - 1, int(sampling_rate * 3) // 2 * 2 + 1)
        smooth = savgol_filter(values, smooth_window, 2)
        directed = smooth - savgol_filter(smooth, trend_window, 2)
        lower, upper = np.percentile(directed, [10, 90])
        noise = float(np.median(np.abs(np.diff(values))))
        if upper - lower <= max(1e-6, noise * 3):
            states[begin:end] = 0
            _debug("state_repair", side=side, begin=int(begin), end=int(end), reason="insufficient_height_motion")
            continue
        enter = float(lower + (upper - lower) * 0.4)
        release = float(lower + (upper - lower) * 0.6)
        state = 2 if directed[0] < enter else 0
        for index, value in enumerate(directed):
            if state == 0 and value < enter:
                state = 2
            elif state == 2 and value > release:
                state = 0
            states[begin + index] = state
        _debug("height_state_thresholds", side=side, begin=int(begin), end=int(end),
               enter=enter, release=release, motion_range=float(upper - lower))
    return states


def _height_period(values, sampling_rate):
    if len(values) < sampling_rate * 3:
        return None
    smooth_window = min(len(values) // 2 * 2 - 1, max(5, int(sampling_rate * 0.2) // 2 * 2 + 1))
    trend_window = min(len(values) // 2 * 2 - 1, int(sampling_rate * 3) // 2 * 2 + 1)
    smooth = savgol_filter(values, smooth_window, 2)
    centered = smooth - savgol_filter(smooth, trend_window, 2)
    if np.std(centered) < 1e-6:
        return None
    lags = np.arange(max(2, int(sampling_rate * MIN_EVENT_PERIOD_SECONDS)),
                     min(int(sampling_rate * MAX_EVENT_PERIOD_SECONDS), len(values) // 3) + 1)
    if len(lags) < 3:
        return None
    correlations = []
    for lag in lags:
        first, second = centered[:-lag], centered[lag:]
        correlations.append(float(np.corrcoef(first, second)[0, 1])
                            if min(np.std(first), np.std(second)) > 1e-6 else 0.0)
    peaks, _ = find_peaks(correlations)
    supported = [index for index in peaks if correlations[index] >= 0.55]
    return float(lags[supported[0]] / sampling_rate) if supported else None



def _sagittal_peaks(position, observed, rate):
    """Find visible turning points. Leave long gaps out of peak estimation."""
    repaired = _prepare_signal(np.where(observed, position, np.nan), rate)
    result = []
    for begin, end in _finite_runs(np.isfinite(repaired)):
        if end - begin < max(8, int(rate * 0.50)):
            continue
        window = min((end - begin - 1) // 2 * 2 + 1, max(3, int(rate * 0.20) // 2 * 2 + 1))
        smooth = savgol_filter(repaired[begin:end], window, 2)
        motion_range = np.percentile(smooth, 90) - np.percentile(smooth, 10)
        peaks, quality = find_peaks(
            smooth, distance=max(2, int(rate * MIN_CYCLE_SECONDS * 0.75)),
            prominence=max(0.12, 0.22 * motion_range), wlen=max(3, int(rate * 1.4) * 2 + 1),
        )
        margin = max(1, int(rate * 0.10))
        for index, prominence in zip(peaks + begin, quality["prominences"]):
            visible = observed[max(begin, index - margin):min(end, index + margin + 1)]
            if np.mean(visible) >= 0.60:
                result.append((int(index), float(prominence)))
    return result


def _refine_sagittal_contacts(contacts, pitch, observed, rate):
    """Estimate a local loading delay from visibly repeated foot lowering."""
    delays = []
    for frame, _ in contacts:
        if observed[frame] and pitch[frame] < -0.018:
            stop = min(len(pitch) - 1, frame + int(rate * 0.20) + 1)
            threshold = 0.55 * pitch[frame]
            for index in range(frame + 1, stop):
                # Two consecutive observations can confirm partial lowering,
                # without moving boundaries through an occluded interval.
                if not (observed[index] and observed[index + 1]):
                    break
                if min(pitch[index], pitch[index + 1]) >= threshold:
                    delays.append(index - frame)
                    break
    # Calibrate across successive contacts so an isolated noisy pitch change
    # does not stretch or shorten two consecutive intervals.
    if len(delays) < 3 or 2 * len(delays) < len(contacts):
        return contacts
    center = float(np.median(delays))
    if np.median(np.abs(np.asarray(delays) - center)) > rate * 0.055:
        return contacts
    shift = int(round(center))
    return [(frame + shift if frame + shift < len(pitch) and np.all(observed[frame:frame + shift + 1])
             else frame, prominence) for frame, prominence in contacts]


def _sagittal_bundle(heel, toe, heel_visibility, toe_visibility, pitch, rate, origin, side, boundary):
    heel_seen = np.isfinite(heel) & (heel_visibility >= SAGITTAL_MIN_VISIBILITY)
    toe_seen = np.isfinite(toe) & (toe_visibility >= SAGITTAL_MIN_VISIBILITY)
    heel_peaks = _sagittal_peaks(heel, heel_seen, rate)
    contacts = _refine_sagittal_contacts(heel_peaks, pitch, heel_seen & toe_seen, rate)
    lifts = _sagittal_peaks(-toe, toe_seen, rate)
    turn_points = [(i, 2, strength, i, origin + i / rate) for i, strength in lifts]
    for (frame, strength), (turn_frame, _) in zip(contacts, heel_peaks):
        event_time = origin + frame / rate
        if boundary is not None and abs(origin + turn_frame / rate - boundary[0]) <= 0.08:
            locked_frame = int(round((boundary[1] - origin) * rate))
            if 0 <= locked_frame < len(heel):
                # The previous stride's end and this stride's start share one
                # contact. Reuse it only when the original heel peak agrees.
                frame = locked_frame
                event_time = boundary[1]
        turn_points.append((frame, 0, strength, turn_frame, event_time))
    turn_points.sort()
    states = np.full(len(heel), -1, dtype=int)
    period_samples = []
    events = []
    for index, (frame, state, prominence, turn_frame, event_time) in enumerate(turn_points):
        if index + 1 < len(turn_points):
            next_frame, next_state, *_ = turn_points[index + 1]
            if state != next_state and 0 < (next_frame - frame) / rate < SAGITTAL_MAX_PERIOD_SECONDS:
                states[frame:next_frame] = state
                if state == 0 and index + 2 < len(turn_points) and turn_points[index + 2][1] == 0:
                    length = (turn_points[index + 2][0] - frame) / rate
                    if MIN_CYCLE_SECONDS <= length <= SAGITTAL_MAX_PERIOD_SECONDS:
                        period_samples.append(length)
        event = {"side": side, "event": "stance_start" if state == 0 else "swing_start",
                 "frame": frame, "time": event_time,
                 "complete": bool(index and state == 0 and turn_points[index - 1][1] == 2),
                 "source": SAGITTAL_SOURCE, "prominence": prominence,
                 "turn_time": origin + turn_frame / rate}
        events.append(event)
        _debug("foot_event", **event)
    states[~(heel_seen | toe_seen)] = -1
    for frame in np.flatnonzero(np.r_[True, states[1:] != states[:-1]]):
        _debug("state_change", side=side, frame=int(frame), time=origin + frame / rate,
               previous=int(states[frame - 1]) if frame else -1, state=int(states[frame]),
               source=SAGITTAL_SOURCE)
    visibility = np.minimum(heel_visibility, toe_visibility)
    visibility = visibility[np.isfinite(visibility)]
    return {"side": side, "source": SAGITTAL_SOURCE, "events": events, "states": states,
            "start_time": origin, "frame_time": 1 / rate,
            "period": float(np.median(period_samples)) if len(period_samples) >= 3 else None,
            "visibility": float(np.median(visibility)) if len(visibility) else 0.0}


def _sagittal_bundles(projection, rate, origin, previous_cycle):
    # Columns: four hip-relative foot x coordinates, four visibilities and
    # horizontal shoulder separation and each foot's heel-toe height.
    lh, rh, lt, rt, lhv, rhv, ltv, rtv, shoulder_span, left_pitch, right_pitch = projection.T
    reliable = np.isfinite(shoulder_span)
    if np.count_nonzero(reliable) < max(8, int(rate * 0.50)):
        return None
    if np.median(shoulder_span[reliable]) > 0.55:
        return None
    shoe_directions = np.r_[(lt - lh)[np.minimum(lhv, ltv) >= SAGITTAL_MIN_VISIBILITY],
                           (rt - rh)[np.minimum(rhv, rtv) >= SAGITTAL_MIN_VISIBILITY]]
    shoe_directions = shoe_directions[np.isfinite(shoe_directions)]
    if len(shoe_directions) < max(8, int(rate * 0.5)):
        return None
    direction = np.sign(np.median(shoe_directions))
    if np.mean(direction * shoe_directions >= 0.08) < 0.70:
        return None
    pinned = {}
    if previous_cycle is not None and previous_cycle.get("anchor_turn_end") is not None:
        pinned[previous_cycle["cycle_side"]] = (previous_cycle["anchor_turn_end"], previous_cycle["ed"])
    return {
        "left": _sagittal_bundle(direction * lh, direction * lt, lhv, ltv, left_pitch,
                                 rate, origin, "left", pinned.get("left")),
        "right": _sagittal_bundle(direction * rh, direction * rt, rhv, rtv, right_pitch,
                                  rate, origin, "right", pinned.get("right")),
    }


def realtime_analysis(left_heel_y, right_heel_y, left_foot_y, right_foot_y, sampling_rate, start_time,
                      *, sagittal=None, preferred_side=None, previous_cycle=None, source_times=None, event_bundles=None):
    """Same six inputs and legacy return tuple; only VALID records may be counted."""
    if not np.isfinite(sampling_rate) or sampling_rate <= 0 or not np.isfinite(start_time):
        raise ValueError("sampling_rate and start_time must be finite; rate must be positive")
    inputs = (left_heel_y, right_heel_y, left_foot_y, right_foot_y)
    if len({len(values) for values in inputs}) != 1:
        raise ValueError("all four signals must have the same frame count")
    if len(left_heel_y) < 8:
        return False, start_time, False
    if source_times is not None:
        source_times = np.asarray(source_times, dtype=float)
        source_times = source_times[np.isfinite(source_times)]
        if np.any(np.diff(source_times) <= 0):
            raise ValueError("frame timestamps must be strictly increasing")
    if sagittal is not None:
        projection = np.asarray(sagittal, dtype=float)
        if projection.shape != (len(left_heel_y), SAGITTAL_PROJECTION_COLUMNS):
            raise ValueError("sagittal observations must have eleven columns on the same clock")
        bundles = _sagittal_bundles(projection, sampling_rate, start_time, previous_cycle)
        if bundles is not None:
            if event_bundles is not None:
                event_bundles.update(bundles)
            preferred_side = preferred_side or max(
                bundles, key=lambda side: (bundles[side]["visibility"], side == "right")
            )
            records = _evaluate_events(bundles["left"], bundles["right"], preferred_side, source_times=source_times)
            return _cycle_result(records, 1 / sampling_rate, start_time)
    lh, rh, lt, rt = [_prepare_signal(values, sampling_rate) for values in inputs]
    states = {"left": _foot_states(lh, lt, sampling_rate, "left"),
              "right": _foot_states(rh, rt, sampling_rate, "right")}
    bundles = {}
    hints = _PERIOD_HINTS.get() or {}
    for side, heel, toe, original_heel, original_toe in (
        ("left", lh, lt, left_heel_y, left_foot_y), ("right", rh, rt, right_heel_y, right_foot_y)):
        observed = np.isfinite(original_heel) | np.isfinite(original_toe)
        # Events may bridge a short gap; phase/coverage must reflect real data.
        measured_states = np.where(observed, states[side], -1)
        bundle = _foot_events(states[side], side, 1 / sampling_rate, start_time)
        bundle["states"] = measured_states
        position = np.where(np.isfinite(heel) & np.isfinite(toe), (heel + toe) / 2,
                            np.where(np.isfinite(heel), heel, toe))
        periods = [_height_period(position[begin:end], sampling_rate)
                   for begin, end in _finite_runs(np.isfinite(position))]
        periods = [p for p in periods if p is not None]
        bundle["period"] = float(np.median(periods)) if periods else hints.get(side)
        bundles[side] = bundle
    if event_bundles is not None:
        event_bundles.update(bundles)
    records = _evaluate_events(bundles["left"], bundles["right"], source_times=source_times)
    return _cycle_result(records, 1 / sampling_rate, start_time)
