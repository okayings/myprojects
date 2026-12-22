"""Body dimensions from reviewed image geometry, independent of gait timing.

These are monocular surface-based estimates, not measured joint centres.
Thresholds below are configurable acquisition checks, not clinical limits.
"""
import numpy as np

MIN_VISIBILITY = 0.80
MIN_FRONTAL_SHOULDER_SPAN = 0.60
MIN_FRONTAL_HIP_SPAN = 0.18
MIN_VALID_SAMPLES = 8
TARGET_FRONTAL_FRAMES = 20
MAX_CAPTURE_SECONDS = 15.0
MAX_RELATIVE_DISPERSION = 0.10

BONES = {
    "shoulder_width": (11, 12), "hip_width": (23, 24),
    "left_thigh": (23, 25), "right_thigh": (24, 26),
    "left_shank": (25, 27), "right_shank": (26, 28),
    "left_upper_arm": (11, 13), "right_upper_arm": (12, 14),
    "left_forearm": (13, 15), "right_forearm": (14, 16),
    "left_foot": (29, 31), "right_foot": (30, 32),
}
FIELDS = ("height", "hip_z", "trunk_length", *BONES)


def positive(value):
    return isinstance(value, (int, float, np.number)) and np.isfinite(value) and value > 0


def frontal_pose(landmarks, width, height):
    if landmarks is None or len(landmarks) != 33 or min(width, height) <= 0:
        return False, "未找到完整人体", None
    core = [landmarks[i] for i in (11, 12, 23, 24)]
    if any(not np.isfinite([p.x, p.y, p.visibility]).all()
           or p.visibility < MIN_VISIBILITY or not (0 <= p.x < 1 and 0 <= p.y < 1)
           for p in core):
        return False, "肩髋被遮挡，请调整站位", None
    xy = np.asarray([(p.x * width / height, p.y) for p in core])
    torso = float(np.linalg.norm((xy[0] + xy[1] - xy[2] - xy[3]) / 2))
    if torso < 0.025:
        return False, "人体过小或姿态不适合测量", None
    shoulder_span = abs(xy[0, 0] - xy[1, 0]) / torso
    hip_span = abs(xy[2, 0] - xy[3, 0]) / torso
    if shoulder_span < MIN_FRONTAL_SHOULDER_SPAN or hip_span < MIN_FRONTAL_HIP_SPAN:
        return False, "当前偏侧面，请正对镜头测量；步态训练仍用侧面", torso
    return True, "正在采集正面人体尺寸", torso


def consistent_joint_points(landmarks, output, width, height):
    """Use MoGe's own normalized intrinsics with its masked metric depth.

    A small valid-depth median suppresses isolated pixels. It cannot recover
    an occluded joint or convert a visible surface into an anatomical centre.
    """
    xyz = np.full((33, 3), np.nan, dtype=float)
    intrinsics = np.asarray(output.get("intrinsics"), dtype=float)
    if (intrinsics.shape != (3, 3) or not np.isfinite(intrinsics).all()
            or min(intrinsics[0, 0], intrinsics[1, 1]) <= 0
            or not np.allclose(intrinsics[2], [0, 0, 1])
            or abs(np.linalg.det(intrinsics)) < 1e-9):
        return xyz, None
    depth = output.get("depth")
    if depth is None and output.get("points") is not None:
        depth = np.asarray(output["points"])[..., 2]
    depth = np.asarray(depth, dtype=float)
    if depth.shape != (height, width):
        return xyz, None
    mask = np.asarray(output.get("mask", np.ones_like(depth, dtype=bool)), dtype=bool)
    if mask.shape != depth.shape:
        return xyz, None
    inverse = np.linalg.inv(intrinsics)
    for index, point in enumerate(landmarks):
        if (not np.isfinite([point.x, point.y, point.visibility]).all()
                or point.visibility < MIN_VISIBILITY
                or not (0 <= point.x < 1 and 0 <= point.y < 1)):
            continue
        x, y = int(point.x * width), int(point.y * height)
        # Do not borrow a neighbour to replace an invalid centre/background.
        if not mask[y, x] or not positive(depth[y, x]):
            continue
        region = depth[max(0, y - 2):y + 3, max(0, x - 2):x + 3]
        valid = mask[max(0, y - 2):y + 3, max(0, x - 2):x + 3]
        values = region[valid & np.isfinite(region) & (region > 0)]
        if len(values) < 3:
            continue
        median = float(np.median(values))
        if np.median(abs(values - median)) / median > 0.05:
            continue
        # MoGe's point map uses pixel-centre normalized UVs.
        ray = inverse @ [(x + 0.5) / width, (y + 0.5) / height, 1.0]
        xyz[index] = ray / ray[2] * median * 1000.0
    return xyz, intrinsics.copy()


