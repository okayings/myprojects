import os.path
import json
import logging
from collections import deque

import numpy as np
import sensormotion as sm
import matplotlib.pyplot as plt
from scipy.signal import find_peaks, savgol_filter


# Seconds, independent of rendering/processing throughput. These are configurable
# engineering limits, not a diagnosis or a target number of cycles.
MIN_CYCLE_SECONDS = 0.4
MAX_CYCLE_SECONDS = 2.5
MAX_OCCLUSION_SECONDS = 0.2
DEBUG_EVENTS = deque(maxlen=10000)
_debug_logger = logging.getLogger("stride.version2.gait")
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


def get_gait_cycle(y_hf_1, y_hf_2, frame_time, start_time):
    """Independent foot state machines; keep the legacy (sp, time, records) API.

    y_hf_1 is right, y_hf_2 is left; 0/2 are stance/swing proxies and -1
    means unknown. A complete opposite-foot swing is evidence, not a gate.
    """
    if not np.isfinite(frame_time) or frame_time <= 0:
        raise ValueError("frame_time must be finite and positive")
    n = min(len(y_hf_1), len(y_hf_2))
    if n < 3:
        return False, start_time, False
    states = {"right": np.asarray(y_hf_1[:n]), "left": np.asarray(y_hf_2[:n])}
    events = {side: _foot_events(values, side, frame_time, start_time)
              for side, values in states.items()}
    candidates = []
    for side in ("right", "left"):
        opposite = "left" if side == "right" else "right"
        anchor = None
        for end in events[side]["down"]:
            if anchor is None:
                anchor = end
                continue
            duration = (end - anchor) * frame_time
            if duration < MIN_CYCLE_SECONDS:
                _candidate_debug(side, anchor, end, frame_time, start_time, "rejected", "too_short")
                # Keep the anchor: a spurious burst must not erase the next cycle.
                continue
            if duration > MAX_CYCLE_SECONDS:
                _candidate_debug(side, anchor, end, frame_time, start_time, "rejected", "too_long")
                anchor = end
                continue
            if any((last - first) * frame_time > MAX_OCCLUSION_SECONDS
                   for first, last in _finite_runs(~np.isin(states[side][anchor:end], (0, 2)))):
                _candidate_debug(side, anchor, end, frame_time, start_time, "rejected", "long_occlusion")
                anchor = end
                continue
            own = [(up, down) for up, down in events[side]["swings"]
                   if anchor <= up < down <= end]
            other = [(up, down) for up, down in events[opposite]["swings"]
                     if anchor <= up < down <= end]
            confidence = "high" if len(own) == 1 and len(other) == 1 else "medium" if own else "low"
            record = _cycle_record(anchor, end, side, confidence, frame_time, start_time)
            for foot in ("left", "right"):
                complete = own if foot == side else other
                section = states[foot][anchor:end]
                # Missing events do not justify inventing a support/swing duration.
                if complete and np.mean(np.isin(section, (0, 2))) >= 0.8:
                    swing = float(np.count_nonzero(section == 2) * frame_time)
                    record[foot + "_sw"] = swing
                    record[foot + "_st"] = duration - swing
            candidates.append(record)
            anchor = end
    records = _select_cycles(candidates)
    return _cycle_result(records, frame_time, start_time)


def _foot_events(values, side, frame_time, start_time):
    """Stance -> swing -> stance, with a short unknown-state bridge."""
    state, swing_start, unknown_start, observed = -1, None, None, -1
    events = {"up": [], "down": [], "swings": []}
    for index, value in enumerate(values):
        new_state = int(value) if np.isfinite(value) and value in (0, 2) else -1
        if new_state != observed:
            _debug("state_change", side=side, frame=index,
                   time=float(start_time + index * frame_time), previous=observed, state=new_state)
        observed = new_state
        if new_state == -1:
            if unknown_start is None:
                unknown_start = index
            if (index - unknown_start + 1) * frame_time > MAX_OCCLUSION_SECONDS:
                state, swing_start = -1, None
            continue
        if unknown_start is not None:
            if (index - unknown_start) * frame_time > MAX_OCCLUSION_SECONDS:
                state, swing_start = -1, None
            unknown_start = None
        if state == 0 and new_state == 2:
            swing_start = index
            events["up"].append(index)
            _debug("foot_event", side=side, event="swing_start", frame=index,
                   time=float(start_time + index * frame_time))
        elif state == 2 and new_state == 0:
            events["down"].append(index)
            if swing_start is not None:
                events["swings"].append((swing_start, index))
            _debug("foot_event", side=side, event="stance_start", frame=index,
                   time=float(start_time + index * frame_time), complete=swing_start is not None)
            swing_start = None
        state = new_state
    return events


