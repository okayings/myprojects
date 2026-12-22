"""Analyze a recorded gait video without the Qt timer or wall-clock timestamps."""

import argparse
import csv
import math
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np

import parameter_get


LANDMARK_NAMES = (
    "left_ankle",
    "left_heel",
    "left_toe",
    "right_ankle",
    "right_heel",
    "right_toe",
)

FRAME_FIELDS = ["frame_id", "timestamp", "pose_detected"]
FRAME_FIELDS += [f"{name}_{axis}" for name in LANDMARK_NAMES for axis in "xyz"]
FRAME_FIELDS += ["left_stance", "right_stance", "gait_phase"]

CYCLE_FIELDS = [
    "cycle_id",
    "start_time",
    "end_time",
    "left_stance_duration",
    "right_stance_duration",
    "left_swing_duration",
    "right_swing_duration",
    "gait_cycle_duration",
]


def selected_landmark_indices():
    """Use MediaPipe's names for the same six indices as UI.py: 27-32."""
    pose_landmark = mp.solutions.pose.PoseLandmark
    return {
        "left_ankle": pose_landmark.LEFT_ANKLE.value,
        "left_heel": pose_landmark.LEFT_HEEL.value,
        "left_toe": pose_landmark.LEFT_FOOT_INDEX.value,
        "right_ankle": pose_landmark.RIGHT_ANKLE.value,
        "right_heel": pose_landmark.RIGHT_HEEL.value,
        "right_toe": pose_landmark.RIGHT_FOOT_INDEX.value,
    }


def read_video(video_path, flip):
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        capture.release()
        raise ValueError(f"Cannot open video: {video_path}")

    try:
        video_fps = float(capture.get(cv2.CAP_PROP_FPS))
        if not math.isfinite(video_fps) or video_fps <= 0:
            raise ValueError("Video FPS is missing or invalid; frame_index / FPS would be unreliable")

        width = int(capture.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT))
        total_frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        print(f"Video: {video_path}")
        print(f"resolution: {width}x{height}")
        print(f"fps: {video_fps:.6f}")
        print(f"frames: {total_frames} (container metadata)")

        indices = selected_landmark_indices()
        rows = []
        with mp.solutions.pose.Pose(
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
            model_complexity=1,
        ) as pose:
            frame_index = 0
            while True:
                ok, bgr_frame = capture.read()
                if not ok:
                    break

                if flip:  # Match the existing UI.py:960 preprocessing.
                    bgr_frame = cv2.flip(bgr_frame, 1)
                rgb_frame = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
                result = pose.process(rgb_frame)

                row = {
                    "frame_id": frame_index,
                    "timestamp": frame_index / video_fps,
                    "pose_detected": 0,
                    "left_stance": "",
                    "right_stance": "",
                    "gait_phase": "unknown",
                    "_signals": None,
                }
                if result.pose_landmarks is not None:
                    landmarks = result.pose_landmarks.landmark
                    if len(landmarks) == 33:
                        row["pose_detected"] = 1
                        for name, index in indices.items():
                            landmark = landmarks[index]
                            for axis in "xyz":
                                value = float(getattr(landmark, axis))
                                row[f"{name}_{axis}"] = value if math.isfinite(value) else ""

                        # The original gait function consumes heel/toe vertical positions.
                        # Pixel y is an affine equivalent of UI's fixed-depth Y only when
                        # depth is constant and body-constraint corrections are absent.
                        frame_height, frame_width = rgb_frame.shape[:2]
                        pixels = {}
                        for name in ("left_heel", "right_heel", "left_toe", "right_toe"):
                            landmark = landmarks[indices[name]]
                            pixels[name] = parameter_get.pixel_coordinates(
                                landmark.x, landmark.y, frame_width, frame_height
                            )
                        if all(pixel is not None for pixel in pixels.values()):
                            row["_signals"] = (
                                pixels["left_heel"][1],
                                pixels["right_heel"][1],
                                pixels["left_toe"][1],
                                pixels["right_toe"][1],
                            )

                rows.append(row)
                frame_index += 1

        if total_frames > 0 and len(rows) != total_frames:
            print(f"warning: decoded {len(rows)} frames, metadata reported {total_frames}")
        return rows, video_fps
    finally:
        capture.release()


def phase_states(heel_y, toe_y, video_fps):
    """Reproduce the per-foot 0/2 state construction in realtime_analysis()."""
    heel_acc = parameter_get.calculateAccelerationList(heel_y, video_fps)
    toe_acc = parameter_get.calculateAccelerationList(toe_y, video_fps)
    heel_filtered = parameter_get.lowpass_or_smooth(heel_acc, video_fps)
    toe_filtered = parameter_get.lowpass_or_smooth(toe_acc, video_fps)
    heel_binary = parameter_get.adaptive_binary(heel_filtered)
    toe_binary = parameter_get.adaptive_binary(toe_filtered)
    states = parameter_get.repair_y_hf(heel_binary + toe_binary, 10)
    states = np.where(states == 1, 2, states)
    min_length = max(3, int(video_fps * 0.08))
    return parameter_get.remove_short_ones(states, min_length=min_length)