def robust_dimension(values):
    values = np.asarray(values, dtype=float)
    values = values[np.isfinite(values) & (values > 0)]
    if len(values) < MIN_VALID_SAMPLES:
        return None, {"samples": len(values), "reason": "有效样本不足"}
    centre = float(np.median(values))
    mad = float(np.median(abs(values - centre)))
    keep = abs(values - centre) <= max(3 * 1.4826 * mad, centre * 0.05)
    values = values[keep]
    spread = 1.4826 * mad / centre
    if len(values) < MIN_VALID_SAMPLES or spread > MAX_RELATIVE_DISPERSION:
        return None, {"samples": len(values), "dispersion": spread, "reason": "跨帧尺寸不稳定"}
    return float(np.median(values)), {"samples": len(values), "dispersion": spread,
                                     "reason": "自动估计，需核对"}


class BodyCalibration:
    def __init__(self, allow_side=False):
        self.allow_side = allow_side
        self.attempts = 0
        self.frontal_frames = 0
        self.side_frames = 0
        self.samples = {key: [] for key in FIELDS}
        self.side_samples = {key: [] for key in FIELDS}
        self.intrinsics = []
        self.side_intrinsics = []
        self.last_message = "请正对镜头，完整露出肩、髋及四肢"
        self.image_size = None

    @property
    def valid_frames(self):
        return self.frontal_frames + self.side_frames

    def observe(self, landmarks, output, width, height):
        self.attempts += 1
        frontal, self.last_message, torso = frontal_pose(landmarks, width, height)
        side = not frontal and torso is not None
        if not frontal and not (side and self.allow_side):
            return False
        if side:
            self.last_message = "当前人体测量为侧面，数据不准确，请转到正面测量。"
        xyz, intrinsics = consistent_joint_points(landmarks, output, width, height)
        if intrinsics is None:
            self.last_message = "深度或相机参数无效，未录入尺寸"
            return False
        if frontal:
            self.frontal_frames += 1
        else:
            self.side_frames += 1
        self.image_size = (width, height)
        (self.intrinsics if frontal else self.side_intrinsics).append(intrinsics)
        samples = self.samples if frontal else self.side_samples
        for key, (a, b) in BONES.items():
            if not np.isfinite(xyz[[a, b]]).all():
                continue
            pa, pb = landmarks[a], landmarks[b]
            projected = np.hypot((pa.x - pb.x) * width / height, pa.y - pb.y)
            if projected < torso * 0.08:
                continue  # Highly foreshortened segment: ask for manual input.
            value = float(np.linalg.norm(xyz[a] - xyz[b]))
            if 10 < value < 1500:
                samples[key].append(value)
        if np.isfinite(xyz[[11, 12, 23, 24]]).all():
            shoulder = (xyz[11] + xyz[12]) / 2
            hip = (xyz[23] + xyz[24]) / 2
            samples["hip_z"].append(float(hip[2]))
            samples["trunk_length"].append(float(np.linalg.norm(shoulder - hip)))
        # Height has no observed head vertex in this landmark topology.
        # Keep it as an explicitly entered measurement, never a nose multiplier.
        return True

    def snapshot(self):
        # Keep frontal and side samples apart; turning must not mix dimensions.
        use_side = self.frontal_frames < MIN_VALID_SAMPLES and self.side_frames > 0
        view = "side" if use_side else "frontal" if self.frontal_frames else "unknown"
        samples = self.side_samples if use_side else self.samples
        intrinsic_samples = self.side_intrinsics if use_side else self.intrinsics
        params, details = {}, {}
        for key, values in samples.items():
            params[key], details[key] = robust_dimension(values)
            details[key]["view"] = view
            if use_side and params[key] is not None:
                details[key]["reason"] = "侧面估计不准确，请转到正面测量"
        details["height"]["reason"] = "身高请人工填写"
        normalized = None
        if len(intrinsic_samples) >= MIN_VALID_SAMPLES:
            matrices = np.asarray(intrinsic_samples)
            median = np.median(matrices, axis=0)
            focal = matrices[:, (0, 1), (0, 1)]
            if np.max(np.median(abs(focal - np.median(focal, axis=0)), axis=0)
                      / np.median(focal, axis=0)) <= 0.15:
                normalized = median.tolist()
        return {"parameters_mm": params, "details": details,
                "frontal_frames": self.frontal_frames, "side_frames": self.side_frames,
                "valid_frames": self.valid_frames, "view": view, "attempts": self.attempts,
                "normalized_intrinsics": normalized, "image_size": self.image_size,
                "message": self.last_message, "source": f"moge_{view}_estimate",
                "side_measurement_enabled": self.allow_side,
                "acquisition_thresholds": {"min_visibility": MIN_VISIBILITY,
                    "min_frontal_shoulder_span": MIN_FRONTAL_SHOULDER_SPAN,
                    "min_frontal_hip_span": MIN_FRONTAL_HIP_SPAN,
                    "min_valid_samples": MIN_VALID_SAMPLES,
                    "target_frontal_frames": TARGET_FRONTAL_FRAMES,
                    "max_capture_seconds": MAX_CAPTURE_SECONDS,
                    "max_relative_dispersion": MAX_RELATIVE_DISPERSION}}