def _cycle_record(begin, end, side, confidence, frame_time, start_time):
    return {"st": float(start_time + begin * frame_time),
            "ed": float(start_time + end * frame_time),
            "circle": float((end - begin) * frame_time),
            "left_st": float("nan"), "left_sw": float("nan"),
            "right_st": float("nan"), "right_sw": float("nan"),
            "cycle_confidence": confidence, "cycle_side": side,
            "cycle_source": "state_machine"}


def _candidate_debug(side, begin, end, frame_time, start_time, status, reason, **details):
    _debug("cycle_candidate", side=side, st=float(start_time + begin * frame_time),
           ed=float(start_time + end * frame_time), duration=float((end - begin) * frame_time),
           status=status, reason=reason, **details)


def _select_cycles(candidates):
    # Filter before selecting an anchor, so left-foot evidence can recover a
    # rejected right-foot interval. Do not count both feet as separate cycles.
    usable = []
    for record in candidates:
        peers = [r["circle"] for r in candidates
                 if r["cycle_side"] == record["cycle_side"]
                 and r["cycle_source"] == record["cycle_source"]
                 and abs(r["st"] - record["st"]) < 10.0]
        reason = None
        if not MIN_CYCLE_SECONDS <= record["circle"] <= MAX_CYCLE_SECONDS:
            reason = "duration_limit"
        elif len(peers) >= 5:
            median = float(np.median(peers))
            mad = float(np.median(np.abs(np.asarray(peers) - median)))
            tolerance = max(3.5 * 1.4826 * mad, median * 0.55)
            if abs(record["circle"] - median) > tolerance:
                reason = "duration_outlier"
        if reason:
            _debug("cycle_candidate", side=record["cycle_side"], st=record["st"], ed=record["ed"],
                   duration=record["circle"], status="rejected", reason=reason)
        else:
            usable.append(record)
    rank = {"high": 0, "medium": 1, "low": 2}
    chosen = []
    for record in sorted(usable, key=lambda r: (r["cycle_source"] != "state_machine",
                                               r["cycle_side"] != "right",
                                               rank[r["cycle_confidence"]], r["st"])):
        overlap = any(min(record["ed"], r["ed"]) - max(record["st"], r["st"])
                      > 1e-6 for r in chosen)
        _debug("cycle_candidate", side=record["cycle_side"], st=record["st"], ed=record["ed"],
               duration=record["circle"], confidence=record["cycle_confidence"],
               source=record["cycle_source"], status="rejected" if overlap else "accepted",
               reason="overlapping_cycle" if overlap else "supported")
        if not overlap:
            chosen.append(record)
    return sorted(chosen, key=lambda r: r["st"])