def set_phase(row, left_state, right_state):
    # In parameter_get.get_gait_cycle(), state 2 spans swing and state 0
    # spans stance. These are video-algorithm labels, not measured contact.
    left_stance = int(left_state == 0)
    right_stance = int(right_state == 0)
    row["left_stance"] = left_stance
    row["right_stance"] = right_stance
    if left_stance and right_stance:
        row["gait_phase"] = "double_stance"
    elif left_stance:
        row["gait_phase"] = "left_stance_right_swing"
    elif right_stance:
        row["gait_phase"] = "right_stance_left_swing"
    else:
        row["gait_phase"] = "double_swing"


def analyze_run(run, video_fps, cycles):
    # The live UI waits for this many samples before calling the gait function.
    min_samples = max(60, int(video_fps * 2.5))
    if len(run) < min_samples:
        return

    left_heel, right_heel, left_toe, right_toe = zip(
        *(row["_signals"] for row in run)
    )
    left_states = phase_states(left_heel, left_toe, video_fps)
    right_states = phase_states(right_heel, right_toe, video_fps)
    if len(left_states) != len(run) or len(right_states) != len(run):
        raise ValueError("Gait state length differs from the video frame count")
    for row, left_state, right_state in zip(run, left_states, right_states):
        set_phase(row, left_state, right_state)

    # Use the unchanged original function for cycle boundaries and durations.
    _, _, records = parameter_get.realtime_analysis(
        left_heel,
        right_heel,
        left_toe,
        right_toe,
        video_fps,
        run[0]["timestamp"],
    )
    for record in records or []:
        duration = float(record["circle"])
        left_stance = float(record["left_st"])
        right_stance = float(record["right_st"])
        left_swing = float(record["left_sw"])
        right_swing = float(record["right_sw"])
        values = (duration, left_stance, right_stance, left_swing, right_swing)
        if not all(math.isfinite(value) for value in values) or not all(
            0 <= value <= duration for value in values[1:]
        ) or duration <= 0:
            print(f"warning: skipped invalid gait cycle near {record.get('st')}")
            continue
        cycles.append({
            "cycle_id": len(cycles) + 1,
            "start_time": record["st"],
            "end_time": record["ed"],
            "left_stance_duration": left_stance,
            "right_stance_duration": right_stance,
            "left_swing_duration": left_swing,
            "right_swing_duration": right_swing,
            "gait_cycle_duration": duration,
        })


def analyze_gait(rows, video_fps):
    cycles = []
    run_start = None
    for index in range(len(rows) + 1):
        valid = index < len(rows) and rows[index]["_signals"] is not None
        if valid and run_start is None:
            run_start = index
        elif not valid and run_start is not None:
            analyze_run(rows[run_start:index], video_fps, cycles)
            run_start = None
    return cycles


def write_csv(path, fieldnames, records):
    with path.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow({field: record.get(field, "") for field in fieldnames})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video", required=True, type=Path, help="Recorded video file")
    parser.add_argument("--output-dir", type=Path, default=Path.cwd(), help="CSV output directory")
    parser.add_argument("--no-flip", action="store_true", help="Do not mirror frames (UI mirrors by default)")
    parser.add_argument("--overwrite", action="store_true", help="Replace existing output CSV files")
    args = parser.parse_args()

    if not args.video.is_file():
        parser.error(f"Video file does not exist: {args.video}")
    frame_path = args.output_dir / "offline_frame_result.csv"
    cycle_path = args.output_dir / "offline_cycle_result.csv"
    if not args.overwrite and (frame_path.exists() or cycle_path.exists()):
        parser.error("Output CSV exists; choose another --output-dir or pass --overwrite")

    try:
        rows, video_fps = read_video(args.video, flip=not args.no_flip)
        if not rows:
            raise ValueError("The video contained no decodable frames")
        cycles = analyze_gait(rows, video_fps)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        write_csv(frame_path, FRAME_FIELDS, rows)
        write_csv(cycle_path, CYCLE_FIELDS, cycles)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"error: {exc}\n")

    pose_count = sum(row["pose_detected"] for row in rows)
    phase_count = sum(row["left_stance"] != "" for row in rows)
    print(f"decoded frames: {len(rows)}; pose frames: {pose_count}; phase frames: {phase_count}")
    print(f"complete cycles: {len(cycles)}")
    print(f"frame CSV: {frame_path.resolve()}")
    print(f"cycle CSV: {cycle_path.resolve()}")


if __name__ == "__main__":
    main()