def _cycle_result(records, frame_time, start_time):
    if not records:
        return False, start_time, False
    # Preserve the sample immediately before the last closing edge, so the
    # next legacy caller can detect that edge without repeating a full cycle.
    sp = max(0, int(round((max(r["ed"] for r in records) - start_time) / frame_time)) - 1)
    return sp, start_time + sp * frame_time, records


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
    states = np.full(len(heel), -1, dtype=int)
    valid = np.isfinite(heel) | np.isfinite(toe)
    for begin, end in _finite_runs(valid):
        if end - begin < 8:
            continue
        # One usable marker is sufficient; never compress missing frame times.
        binaries = []
        for signal in (heel, toe):
            binary = np.zeros(end - begin, dtype=int)
            for first, last in _finite_runs(np.isfinite(signal[begin:end])):
                if last - first >= 8:
                    acceleration = calculateAccelerationList(signal[begin + first:begin + last], sampling_rate)
                    binary[first:last] = adaptive_binary(lowpass_or_smooth(acceleration, sampling_rate))
            binaries.append(binary)
        raw = np.where(binaries[0] + binaries[1] > 0, 2, 0)
        # Merge fragmented bursts before removing isolated spikes.
        for first, last in _finite_runs(raw == 0):
            if first > 0 and last < len(raw) and (last - first) / sampling_rate <= 0.12:
                raw[first:last] = 2
                _debug("state_repair", side=side, begin=int(begin + first), end=int(begin + last), reason="bridge_fragment")
        for first, last in _finite_runs(raw == 2):
            if last - first < max(3, int(sampling_rate * 0.08)):
                raw[first:last] = 0
                _debug("state_repair", side=side, begin=int(begin + first), end=int(begin + last), reason="isolated_spike")
        states[begin:end] = raw
    # Absolute acceleration can have two bursts per physical oscillation.
    # Use a strongly repeated HEIGHT period to suppress such fragments; do not
    # guess cadence when the position signal does not support one.
    position = np.where(np.isfinite(heel) & np.isfinite(toe), (heel + toe) / 2,
                        np.where(np.isfinite(heel), heel, toe))
    for begin, end in _finite_runs(np.isfinite(position)):
        period = _height_period(position[begin:end], sampling_rate)
        if period is None:
            continue
        minimum = max(MIN_CYCLE_SECONDS, period * 0.65)
        _debug("cadence_support", side=side, begin=int(begin), end=int(end),
               period_seconds=period, minimum_seconds=minimum)
        # Preserve the first anchor, removing only the short burst which would
        # split a supported cycle. The next real closing event can still pair.
        up = anchor = None
        for index in range(begin + 1, end):
            if states[index - 1] == 0 and states[index] == 2:
                up = index
            elif states[index - 1] == 2 and states[index] == 0:
                if anchor is not None and (index - anchor) / sampling_rate < minimum and up is not None:
                    states[up:index] = 0
                    _debug("state_repair", side=side, begin=int(up), end=int(index),
                           reason="cadence_fragment", period_seconds=period)
                else:
                    anchor = index
                up = None
            elif states[index] == -1:
                anchor = up = None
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
    lags = np.arange(max(2, int(sampling_rate * MIN_CYCLE_SECONDS)),
                     min(int(sampling_rate * MAX_CYCLE_SECONDS), len(values) // 3) + 1)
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


def _trend_cycles(heel, toe, side, sampling_rate, start_time):
    """Conservative fallback: repeated height minima with local periodic support.

    No time intervals are manufactured from cadence alone. Both boundaries
    must be observed extrema, and no phase durations are inferred here.
    """
    signal = np.where(np.isfinite(heel) & np.isfinite(toe), (heel + toe) / 2,
                      np.where(np.isfinite(heel), heel, toe))
    candidates = []
    for begin, end in _finite_runs(np.isfinite(signal)):
        if end - begin < sampling_rate * 3:
            continue
        values = signal[begin:end]
        window = min(len(values) // 2 * 2 - 1, max(5, int(sampling_rate * 0.2) // 2 * 2 + 1))
        smooth = savgol_filter(values, window, 2)
        trend_window = min(len(values) // 2 * 2 - 1, int(sampling_rate * 3) // 2 * 2 + 1)
        detrended = smooth - savgol_filter(smooth, trend_window, 2)
        scale = float(np.percentile(detrended, 90) - np.percentile(detrended, 10))
        noise = float(np.median(np.abs(np.diff(values))))
        if scale <= max(1e-6, noise * 3):
            continue
        peaks, _ = find_peaks(-detrended, distance=max(1, int(sampling_rate * MIN_CYCLE_SECONDS)),
                             prominence=max(scale * 0.3, noise * 3))
        for first, last in zip(peaks[:-1], peaks[1:]):
            duration = (last - first) / sampling_rate
            local = detrended[max(0, first - int(sampling_rate * 2)):min(len(values), last + int(sampling_rate * 2))]
            lag = last - first
            correlation = 0.0
            if len(local) > lag * 2 and np.std(local[:-lag]) > 1e-6 and np.std(local[lag:]) > 1e-6:
                correlation = float(np.corrcoef(local[:-lag], local[lag:])[0, 1])
            if not MIN_CYCLE_SECONDS <= duration <= MAX_CYCLE_SECONDS or not np.isfinite(correlation) or correlation < 0.35:
                _candidate_debug(side, int(begin + first), int(begin + last), 1 / sampling_rate,
                                 start_time, "rejected", "weak_trend", correlation=correlation if np.isfinite(correlation) else None)
                continue
            record = _cycle_record(int(begin + first), int(begin + last), side, "low", 1 / sampling_rate, start_time)
            record["cycle_source"] = "height_trend"
            candidates.append(record)
            _debug("foot_event", side=side, event="height_trend", frame=int(begin + last),
                   time=record["ed"], correlation=correlation)
    return candidates


def realtime_analysis(left_heel_y, right_heel_y, left_foot_y, right_foot_y, sampling_rate, start_time):
    """Same four Y inputs and legacy return shape; tolerate missing markers."""
    if not np.isfinite(sampling_rate) or sampling_rate <= 0:
        raise ValueError("sampling_rate must be finite and positive")
    inputs = (left_heel_y, right_heel_y, left_foot_y, right_foot_y)
    if len({len(values) for values in inputs}) != 1:
        raise ValueError("all four signals must have the same frame count")
    if len(left_heel_y) < 8:
        return False, start_time, False
    lh, rh, lt, rt = [_prepare_signal(values, sampling_rate) for values in inputs]
    left = _foot_states(lh, lt, sampling_rate, "left")
    right = _foot_states(rh, rt, sampling_rate, "right")
    _, _, records = get_gait_cycle(right, left, 1 / sampling_rate, start_time)
    candidates = list(records or [])
    candidates.extend(_trend_cycles(lh, lt, "left", sampling_rate, start_time))
    candidates.extend(_trend_cycles(rh, rt, "right", sampling_rate, start_time))
    records = _select_cycles(candidates)
    return _cycle_result(records, 1 / sampling_rate, start_time)
