import sys
import time
import importlib.util
import json
import math
import shutil
import subprocess
import threading
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np
import torch
from PyQt5.QtCore import QLineF, QLocale, QPointF, QRect, QRectF, QThread, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStatusBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

# A dot in parameter3.0.py prevents a normal Python import. Keep the old local
# name for existing call sites, but load ONLY the upgraded copy.
_parameter_spec = importlib.util.spec_from_file_location(
    "stride_parameter_v3", Path(__file__).with_name("parameter3.0.py")
)
parameter_get = importlib.util.module_from_spec(_parameter_spec)
_parameter_spec.loader.exec_module(parameter_get)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAVE_DIR = PROJECT_ROOT / "save"
UI_FONT_FAMILY = "Microsoft YaHei UI"
UI_FONT_SIZE = 18
SUPPORT_REFERENCE_MIN_CYCLES = 5
SUPPORT_REFERENCE_TOLERANCE = 0.10

# Presentation categories only. The detector's grades and scores stay intact.
DUPLICATE_EXCLUSIONS = frozenset({"duplicate_cycle", "overlapping_alternate_anchor",
                                  "overlap_with_finalized_cycle"})
CYCLE_COUNT_LABELS = {"EXCLUDED_DUPLICATE": "重复候选排除（不重复计数）",
                      "EXCLUDED_AUDIT": "其他审计排除",
                      "VALID": "保留合法周期", "CANDIDATE": "待复核候选",
                      "REJECT": "质量拒绝", "UNKNOWN": "尚无质量等级"}


def cycle_count_status(record):
    exclusion = record.get("audit_exclusion")
    if exclusion:
        return "EXCLUDED_DUPLICATE" if exclusion in DUPLICATE_EXCLUSIONS else "EXCLUDED_AUDIT"
    quality = record.get("cycle_confidence", record.get("confidence"))
    return quality if quality in ("VALID", "CANDIDATE", "REJECT") else "UNKNOWN"


def cycle_review_notes(record):
    """Expose incomplete evidence without changing the scoring policy."""
    notes = []
    duration = record.get("circle", record.get("duration"))
    if duration is not None and np.isfinite(duration):
        if not parameter_get.MIN_CYCLE_SECONDS <= duration <= parameter_get.MAX_CYCLE_SECONDS:
            notes.append(f"周期时长超出配置范围{parameter_get.MIN_CYCLE_SECONDS:g}～{parameter_get.MAX_CYCLE_SECONDS:g}s")
    for side, label in (("left", "左"), ("right", "右")):
        phase = (record.get("foot_phases") or {}).get(side) or {}
        start, end, seconds = (phase.get(key) for key in ("initial_contact", "toe_off", "stance_seconds"))
        if not all(value is not None and np.isfinite(value) for value in (start, end, seconds)):
            notes.append(label + "足缺少完整支撑事件")
        elif seconds <= 0 or not np.isclose(end - start, seconds, rtol=0, atol=1e-6):
            notes.append(label + "足支撑时间与事件边界不一致")
    return notes


def make_ui_font(weight=QFont.Normal):
    font = QFont(UI_FONT_FAMILY)
    font.setPixelSize(UI_FONT_SIZE)
    font.setWeight(weight)
    return font


def compare_support_time(duration, reference):
    if duration < reference * (1 - SUPPORT_REFERENCE_TOLERANCE):
        return -1
    if duration > reference * (1 + SUPPORT_REFERENCE_TOLERANCE):
        return 1
    return 0


class PoseIndex:
    NOSE = 0
    LEFT_SHOULDER = 11
    RIGHT_SHOULDER = 12
    LEFT_ELBOW = 13
    RIGHT_ELBOW = 14
    LEFT_WRIST = 15
    RIGHT_WRIST = 16
    LEFT_HIP = 23
    RIGHT_HIP = 24
    LEFT_KNEE = 25
    RIGHT_KNEE = 26
    LEFT_ANKLE = 27
    RIGHT_ANKLE = 28
    LEFT_HEEL = 29
    RIGHT_HEEL = 30
    LEFT_FOOT_INDEX = 31
    RIGHT_FOOT_INDEX = 32


BODY_FIELDS = [
    ("height", "身高", "cm"),
    ("hip_z", "髋关节距摄像头", "cm"),
    ("trunk_length", "躯干长", "cm"),
    ("shoulder_width", "肩宽", "cm"),
    ("hip_width", "髋宽", "cm"),
    ("left_thigh", "左大腿长", "cm"),
    ("right_thigh", "右大腿长", "cm"),
    ("left_shank", "左小腿长", "cm"),
    ("right_shank", "右小腿长", "cm"),
    ("left_upper_arm", "左上臂长", "cm"),
    ("right_upper_arm", "右上臂长", "cm"),
    ("left_forearm", "左前臂长", "cm"),
    ("right_forearm", "右前臂长", "cm"),
    ("left_foot", "左足长", "cm"),
    ("right_foot", "右足长", "cm"),
]


BONE_SEGMENTS = {
    "shoulder_width": (PoseIndex.LEFT_SHOULDER, PoseIndex.RIGHT_SHOULDER),
    "hip_width": (PoseIndex.LEFT_HIP, PoseIndex.RIGHT_HIP),
    "left_thigh": (PoseIndex.LEFT_HIP, PoseIndex.LEFT_KNEE),
    "right_thigh": (PoseIndex.RIGHT_HIP, PoseIndex.RIGHT_KNEE),
    "left_shank": (PoseIndex.LEFT_KNEE, PoseIndex.LEFT_ANKLE),
    "right_shank": (PoseIndex.RIGHT_KNEE, PoseIndex.RIGHT_ANKLE),
    "left_upper_arm": (PoseIndex.LEFT_SHOULDER, PoseIndex.LEFT_ELBOW),
    "right_upper_arm": (PoseIndex.RIGHT_SHOULDER, PoseIndex.RIGHT_ELBOW),
    "left_forearm": (PoseIndex.LEFT_ELBOW, PoseIndex.LEFT_WRIST),
    "right_forearm": (PoseIndex.RIGHT_ELBOW, PoseIndex.RIGHT_WRIST),
    "left_foot": (PoseIndex.LEFT_HEEL, PoseIndex.LEFT_FOOT_INDEX),
    "right_foot": (PoseIndex.RIGHT_HEEL, PoseIndex.RIGHT_FOOT_INDEX),
}


class BodySkeletonWidget(QWidget):
    parameter_clicked = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.params_cm = {key: None for key, _, _ in BODY_FIELDS}
        self.label_rects = {}
        self.setMinimumSize(700, 640)
        self.setCursor(Qt.PointingHandCursor)

    def set_body_params(self, params_cm):
        if self.params_cm == params_cm:
            return
        self.params_cm = params_cm.copy()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#ffffff"))
        self.label_rects = {}

        margin_y = max(18, int(self.height() * 0.04))
        side_margin = 18
        label_w = min(260, max(230, int(self.width() * 0.34)))
        left_label_x = side_margin
        right_label_x = self.width() - label_w - side_margin
        skeleton_left = left_label_x + label_w + 30
        skeleton_right = right_label_x - 30
        skeleton_w = max(120, skeleton_right - skeleton_left)
        canvas_h = self.height() - margin_y * 2

        def pt(x, y):
            return skeleton_left + x * skeleton_w, margin_y + y * canvas_h

        points = {
            "head": pt(0.50, 0.10),
            "neck": pt(0.50, 0.22),
            "left_shoulder": pt(0.32, 0.27),
            "right_shoulder": pt(0.68, 0.27),
            "left_elbow": pt(0.18, 0.43),
            "right_elbow": pt(0.82, 0.43),
            "left_wrist": pt(0.05, 0.59),
            "right_wrist": pt(0.95, 0.59),
            "mid_hip": pt(0.50, 0.52),
            "left_hip": pt(0.40, 0.54),
            "right_hip": pt(0.60, 0.54),
            "left_knee": pt(0.30, 0.74),
            "right_knee": pt(0.70, 0.74),
            "left_ankle": pt(0.21, 0.91),
            "right_ankle": pt(0.79, 0.91),
            "left_foot": pt(0.08, 0.94),
            "right_foot": pt(0.92, 0.94),
        }

        skeleton_pen = QPen(QColor("#263238"), 6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        guide_pen = QPen(QColor("#78909C"), 2, Qt.DashLine)
        text_pen = QPen(QColor("#1B5E20"))
        point_brush = QColor("#43A047")

        def line(a, b):
            painter.setPen(skeleton_pen)
            painter.drawLine(int(points[a][0]), int(points[a][1]), int(points[b][0]), int(points[b][1]))

        for a, b in [
            ("head", "neck"),
            ("left_shoulder", "right_shoulder"),
            ("neck", "mid_hip"),
            ("left_hip", "right_hip"),
            ("left_shoulder", "left_elbow"),
            ("left_elbow", "left_wrist"),
            ("right_shoulder", "right_elbow"),
            ("right_elbow", "right_wrist"),
            ("left_hip", "left_knee"),
            ("left_knee", "left_ankle"),
            ("right_hip", "right_knee"),
            ("right_knee", "right_ankle"),
            ("left_ankle", "left_foot"),
            ("right_ankle", "right_foot"),
        ]:
            line(a, b)

        painter.setPen(Qt.NoPen)
        painter.setBrush(point_brush)
        for x, y in points.values():
            painter.drawEllipse(int(x - 6), int(y - 6), 12, 12)

        def value_text(key):
            value = self.params_cm.get(key)
            if value is None:
                return "empty"
            return f"{value:.1f} cm"

        def label(text, source_key, anchor, side, row_y, draw_guide=True):
            x, y = points[anchor]
            display_text = f"{text}: {value_text(source_key)}"
            rect_x = left_label_x if side == "left" else right_label_x
            rect_y = int(margin_y + row_y * canvas_h)
            rect = QRect(rect_x, rect_y, label_w, 52)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#F7FBF8"))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QPen(QColor("#C8E6C9"), 1))
            painter.drawRoundedRect(rect, 4, 4)

            target_x = rect.right() if side == "left" else rect.left()
            target_y = rect.center().y()
            if draw_guide:
                painter.setPen(guide_pen)
                painter.drawLine(int(x), int(y), int(target_x), int(target_y))
            painter.setPen(text_pen)
            painter.drawText(rect.adjusted(8, 0, -8, 0), Qt.AlignVCenter | Qt.AlignLeft, display_text)
            self.label_rects[source_key] = rect

        painter.setFont(make_ui_font(QFont.Bold))
        left_labels = [
            ("身高", "height", "head", 0.08),
            ("肩宽", "shoulder_width", "left_shoulder", 0.18),
            ("左上臂", "left_upper_arm", "left_elbow", 0.40),
            ("左前臂", "left_forearm", "left_wrist", 0.50),
            ("躯干长", "trunk_length", "mid_hip", 0.60),
            ("左大腿", "left_thigh", "left_knee", 0.70),
            ("左小腿", "left_shank", "left_ankle", 0.80),
            ("左足长", "left_foot", "left_foot", 0.90),
        ]
        right_labels = [
            ("髋距摄像头", "hip_z", "right_hip", 0.08),
            ("右上臂", "right_upper_arm", "right_elbow", 0.40),
            ("右前臂", "right_forearm", "right_wrist", 0.50),
            ("髋宽", "hip_width", "right_hip", 0.60),
            ("右大腿", "right_thigh", "right_knee", 0.70),
            ("右小腿", "right_shank", "right_ankle", 0.80),
            ("右足长", "right_foot", "right_foot", 0.90),
        ]
        for text, key, anchor, row_y in left_labels:
            label(text, key, anchor, "left", row_y)
        for text, key, anchor, row_y in right_labels:
            label(text, key, anchor, "right", row_y, draw_guide=(key != "hip_z"))

    def mousePressEvent(self, event):
        for key, rect in self.label_rects.items():
            if rect.contains(event.pos()):
                self.parameter_clicked.emit(key)
                return
        super().mousePressEvent(event)


class CollapsiblePanel(QGroupBox):
    def __init__(self, title):
        super().__init__(title)
        self.expanded_height = 0
        self.toggle_button = QToolButton()
        self.toggle_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toggle_button.clicked.connect(lambda: self.set_expanded(not self.expanded))
        self.content = QWidget()
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 0, 0, 0)

        layout = QVBoxLayout(self)
        layout.addWidget(self.toggle_button, alignment=Qt.AlignRight)
        layout.addWidget(self.content, 1)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.set_expanded(True)

    @property
    def expanded(self):
        return not self.content.isHidden()

    def height_without_toggle(self):
        return self.sizeHint().height() - self.toggle_button.sizeHint().height() - self.layout().spacing()

    def set_expanded(self, expanded):
        self.content.setVisible(expanded)
        self.setMinimumHeight(self.expanded_height if expanded else 0)
        button_text = "折叠" if expanded else "展开"
        self.toggle_button.setText(button_text)
        self.toggle_button.setAccessibleName(f"{button_text}{self.title()}")
        self.toggle_button.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)


class PatientCue(QLabel):
    DISPLAY_MS = 3200
    SPEECH_REPEAT_SECONDS = 4.0
    ENCOURAGEMENT = "很好，请保持"

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignCenter)
        self.setTextFormat(Qt.PlainText)
        self.setAccessibleName("步态训练提示")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setStyleSheet(
            "QLabel { color: white; background-color: rgba(17, 28, 38, 235);"
            "border: 2px solid white; border-radius: 18px; padding: 20px 42px;"
            "font-size: 54px; font-weight: bold; }"
        )
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.speech = self._create_speech()
        self.last_spoken = ""
        self.last_spoken_at = 0.0
        self.hide()

    def _create_speech(self):
        try:
            from PyQt5.QtTextToSpeech import QTextToSpeech
        except ImportError:
            return None
        for engine in QTextToSpeech.availableEngines():
            speech = QTextToSpeech(engine, self)
            locales = [locale for locale in speech.availableLocales() if locale.language() == QLocale.Chinese]
            if locales:
                locale = next((locale for locale in locales if locale.name() == "zh_CN"), locales[0])
                speech.setLocale(locale)
                if speech.availableVoices() and speech.state() != QTextToSpeech.BackendError:
                    return speech
            speech.deleteLater()
        return None

    def show_for_cycle(self, pair, reference):
        if pair is None or reference is None:
            self.reset()
            return

        deviations = tuple(compare_support_time(duration, reference) for duration in pair)
        messages = []
        if deviations == (1, 1):
            messages.append("双脚请加快")
        elif deviations == (-1, -1):
            messages.append("双脚请放慢")
        else:
            for foot, deviation in zip(("左脚", "右脚"), deviations):
                if deviation > 0:
                    messages.append(f"{foot}请加快")
                elif deviation < 0:
                    messages.append(f"请放慢{foot}")

        if messages:
            self.setText("\n".join(messages))
            self.show()
            self.raise_()
            self.timer.start(self.DISPLAY_MS)
            spoken = "。".join(messages)
        else:
            self.clear_overlay()
            spoken = self.ENCOURAGEMENT

        now = time.monotonic()
        repeat_due = bool(messages) and now - self.last_spoken_at >= self.SPEECH_REPEAT_SECONDS
        if spoken == self.last_spoken and not repeat_due:
            return
        if self.speech is not None:
            self.speech.stop()
            self.speech.say(spoken)
        elif messages:
            QApplication.beep()
        self.last_spoken, self.last_spoken_at = spoken, now

    def clear_overlay(self):
        self.timer.stop()
        self.hide()
        self.clear()

    def reset(self):
        self.clear_overlay()
        if self.speech is not None and self.last_spoken:
            self.speech.stop()
        self.last_spoken = ""


class StanceFeedbackChart(QWidget):
    """Display the latest committed pair on a shared time axis."""
    PENDING_COLOR = "#D5E5F3"
    BAR_COLOR = "#A7DCAF"
    LOW_COLOR = "#F8E39A"
    HIGH_COLOR = "#F4B9BE"
    REFERENCE = "#23864D"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pair = self.reference = self.affected_side = None
        self.trial_mode = True
        self.setMinimumSize(300, 194)
        self.setAccessibleName("双侧支撑相时间")

    def bars(self):
        values = self.pair or (None, None)
        if self.affected_side is None:
            return (("左足", values[0]), ("右足", values[1]))
        affected = 0 if self.affected_side == "left" else 1
        names = ("左", "右")
        healthy = 1 - affected
        return ((f"健侧（{names[healthy]}）", values[healthy]),
                (f"患侧（{names[affected]}）", values[affected]))

    def set_feedback(self, pair, reference, affected_side, trial_mode=False):
        self.pair, self.reference, self.affected_side = pair, reference, affected_side
        self.trial_mode = trial_mode
        self.setAccessibleDescription("，".join(
            f"{name} {value:.2f} 秒" if value is not None else f"{name} 暂无测量"
            for name, value in self.bars()
        ))
        self.update()

    def plot_rect(self):
        return QRectF(58, 35, max(1, self.width() - 75), max(1, self.height() - 80))

    def axis_scale(self):
        if self.pair is None:
            return 0.25, 4
        peak = max(*self.pair, self.reference or 0.0)
        target = peak * 1.15
        rough_step = target / 4
        magnitude = 10 ** math.floor(math.log10(rough_step))
        step = next(magnitude * n for n in (1, 2, 2.5, 5, 10) if magnitude * n >= rough_step)
        return step, math.ceil(target / step)

    def bar_color(self, duration):
        if self.reference is None or self.trial_mode:
            return self.PENDING_COLOR
        deviation = compare_support_time(duration, self.reference)
        if deviation < 0:
            return self.LOW_COLOR
        if deviation > 0:
            return self.HIGH_COLOR
        return self.BAR_COLOR

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        plot = self.plot_rect()
        step, ticks = self.axis_scale()
        scale = step * ticks

        def y_for(seconds):
            return plot.bottom() - plot.height() * seconds / scale

        small_font = make_ui_font()
        small_font.setPixelSize(16)
        painter.setFont(small_font)
        painter.setPen(QColor("#56676C"))
        painter.drawText(QRectF(0, 6, plot.left() - 9, 20), Qt.AlignRight | Qt.AlignVCenter, "s")
        precision = max(2, math.ceil(-math.log10(step)))
        for index in range(ticks + 1):
            y = y_for(index * step)
            painter.setPen(QPen(QColor("#809094") if index == 0 else QColor("#E6ECEA"), 1))
            painter.drawLine(QLineF(plot.left(), y, plot.right(), y))
            painter.setPen(QColor("#56676C"))
            painter.drawText(QRectF(0, y - 11, plot.left() - 9, 22), Qt.AlignRight | Qt.AlignVCenter,
                             f"{index * step:.{precision}f}")
        painter.setPen(QPen(QColor("#809094"), 1))
        painter.drawLine(QLineF(plot.left(), plot.top(), plot.left(), plot.bottom()))

        bars = self.bars()
        reference_y = y_for(self.reference) if self.reference is not None else None
        bar_width = min(168.0, plot.width() * 0.30)
        centers = [plot.left() + plot.width() * fraction for fraction in (0.265, 0.735)]
        for x, (_, value) in zip(centers, bars):
            if value is not None:
                left = x - bar_width / 2
                top = y_for(value)
                painter.fillRect(QRectF(left, top, bar_width, plot.bottom() - top), QColor(self.bar_color(value)))

        if reference_y is not None:
            painter.setPen(QPen(QColor(self.REFERENCE), 3))
            painter.drawLine(QLineF(plot.left(), reference_y, plot.right(), reference_y))
        elif self.pair is None:
            painter.setFont(make_ui_font())
            painter.setPen(QColor("#56676C"))
            painter.drawText(plot, Qt.AlignCenter, "等待一次完整的双侧测量")

        value_font = make_ui_font(QFont.Bold)
        value_font.setPixelSize(28)
        caption_font = make_ui_font(QFont.Bold)
        caption_font.setPixelSize(22)
        painter.setPen(QColor("#263238"))
        for x, (label, value) in zip(centers, bars):
            width = plot.width() / 2
            left = x - width / 2
            if value is not None:
                painter.setFont(value_font)
                text_bottom = y_for(value) - 2
                if reference_y is not None and text_bottom - 34 <= reference_y <= text_bottom + 2:
                    text_bottom = reference_y - 3
                painter.drawText(QRectF(left, text_bottom - 34, width, 34),
                                 Qt.AlignCenter, f"{value:.2f} s")
            painter.setFont(caption_font)
            painter.drawText(QRectF(left, plot.bottom() + 4, width, 34), Qt.AlignCenter, label)


class LiveWalkingPose:
    """Measured foot targets for the drawing only; never generates gait events.

    Uses an independently implemented two-bone geometric IK solver. References:
    github.com/mradovic38/ik-proc-anim-2d (foot targets / smooth transitions),
    github.com/guillaumeblanc/ozz-animation (two-bone IK / reachable targets).
    No Unity/ozz code or animation assets are included.
    """
    THIGH = 54.0
    SHIN = 50.0
    HIP_HEIGHT = 108.0
    DEPTH_PROJECTION = 0.55
    SIDE_PROJECTION = 0.42  # Slight rear three-quarter view makes knee flexion visible.
    FLOOR_WINDOW_SECONDS = 4.0
    POSE_TIMEOUT_SECONDS = 0.5
    LIFT_GAIN = 150.0  # Avatar units per image-leg length, not physical cm.
    LIFT_ON = 0.024
    LIFT_OFF = 0.008

    def __init__(self):
        self.heading = None
        self.heading_evidence = 0.0
        self.feet = [dict(floor=deque(), seen=None, sample_at=None, scale=None, ground_y=None,
                          forward=None, velocity=0.0, swinging=False,
                          target=np.zeros(3), drawn=np.zeros(3)) for _ in range(2)]

    def observe(self, legs, measurements, captured_at, source_at=None):
        sample_at = captured_at if source_at is None else source_at
        has_foot_measurements = measurements is not None
        measurements = measurements or (None, None)
        directions = [foot["heading"] for foot in measurements if foot is not None]
        if directions:
            direction = float(np.mean(directions))
            if self.heading is None and abs(direction) > 0.02:
                self.heading = -1 if direction < 0 else 1
            # Hysteresis prevents a briefly swapped heel/toe from reversing a leg.
            self.heading_evidence = self.heading_evidence * 0.85 + direction * 0.15
            if abs(self.heading_evidence) > 0.12:
                self.heading = -1 if self.heading_evidence < 0 else 1
        for side, (leg, measurement) in enumerate(zip(legs or (None, None), measurements)):
            foot = self.feet[side]
            if leg is None or (has_foot_measurements and measurement is None):
                continue
            previous_at = foot["sample_at"]
            if previous_at is not None and sample_at <= previous_at:
                continue
            elapsed = sample_at - previous_at if previous_at is not None else 1 / 30
            if measurement is not None:
                if previous_at is not None and elapsed > self.POSE_TIMEOUT_SECONDS:
                    foot["floor"].clear()
                    foot["scale"] = None
                    foot["ground_y"] = foot["forward"] = None
                    foot["velocity"] = 0.0
                measure_weight = 1 - math.exp(-elapsed / 0.04)
                foot["ground_y"] = (measurement["ground_y"] if foot["ground_y"] is None else
                                     foot["ground_y"] + measure_weight * (measurement["ground_y"] - foot["ground_y"]))
                raw_forward = (self.heading or 1) * measurement["forward"]
                filtered_forward = (raw_forward if foot["forward"] is None else
                                    foot["forward"] + measure_weight * (raw_forward - foot["forward"]))
                velocity = (filtered_forward - foot["forward"]) / elapsed if foot["forward"] is not None else 0.0
                foot["velocity"] += (1 - math.exp(-elapsed / 0.08)) * (velocity - foot["velocity"])
                foot["forward"] = filtered_forward
                history = foot["floor"]
                history.append((sample_at, foot["ground_y"]))
                while history and history[0][0] < sample_at - self.FLOOR_WINDOW_SECONDS:
                    history.popleft()
                floor = float(np.quantile([value for _, value in history], 0.9))
                scale_weight = 1 - math.exp(-elapsed / 0.4)
                scale = measurement["leg_length"]
                foot["scale"] = scale if foot["scale"] is None else foot["scale"] + scale_weight * (scale - foot["scale"])
                clearance = max(0.0, (floor - foot["ground_y"]) / foot["scale"])
                if foot["swinging"]:
                    foot["swinging"] = clearance > self.LIFT_OFF and foot["velocity"] > -0.12
                else:
                    foot["swinging"] = clearance > self.LIFT_ON and (
                        foot["velocity"] > 0.06 or (clearance > 0.045 and abs(foot["velocity"]) < 0.06))
                lift = min(32.0, max(0.0, clearance - self.LIFT_OFF) * self.LIFT_GAIN) if foot["swinging"] else 0.0
                forward = float(np.clip(filtered_forward * 90, -38, 38))
                pitch = float(np.clip(measurement["pitch"], -0.65, 0.65))
            else:
                # Compatibility with old payloads: retain measured angles, not
                # a free-running, alternating walking animation.
                forward = float(np.clip(leg[2] * 0.9, -38, 38))
                lift = float(np.clip(104 - math.hypot(leg[2], leg[3]), 0, 32))
                pitch = 0.0
                foot["swinging"] = lift > 2
            target = np.array([forward, lift, pitch])
            if not np.all(np.isfinite(target)):
                continue
            # Ignore subpixel support-foot jitter, but retain real backward
            # travel on a treadmill instead of pretending it is a static floor.
            if not foot["swinging"] and abs(forward - foot["target"][0]) < 0.7:
                target[0] = foot["target"][0]
            foot["target"] = target
            foot["seen"] = captured_at
            foot["sample_at"] = sample_at

    def advance(self, elapsed, now):
        changed = False
        for foot in self.feet:
            stale = foot["seen"] is None or now - foot["seen"] > self.POSE_TIMEOUT_SECONDS
            target = np.zeros(3) if stale else foot["target"]
            # Hold through a brief occlusion; then settle gently, never snap.
            tau = 0.18 if stale else (0.035 if foot["swinging"] else 0.05)
            weight = 1 - math.exp(-max(0.0, min(elapsed, 0.15)) / tau)
            delta = weight * (target - foot["drawn"])
            foot["drawn"] += delta
            changed |= bool(np.max(np.abs(delta)) > 0.001)
        return changed

    def pelvis_height(self):
        # Lower the pelvis only enough for BOTH fixed-length legs to reach.
        # All shoes use this same ground reference, so the support foot stays
        # on the ground while the opposite knee bends and foot lifts.
        height = self.HIP_HEIGHT
        for foot in self.feet:
            forward, lift, pitch = foot["drawn"]
            roll = math.sin(pitch)
            ankle_height = 6 + lift + max(7 * roll, -10 * roll)
            reach = math.sqrt(max(1.0, (self.THIGH + self.SHIN - 0.5) ** 2 - 6 ** 2 - forward ** 2))
            height = min(height, reach + ankle_height)
        return height

    def joints(self, side):
        """3D (lateral, down, forward) joints with fixed segment lengths."""
        direction = -1 if side == 0 else 1
        forward, lift, pitch = self.feet[side]["drawn"]
        roll = math.sin(pitch)
        ankle_height = 6 + lift + max(7 * roll, -10 * roll)
        hip = np.array([direction * 18.0, 0.0, 0.0])
        ankle = np.array([direction * 24.0, self.pelvis_height() - ankle_height, forward])
        delta = ankle - hip
        distance = float(np.linalg.norm(delta))
        unit = delta / max(distance, 1e-8)
        distance = float(np.clip(distance, abs(self.THIGH - self.SHIN) + 1e-4,
                                 self.THIGH + self.SHIN - 1e-4))
        ankle = hip + unit * distance
        along = (self.THIGH ** 2 - self.SHIN ** 2 + distance ** 2) / (2 * distance)
        bend = np.array([0.0, 0.0, 1.0]) - unit[2] * unit
        bend /= max(float(np.linalg.norm(bend)), 1e-8)
        knee = hip + along * unit + math.sqrt(max(0.0, self.THIGH ** 2 - along ** 2)) * bend
        return hip, knee, ankle

    @classmethod
    def project(cls, point):
        return QPointF(float(point[0] + cls.SIDE_PROJECTION * point[2]),
                       float(point[1] - cls.DEPTH_PROJECTION * point[2]))


class MountainGame(QWidget):
    """Follow observed legs immediately and advance progress on confirmed strides."""
    STEPS_TO_SUMMIT = 80
    HIKER_X = 360
    HIKER_Y = 950
    HIKER_SCALE = 2.3
    STEP_ANIMATION_SECONDS = 0.28
    POSE_TIMEOUT_SECONDS = 0.5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(480, 680)
        self.setAccessibleName("步态爬山训练")
        self.render_timer = QTimer(self)
        self.render_timer.setTimerType(Qt.PreciseTimer)
        self.render_timer.setInterval(33)
        self.render_timer.timeout.connect(self.tick)
        self.reset_session()

    def reset_session(self):
        self.active = False
        self.ended = False
        self.completed_cycles = 0
        self.coins = 0
        self.rewarded_steps = set()
        self.received_steps = set()
        self.pending_steps = deque()
        self.motion_step = None
        self.step_start = 0.0
        self.distance = 0.0
        self.track_coins = deque({"coin_id": i, "distance": float(i)} for i in range(1, 25))
        self.coin_bursts = []
        self.progress = 0.0
        self.period = 1.2
        self.remaining = 0.0
        self.live_legs = None
        self.last_pose_at = None
        self.walking_pose = LiveWalkingPose()
        self.pair = self.reference = None
        self.last_tick = time.monotonic()
        self.update()

    def begin_session(self):
        self.reset_session()
        self.active = True
        self.update()

    def accept_cycle(self, record, reference):
        self.completed_cycles += 1
        self.period = float(record["circle"])
        phases = record["foot_phases"]
        self.pair = tuple(phases[side]["stance_seconds"] for side in ("left", "right"))
        self.reference = reference
        self.update()

    def award_steps(self, steps):
        for step in steps:
            if step["step_id"] in self.received_steps:
                continue
            self.received_steps.add(step["step_id"])
            self.pending_steps.append(step.copy())
        if not self.active or not self.isVisible():
            self.settle_steps()
        self.update()

    def collect_reached_coin(self):
        coin = self.track_coins[0]
        if coin["distance"] > self.distance + 1e-8 or self.motion_step is None:
            return
        step = self.motion_step
        if step["step_id"] in self.rewarded_steps:
            return
        self.track_coins.popleft()
        next_id = self.track_coins[-1]["coin_id"] + 1
        self.track_coins.append({"coin_id": next_id, "distance": float(next_id)})
        self.rewarded_steps.add(step["step_id"])
        self.coins += 1
        if self.active and self.isVisible():
            self.coin_bursts.append({"side": 0 if step["side"] == "left" else 1, "age": 0.0})
            self.coin_bursts = self.coin_bursts[-4:]
        parameter_get._debug("game_coin_awarded", step_id=step["step_id"], side=step["side"],
                             coin_id=coin["coin_id"], coins=self.coins)

    def settle_steps(self):
        if self.motion_step is not None:
            self.distance = self.step_start + 1.0
            self.collect_reached_coin()
            self.motion_step = None
        while self.pending_steps:
            self.motion_step = self.pending_steps.popleft()
            self.distance += 1.0
            self.collect_reached_coin()
            self.motion_step = None
        self.remaining = 0.0
        self.progress = min(1.0, self.distance / self.STEPS_TO_SUMMIT)

    def update_live_pose(self, legs, captured_at, feet=None, source_at=None):
        if not self.active:
            return
        if legs is None or time.monotonic() - captured_at > self.POSE_TIMEOUT_SECONDS:
            return
        self.live_legs = legs
        self.walking_pose.observe(legs, feet, captured_at, source_at)
        self.last_pose_at = captured_at
        self.update()

    def pause_session(self):
        self.active = False
        self.settle_steps()
        self.remaining = 0.0
        self.live_legs = None
        self.last_pose_at = None
        self.walking_pose = LiveWalkingPose()
        self.coin_bursts.clear()
        self.update()

    def finish_session(self):
        self.pause_session()
        self.ended = True
        self.update()

    def advance(self, elapsed):
        if not self.active:
            return
        changed = bool(self.coin_bursts)
        for burst in self.coin_bursts:
            burst["age"] += max(elapsed, 0.0)
        self.coin_bursts = [burst for burst in self.coin_bursts if burst["age"] < 0.7]
        available = max(elapsed, 0.0)
        while available > 0 and (self.motion_step is not None or self.pending_steps):
            if self.motion_step is None:
                self.motion_step = self.pending_steps.popleft()
                self.step_start = self.distance
                self.remaining = self.STEP_ANIMATION_SECONDS
            consumed = min(available, self.remaining)
            self.remaining = max(0.0, self.remaining - consumed)
            available -= consumed
            fraction = 1 - self.remaining / self.STEP_ANIMATION_SECONDS
            eased = fraction * fraction * (3 - 2 * fraction)
            self.distance = self.step_start + eased
            if self.remaining < 1e-8:
                self.distance = self.step_start + 1.0
                self.collect_reached_coin()
                self.motion_step = None
            changed = True
        self.progress = min(1.0, self.distance / self.STEPS_TO_SUMMIT)
        if changed:
            self.update()

    def tick(self):
        now = time.monotonic()
        if self.live_legs is not None and now - self.last_pose_at > self.POSE_TIMEOUT_SECONDS:
            self.live_legs = None
            self.update()
        elapsed = min(now - self.last_tick, 0.15)
        if self.active and self.walking_pose.advance(elapsed, now):
            self.update()
        self.advance(elapsed)
        self.last_tick = now

    def showEvent(self, event):
        super().showEvent(event)
        self.last_tick = time.monotonic()
        self.render_timer.start()

    def hideEvent(self, event):
        self.render_timer.stop()
        self.settle_steps()
        self.coin_bursts.clear()
        super().hideEvent(event)

    def project_road(self, lane, ahead, height=0.0):
        perspective = 1 / (1 + 0.18 * max(-0.9, ahead))
        bend = 70 * (math.sin((self.distance + ahead) / 12) - math.sin(self.distance / 12))
        center = 360 + bend * (1 - perspective)
        return QPointF(center + lane * 340 * perspective,
                       300 + (self.HIKER_Y - 300) * perspective - height * perspective), perspective

    def leg_geometry(self, side):
        return tuple(self.walking_pose.project(joint) for joint in self.walking_pose.joints(side))

    def draw_shoe(self, painter, side, ankle):
        forward, lift, pitch = self.walking_pose.feet[side]["drawn"]
        depth = self.walking_pose.DEPTH_PROJECTION
        ground = self.walking_pose.pelvis_height() - depth * forward
        roll = math.sin(pitch)
        heel_y = ground - lift - max(0.0, -roll * 22) + 9 * depth * math.cos(pitch)
        toe_y = ground - lift - max(0.0, roll * 22) - 13 * depth * math.cos(pitch)
        heel_x = ankle.x() - 9 * self.walking_pose.SIDE_PROJECTION * math.cos(pitch)
        toe_x = ankle.x() + 13 * self.walking_pose.SIDE_PROJECTION * math.cos(pitch)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(28, 50, 45, int(max(12, 55 - lift))))
        painter.drawEllipse(QPointF(ankle.x(), ground + 3), max(7, 14 - lift * 0.15), 4)
        sole = QPainterPath(QPointF(heel_x - 10, heel_y))
        for x, y in ((heel_x + 10, heel_y), (toe_x + 8, toe_y), (toe_x - 8, toe_y)):
            sole.lineTo(x, y)
        sole.closeSubpath()
        painter.fillPath(sole, QColor("#BFD8D4"))
        upper = QPainterPath(QPointF(heel_x - 10, heel_y - 3))
        for x, y in ((heel_x + 10, heel_y - 3), (toe_x + 8, toe_y - 5), (toe_x - 8, toe_y - 5)):
            upper.lineTo(x, y)
        upper.closeSubpath()
        painter.fillPath(upper, QColor("#213E4C"))
        painter.setPen(QPen(QColor("#8BB6B0"), 2, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QLineF(heel_x - 6, heel_y - 5, heel_x + 6, heel_y - 5))

    def draw_hiker(self, painter, x, y):
        painter.save()
        painter.translate(x, y)
        painter.scale(self.HIKER_SCALE, self.HIKER_SCALE)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(31, 61, 57, 32))
        painter.drawEllipse(QRectF(-51, -1, 102, 15))
        legs = [self.leg_geometry(side) for side in (0, 1)]
        # Solve the pelvis and feet against the same ground plane. A lifted
        # foot cannot pull the opposite support shoe off that plane.
        painter.translate(0, -self.walking_pose.pelvis_height())
        stride = float(np.clip((self.walking_pose.feet[0]["drawn"][0] - self.walking_pose.feet[1]["drawn"][0]) / 40, -1, 1))
        order = sorted((0, 1), key=lambda side: -self.walking_pose.feet[side]["drawn"][0])
        for side in order:
            color = "#547C9A" if side else "#203F56"
            hip, knee, ankle = legs[side]
            painter.setPen(QPen(QColor(color), 15, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(QLineF(hip, knee))
            painter.setPen(QPen(QColor(color).lighter(112), 12, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(QLineF(knee, ankle))
            painter.setPen(QPen(QColor(color).lighter(140), 2, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(QLineF(knee + QPointF(-3, 1), knee + QPointF(3, 1)))
            self.draw_shoe(painter, side, ankle)

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#1F7668"))
        painter.drawRoundedRect(QRectF(-32, -78, 64, 83), 15, 15)
        for direction in (-1, 1):
            elbow = QPointF(direction * 41, -42 + direction * stride * 8)
            hand = QPointF(direction * 44, -13 + direction * stride * 10)
            painter.setPen(QPen(QColor("#2D9180"), 13, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(QLineF(QPointF(direction * 29, -67), elbow))
            painter.drawLine(QLineF(elbow, hand))
            painter.setPen(QPen(QColor("#E7B895"), 11, Qt.SolidLine, Qt.RoundCap))
            painter.drawPoint(hand)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#E7B895"))
        painter.drawEllipse(QRectF(-20, -119, 40, 43))
        painter.setBrush(QColor("#194B48"))
        painter.drawRoundedRect(QRectF(-24, -126, 48, 25), 10, 10)
        painter.setBrush(QColor("#BF8558"))
        painter.drawRoundedRect(QRectF(-25, -76, 50, 62), 11, 11)
        painter.setBrush(QColor("#D9A878"))
        painter.drawRoundedRect(QRectF(-18, -41, 36, 21), 5, 5)
        painter.setPen(QPen(QColor("#F0D2A6"), 2))
        painter.drawLine(QLineF(-16, -66, 16, -66))
        painter.restore()

    @staticmethod
    def draw_coin(painter, x, y, radius):
        painter.setPen(QPen(QColor("#C59126"), 2))
        painter.setBrush(QColor("#F5C94F"))
        painter.drawEllipse(QPointF(x, y), radius, radius)
        painter.setPen(QPen(QColor("#FFE9A0"), 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(x, y), radius * 0.74, radius * 0.74)
        painter.setPen(QPen(QColor("#AC781A"), 3, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QLineF(x, y - radius * 0.36, x, y + radius * 0.36))

    def draw_step_rewards(self, painter):
        for burst in self.coin_bursts:
            side, age = burst["side"], burst["age"]
            fraction = min(1.0, age / 0.7)
            x = (1 - fraction) ** 2 * 360 + 2 * (1 - fraction) * fraction * 510 + fraction ** 2 * 580
            y = (1 - fraction) ** 2 * 918 + 2 * (1 - fraction) * fraction * 540 + fraction ** 2 * 72
            painter.save()
            painter.setOpacity(max(0.0, 1 - fraction * 0.5))
            self.draw_coin(painter, x, y, 19)
            font = make_ui_font(QFont.Bold)
            font.setPixelSize(28)
            painter.setFont(font)
            painter.setPen(QColor("#7B5115"))
            painter.drawText(QRectF(x - 40, y - 60, 80, 36), Qt.AlignCenter, "+1")
            if age < 0.25:
                forward = self.walking_pose.feet[side]["drawn"][0]
                foot_x = self.HIKER_X + ((-24 if side == 0 else 24) + self.walking_pose.SIDE_PROJECTION * forward) * self.HIKER_SCALE
                foot_y = self.HIKER_Y - self.walking_pose.DEPTH_PROJECTION * forward * self.HIKER_SCALE + 4
                painter.setPen(QPen(QColor("#FFE9A0"), 3))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(QPointF(foot_x, foot_y), 24 + age * 100, 8 + age * 25)
            painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        sky = QLinearGradient(0, 0, 0, self.height())
        sky.setColorAt(0, QColor("#E2F0EE"))
        sky.setColorAt(1, QColor("#FAF2DF"))
        painter.fillRect(self.rect(), sky)
        scale = min(self.width() / 720, self.height() / 1080)
        painter.translate((self.width() - 720 * scale) / 2, (self.height() - 1080 * scale) / 2)
        painter.scale(scale, scale)
        painter.setClipRect(QRectF(0, 0, 720, 1080))

        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#FFF6D7"))
        painter.drawEllipse(QRectF(530, 188, 76, 76))
        painter.setBrush(QColor(255, 255, 255, 180))
        for x, y in ((95, 205), (380, 175)):
            painter.drawRoundedRect(QRectF(x, y, 100, 15), 7, 7)
            painter.drawEllipse(QRectF(x + 28, y - 18, 43, 34))
        for offset, color in ((0, "#C0D4CE"), (84, "#90B3A7"), (154, "#628D7B")):
            mountains = QPainterPath(QPointF(-60, 600))
            for x, y in ((-60, 360), (95, 220), (205, 330), (350, 170), (500, 328), (660, 240), (780, 370)):
                mountains.lineTo(x, y + offset)
            mountains.lineTo(780, 1080)
            mountains.lineTo(-60, 1080)
            mountains.closeSubpath()
            painter.fillPath(mountains, QColor(color))

        first_row = math.floor(self.distance) - 1
        for row in range(first_row + 90, first_row - 1, -1):
            far, near = row + 1 - self.distance, row - self.distance
            if far < -0.9:
                continue
            road = QPainterPath(self.project_road(-1, far)[0])
            for lane, ahead in ((1, far), (1, near), (-1, near)):
                road.lineTo(self.project_road(lane, ahead)[0])
            road.closeSubpath()
            painter.fillPath(road, QColor("#E4CFA5" if row % 2 else "#D9C497"))
            for lane in (-1, 1):
                painter.setPen(QPen(QColor("#B19C73"), 2))
                painter.drawLine(QLineF(self.project_road(lane, far)[0], self.project_road(lane, near)[0]))
            for lane in (-1 / 3, 1 / 3):
                painter.setPen(QPen(QColor("#F8E9C9"), 2))
                painter.drawLine(QLineF(self.project_road(lane, far)[0], self.project_road(lane, near)[0]))

        for row in range(first_row + 38, first_row - 1, -3):
            ahead = row - self.distance
            if ahead < -0.7:
                continue
            for side in (-1, 1):
                base, perspective = self.project_road(side * 1.08, ahead)
                top, _ = self.project_road(side * 1.08, ahead, 58)
                painter.setPen(QPen(QColor("#705E42"), max(1, 6 * perspective)))
                painter.drawLine(QLineF(base, top))
                tree, perspective = self.project_road(side * 1.55, ahead)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#3F7963"))
                branches = QPainterPath(tree + QPointF(0, -120 * perspective))
                branches.lineTo(tree + QPointF(-40 * perspective, -18 * perspective))
                branches.lineTo(tree + QPointF(40 * perspective, -18 * perspective))
                branches.closeSubpath()
                painter.drawPath(branches)

        for coin in reversed(self.track_coins):
            ahead = coin["distance"] - self.distance
            if ahead < -1e-8:
                continue
            position, perspective = self.project_road(0, ahead, 32)
            ground, _ = self.project_road(0, ahead)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(80, 64, 26, 35))
            painter.drawEllipse(ground, 20 * perspective, 5 * perspective)
            self.draw_coin(painter, position.x(), position.y(), 27 * perspective)

        if self.distance < self.STEPS_TO_SUMMIT + 1:
            flag, perspective = self.project_road(0, self.STEPS_TO_SUMMIT + 1 - self.distance, 100)
            base, _ = self.project_road(0, self.STEPS_TO_SUMMIT + 1 - self.distance)
            painter.setPen(QPen(QColor("#3B6256"), max(1, 5 * perspective)))
            painter.drawLine(QLineF(flag, base))
            banner = QPainterPath(flag)
            banner.lineTo(flag + QPointF(65 * perspective, 20 * perspective))
            banner.lineTo(flag + QPointF(0, 40 * perspective))
            painter.fillPath(banner, QColor("#DA985A"))

        self.draw_hiker(painter, self.HIKER_X, self.HIKER_Y)
        self.draw_step_rewards(painter)

        def text(rect, label, size, color, weight=QFont.Normal, alignment=Qt.AlignLeft | Qt.AlignVCenter):
            font = make_ui_font(weight)
            font.setPixelSize(size)
            painter.setFont(font)
            painter.setPen(QColor(color))
            painter.drawText(QRectF(*rect), alignment, label)

        text((34, 26, 430, 59), "迈步向山顶", 38, "#214F47", QFont.Bold)
        text((36, 90, 470, 32), "沿着金币向前走", 22, "#52786D")
        trial = self.completed_cycles <= SUPPORT_REFERENCE_MIN_CYCLES
        self.draw_coin(painter, 580, 66, 22)
        text((615, 39, 95, 49), str(self.coins), 32, "#805920", QFont.Bold)
        title = f"尝试行走 · {self.completed_cycles}/5 周期" if trial else f"已完成 {self.coins} 步"
        text((36, 132, 440, 29), title, 20, "#52786D")
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#CDDFD6"))
        painter.drawRoundedRect(QRectF(36, 178, 474, 8), 4, 4)
        painter.setBrush(QColor("#85B9DD" if trial else "#2B806B"))
        painter.drawRoundedRect(QRectF(36, 178, 474 * self.progress, 8), 4, 4)
        text((535, 162, 170, 36), f"目标 {self.STEPS_TO_SUMMIT} 步", 18, "#52786D")

        if self.coins >= self.STEPS_TO_SUMMIT:
            message = "到达山顶！每一步都算数"
        elif self.ended:
            message = "本次训练已结束，辛苦了"
        elif not self.active:
            message = "等待医生开始训练"
        elif self.pair is None:
            message = f"已完成 {self.coins} 步，继续稳稳前行" if self.coins else "开始步行后，人物会跟着你前进"
        elif self.reference is None:
            message = "找到舒服的节奏，稳稳向前"
        elif all(compare_support_time(duration, self.reference) == 0 for duration in self.pair):
            message = "节奏很好，继续向前"
        else:
            message = "跟随提示，调整两侧脚步"
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(245, 250, 244, 225))
        painter.drawRoundedRect(QRectF(24, 1006, 672, 54), 16, 16)
        text((35, 1009, 650, 48), message, 23, "#214F47", QFont.Bold, Qt.AlignCenter)


class PatientGameWindow(QMainWindow):
    def __init__(self, doctor):
        super().__init__(doctor, Qt.Window)
        self.setWindowTitle("患者端 · 爬山训练")
        self.resize(720, 1030)
        self.setMinimumSize(480, 720)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QGridLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        self.game = MountainGame()
        layout.addWidget(self.game, 0, 0)
        self.cue = PatientCue()
        layout.addWidget(self.cue, 0, 0, Qt.AlignCenter)

    def closeEvent(self, event):
        self.cue.reset()
        super().closeEvent(event)


class MoGeV2:
    def __init__(self, model_label="MoGeV2small", device=None):
        from moge.model.v2 import MoGeModel

        self.model_label = model_label
        self.device = device or torch.device("cuda" if torch.cuda.is_available() else "cpu")
        if self.model_label != "MoGeV2small":
            raise ValueError(f"Unsupported MoGe model: {self.model_label}")

        model_path = Path(__file__).resolve().parent / "pth" / "model_small.pt"
        self.model = MoGeModel.from_pretrained(str(model_path)).to(self.device)
        self.model.eval()

    def MoGeV2_output(self, rgb_image):
        input_image = torch.tensor(rgb_image / 255, dtype=torch.float32, device=self.device).permute(2, 0, 1)
        with torch.no_grad():
            return self.model.infer(input_image)


class GaitAnalysisApp(QMainWindow):
    STATE_IDLE = "idle"
    STATE_BODY_MEASURING = "body_measuring"
    STATE_ANALYZING = "analyzing"
    VIDEO_REFRESH_SECONDS = 0.05
    PARAMETER_REFRESH_SECONDS = 0.1

    def __init__(self):
        super().__init__()
        self.s_w = 36
        self.s_h = 27
        self.fl = 35

        self.mp_pose = None
        self.mp_drawing = None
        self.mp_drawing_styles = None
        self.pose = None
        self.model = None
        self.cap = None
        self.video_source = str(PROJECT_ROOT / "test_1.mp4")
        self.camera_source = 0
        self.camera_is_file = True

        self.state = self.STATE_IDLE
        self.body_params = {key: None for key, _, _ in BODY_FIELDS}
        self.body_params_cm = {key: None for key, _, _ in BODY_FIELDS}
        self.joint_z_offsets = None
        self.body_params_ready = False
        self.measurement_frames = []
        self.measurement_start_time = 0.0

        self.start_time = 0.0
        self.frame_count = 0
        self.fps = 0.0
        self.last_fps_time = time.time()
        self.analysis_frame_count = 0
        self.analysis_worker = None
        self.source_fps = 30.0
        self.capture_fps = 0.0
        self.processing_fps = 0.0
        self._last_video_refresh = 0.0
        self._last_parameter_refresh = 0.0
        self._last_snapshot_version = -1
        self._last_live_pose_version = -1
        self._latest_landmarks = None
        self._stopping = False
        self._close_pending = False

        self.dict_angles = {}
        self.dict_distances = {}
        self.all_gait_records = []
        self.feedback_history = []
        self.latest_valid_gait = None
        self.quality_history = []
        self.seen_cycle_ids = set()
        self.support_history = parameter_get.BilateralSupportHistory(require_valid=False)
        self.seen_feedback_ids = set()
        self.observed_cycle_count = 0
        self.training_baseline = None
        self._feedback_clock_unavailable = False
        self.gait_auto_save_index = 1
        self.gait_session_timestamp = None
        self.avg_get_dict = {key: 0.0 for key in ["circle", "left_st", "left_sw", "right_st", "right_sw"]}
        self.avg_counts = {key: 0 for key in self.avg_get_dict}

        self.initUI()
        self.initCamera()
        self.validate_body_params()

    def initUI(self):
        self.setWindowTitle("医生端 · 步态视频与参数 - Version3")
        self.setGeometry(0, 0, 1920, 1080)
        self.setMinimumSize(1600, 900)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        overlay_layout = QGridLayout(central_widget)
        overlay_layout.setContentsMargins(0, 0, 0, 0)
        content_widget = QWidget()
        main_layout = QHBoxLayout(content_widget)
        overlay_layout.addWidget(content_widget, 0, 0)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_widget.setFixedWidth(760)

        self.body_parameter_panel = self._setup_body_parameter_panel(left_layout)
        self.stance_feedback_panel = self._setup_stance_feedback(left_layout)
        control_panel = self._setup_control_panel(left_layout)
        self.stance_chart.setMinimumHeight(self.stance_chart.minimumHeight() + control_panel.sizeHint().height())
        expanded_height = (self.body_parameter_panel.height_without_toggle() // 2
                           + self.stance_feedback_panel.height_without_toggle())
        for panel in (self.body_parameter_panel, self.stance_feedback_panel):
            panel.expanded_height = expanded_height
            panel.set_expanded(True)
        self.stance_feedback_panel.hide()
        left_layout.addStretch()

        self.left_scroll = QScrollArea()
        self.left_scroll.setWidgetResizable(True)
        self.left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.left_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.left_scroll.setWidget(left_widget)
        self.left_scroll.setFixedWidth(790)

        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)

        self.video_label = QLabel()
        self.video_label.setAlignment(Qt.AlignCenter)
        self.video_label.setStyleSheet("border: 2px solid #ccc; background-color: black;")
        self.video_label.setMinimumSize(700, 450)
        self.video_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
        right_layout.addWidget(QLabel("测量画面"))
        right_layout.addWidget(self.video_label, 1)

        bottom_monitor_layout = QHBoxLayout()
        bottom_monitor_layout.setSpacing(8)
        self._setup_joint_panel(bottom_monitor_layout)
        self._setup_distance_panel(bottom_monitor_layout)
        self._setup_gait_parameters(bottom_monitor_layout)
        right_layout.addLayout(bottom_monitor_layout)

        main_layout.addWidget(self.left_scroll)
        main_layout.addWidget(right_widget)

        self.patient_window = PatientGameWindow(self)
        self.patient_cue = self.patient_window.cue
        self.support_window_box.currentIndexChanged.connect(self.patient_cue.reset)
        patient_action = self.menuBar().addAction("打开患者游戏窗口")
        patient_action.triggered.connect(self.show_patient_window)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_frame)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("系统就绪，请先完成人体测量或手动填写人体参数")

    def show_patient_window(self):
        if not self.patient_window.isVisible():
            screens = QApplication.screens()
            if len(screens) > 1:
                doctor_screen = self.screen()
                target = next(screen for screen in screens if screen is not doctor_screen)
                area = target.availableGeometry()
                self.patient_window.setGeometry(area.adjusted(30, 30, -30, -30))
            self.patient_window.show()
        self.patient_window.raise_()
        self.patient_window.activateWindow()

    def _setup_joint_panel(self, parent_layout):
        joint_group = QGroupBox("关节角度 (度)")
        joint_layout = QGridLayout()
        joint_layout.setHorizontalSpacing(10)
        joint_layout.setVerticalSpacing(8)
        joint_group.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

        self.lhip_label = QLabel("左髋: 0.00°")
        self.rhip_label = QLabel("右髋: 0.00°")
        self.lankle_label = QLabel("左踝: 0.00°")
        self.rankle_label = QLabel("右踝: 0.00°")
        self.lshoulder_x_label = QLabel("左肩(X): 0.00°")
        self.rshoulder_x_label = QLabel("右肩(X): 0.00°")
        self.lshoulder_y_label = QLabel("左肩(Y): 0.00°")
        self.rshoulder_y_label = QLabel("右肩(Y): 0.00°")
        self.lwrist_label = QLabel("左腕: 0.00°")
        self.rwrist_label = QLabel("右腕: 0.00°")

        rows = [
            (self.lhip_label, self.rhip_label),
            (self.lankle_label, self.rankle_label),
            (self.lshoulder_x_label, self.rshoulder_x_label),
            (self.lshoulder_y_label, self.rshoulder_y_label),
            (self.lwrist_label, self.rwrist_label),
        ]
        for row, (left_label, right_label) in enumerate(rows):
            left_label.setWordWrap(True)
            right_label.setWordWrap(True)
            joint_layout.addWidget(left_label, row, 0)
            joint_layout.addWidget(right_label, row, 1)

        joint_group.setLayout(joint_layout)
        parent_layout.addWidget(joint_group, 1)

    def _setup_distance_panel(self, parent_layout):
        distance_group = QGroupBox("距离参数 (厘米)")
        distance_layout = QVBoxLayout()
        distance_group.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.heel_distance_label = QLabel("足跟距离: 0.00 cm")
        self.foot_distance_label = QLabel("足尖距离: 0.00 cm")
        distance_layout.addWidget(self.heel_distance_label)
        distance_layout.addWidget(self.foot_distance_label)
        distance_group.setLayout(distance_layout)
        parent_layout.addWidget(distance_group, 1)

    def _setup_body_parameter_panel(self, parent_layout):
        group = CollapsiblePanel("人体参数")
        layout = group.content_layout

        mode_layout = QHBoxLayout()
        self.auto_measure_radio = QRadioButton("自动测量")
        self.manual_measure_radio = QRadioButton("手动填写")
        self.auto_measure_radio.setChecked(True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.auto_measure_radio)
        self.mode_group.addButton(self.manual_measure_radio)
        self.auto_measure_radio.toggled.connect(self.on_body_mode_changed)
        mode_layout.addWidget(self.auto_measure_radio)
        mode_layout.addWidget(self.manual_measure_radio)
        layout.addLayout(mode_layout)

        self.body_skeleton_widget = BodySkeletonWidget()
        self.body_skeleton_widget.parameter_clicked.connect(self.on_body_parameter_clicked)
        layout.addWidget(self.body_skeleton_widget, 1)

        self.body_measure_btn = QPushButton("人体测量")
        self.body_measure_btn.clicked.connect(self.start_body_measurement)
        self.manual_fill_btn = QPushButton("手动填写全部")
        self.manual_fill_btn.clicked.connect(self.manual_fill_all_body_params)
        self.manual_fill_btn.setEnabled(False)

        layout.addWidget(self.body_measure_btn)
        layout.addWidget(self.manual_fill_btn)

        parent_layout.addWidget(group)
        return group

    def _setup_control_panel(self, parent_layout):
        control_group = QGroupBox("控制面板")
        control_layout = QVBoxLayout()

        source_group = QGroupBox("输入源")
        source_layout = QHBoxLayout()
        self.video_source_radio = QRadioButton("视频")
        self.camera_source_radio = QRadioButton("Camera 0")
        self.video_source_radio.setChecked(True)
        self.input_source_group = QButtonGroup(self)
        self.input_source_group.addButton(self.video_source_radio)
        self.input_source_group.addButton(self.camera_source_radio)
        self.video_source_radio.toggled.connect(self.on_input_source_changed)
        source_layout.addWidget(self.video_source_radio)
        source_layout.addWidget(self.camera_source_radio)
        source_group.setLayout(source_layout)
        control_layout.addWidget(source_group)

        param_layout = QGridLayout()
        param_layout.addWidget(QLabel("传感器宽度 (mm):"), 0, 0)
        self.sw_spin = QSpinBox()
        self.sw_spin.setRange(1, 100)
        self.sw_spin.setValue(self.s_w)
        self.sw_spin.valueChanged.connect(self.update_sensor_params)
        param_layout.addWidget(self.sw_spin, 0, 1)

        param_layout.addWidget(QLabel("传感器高度 (mm):"), 1, 0)
        self.sh_spin = QSpinBox()
        self.sh_spin.setRange(1, 100)
        self.sh_spin.setValue(self.s_h)
        self.sh_spin.valueChanged.connect(self.update_sensor_params)
        param_layout.addWidget(self.sh_spin, 1, 1)

        param_layout.addWidget(QLabel("焦距 (mm):"), 2, 0)
        self.fl_spin = QSpinBox()
        self.fl_spin.setRange(1, 1000)
        self.fl_spin.setValue(self.fl)
        self.fl_spin.valueChanged.connect(self.update_fl)
        param_layout.addWidget(self.fl_spin, 2, 1)
        control_layout.addLayout(param_layout)

        self.start_btn = QPushButton("开始测量")
        self.stop_btn = QPushButton("停止测量")
        self.record_btn = QPushButton("记录数据")
        self.start_btn.clicked.connect(self.start_analysis)
        self.stop_btn.clicked.connect(self.stop_analysis)
        self.record_btn.clicked.connect(self.record_data)
        self.stop_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.record_btn.setEnabled(True)

        control_layout.addWidget(self.start_btn)
        control_layout.addWidget(self.stop_btn)
        control_layout.addWidget(self.record_btn)
        control_group.setLayout(control_layout)
        parent_layout.addWidget(control_group)
        return control_group

    def _setup_gait_parameters(self, parent_layout):
        group = QGroupBox("步态参数")
        layout = QGridLayout(group)
        layout.setContentsMargins(11, 6, 11, 8)
        layout.setVerticalSpacing(3)
        fields = (
            ("circle", "周期时长"),
            ("left_st", "左足支撑相"), ("right_st", "右足支撑相"),
            ("left_sw", "左足摆动相"), ("right_sw", "右足摆动相"),
        )
        self.gait_recent_labels = {}
        self.gait_summary_labels = {}
        for row, (_, name) in enumerate(fields, start=1):
            layout.addWidget(QLabel(name), row, 0)
        for column, (heading, labels) in enumerate((
            ("最近步态", self.gait_recent_labels),
            ("当前平均步态", self.gait_summary_labels),
        ), start=1):
            header = QLabel(heading)
            header.setFont(make_ui_font(QFont.Bold))
            header.setAlignment(Qt.AlignCenter)
            header.setWordWrap(True)
            layout.addWidget(header, 0, column)
            layout.setColumnStretch(column, 1)
            for row, (key, _) in enumerate(fields, start=1):
                value = QLabel("—")
                value.setAlignment(Qt.AlignCenter)
                layout.addWidget(value, row, column)
                labels[key] = value
        layout.setColumnStretch(0, 1)
        parent_layout.addWidget(group, 1)

    def _setup_stance_feedback(self, parent_layout):
        group = CollapsiblePanel("双侧支撑相时间反馈")
        layout = group.content_layout
        group.layout().setSpacing(4)
        layout.setSpacing(4)
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.affected_side_box = QComboBox()
        self.affected_side_box.setAccessibleName("患侧")
        self.affected_side_box.addItem("请选择", None)
        self.affected_side_box.addItem("左足", "left")
        self.affected_side_box.addItem("右足", "right")
        self.support_window_box = QComboBox()
        self.support_window_box.setAccessibleName("历史周期窗口")
        self.support_window_box.addItem("前 5 个尝试周期", SUPPORT_REFERENCE_MIN_CYCLES)
        controls.addWidget(QLabel("患侧"))
        controls.addWidget(self.affected_side_box)
        controls.addSpacing(10)
        controls.addWidget(QLabel("训练基准"))
        controls.addWidget(self.support_window_box)
        controls.addStretch()
        layout.addLayout(controls)

        self.stance_chart = StanceFeedbackChart()
        layout.addWidget(self.stance_chart, 1)
        self.support_reference_label = QLabel()
        self.support_reference_label.setStyleSheet("color: #226D43;")
        self.support_reference_label.setAlignment(Qt.AlignCenter)
        self.support_reference_label.setWordWrap(True)
        layout.addWidget(self.support_reference_label)
        for box in (self.affected_side_box, self.support_window_box):
            box.currentIndexChanged.connect(self.refresh_stance_feedback)
        self.refresh_stance_feedback()
        parent_layout.addWidget(group)
        return group

    def refresh_stance_feedback(self):
        window = self.support_window_box.currentData()
        pair, reference, count = self.support_history.snapshot(window)
        self.stance_chart.set_feedback(pair, self.training_baseline, self.affected_side_box.currentData(),
                                       trial_mode=self.observed_cycle_count <= SUPPORT_REFERENCE_MIN_CYCLES)
        self.update_support_reference_label(reference, count, window)

    def update_support_reference_label(self, reference, count, window):
        if self._feedback_clock_unavailable and reference is None:
            self.support_reference_label.setText("当前视频未提供可用的时间戳")
        elif self.observed_cycle_count < SUPPORT_REFERENCE_MIN_CYCLES:
            self.support_reference_label.setText(
                f"尝试期 {self.observed_cycle_count}/{SUPPORT_REFERENCE_MIN_CYCLES} · 每个周期实时反馈"
            )
        else:
            self.support_reference_label.setText(
                f"前 5 周期基准 {self.training_baseline:.2f} s · 合理范围 ±{SUPPORT_REFERENCE_TOLERANCE:.0%}"
            )

    def initCamera(self):
        self.open_capture()

    def open_capture(self):
        source = self.video_source if self.camera_is_file else self.camera_source
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self.cap = cv2.VideoCapture(source)
        reported_fps = float(self.cap.get(cv2.CAP_PROP_FPS))
        self.source_fps = reported_fps if np.isfinite(reported_fps) and reported_fps > 0 else 30.0
        return self.cap is not None and self.cap.isOpened()

    def initMediaPipe(self):
        if self.pose is not None:
            return
        import mediapipe as mp

        self.mp_pose = mp.solutions.pose
        self.mp_drawing = mp.solutions.drawing_utils
        self.mp_drawing_styles = mp.solutions.drawing_styles
        self.pose = self.mp_pose.Pose(
            min_detection_confidence=0.5,
            min_tracking_confidence=0.5,
            model_complexity=1,
        )

    def initMoGe(self):
        if self.model is None:
            self.model = MoGeV2()

    def releaseMoGe(self):
        self.model = None
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    def on_body_mode_changed(self):
        auto_mode = self.auto_measure_radio.isChecked()
        self.body_measure_btn.setEnabled(auto_mode and self.state == self.STATE_IDLE)
        self.manual_fill_btn.setEnabled((not auto_mode) and self.state == self.STATE_IDLE)

    def on_input_source_changed(self):
        if not hasattr(self, "video_source_radio"):
            return
        if self.state != self.STATE_IDLE:
            return

        self.camera_is_file = self.video_source_radio.isChecked()
        if self.open_capture():
            source_name = self.video_source if self.camera_is_file else "Camera 0"
            self.status_bar.showMessage(f"输入源已切换为: {source_name}")
        else:
            source_name = self.video_source if self.camera_is_file else "Camera 0"
            self.status_bar.showMessage(f"输入源打开失败: {source_name}")

    def set_input_source_enabled(self, enabled):
        if hasattr(self, "video_source_radio"):
            self.video_source_radio.setEnabled(enabled)
        if hasattr(self, "camera_source_radio"):
            self.camera_source_radio.setEnabled(enabled)

    def on_body_parameter_clicked(self, key):
        if self.state != self.STATE_IDLE:
            return
        if not self.manual_measure_radio.isChecked():
            self.manual_measure_radio.setChecked(True)
        self.prompt_body_param(key)

    def prompt_body_param(self, key):
        label = self.body_field_label(key)
        current_value = self.body_params_cm.get(key)
        default_value = current_value if current_value is not None else 0.0
        value, ok = QInputDialog.getDouble(
            self,
            "手动填写人体参数",
            f"{label} (cm):",
            default_value,
            0.001,
            10000.0,
            2,
        )
        if ok:
            self.body_params_cm[key] = value
            self.joint_z_offsets = None
            self.validate_body_params()

    def manual_fill_all_body_params(self):
        if self.state != self.STATE_IDLE:
            return
        self.manual_measure_radio.setChecked(True)
        for key, _, _ in BODY_FIELDS:
            self.prompt_body_param(key)
            if self.body_params_cm.get(key) is None:
                break

    def body_field_label(self, key):
        for field_key, label, _ in BODY_FIELDS:
            if field_key == key:
                return label
        return key

    def on_body_parameter_changed(self):
        self.validate_body_params()

    def update_sensor_params(self):
        self.s_w = self.sw_spin.value()
        self.s_h = self.sh_spin.value()
        if self.analysis_worker is not None:
            self.analysis_worker.set_geometry_config(self.s_w, self.s_h, self.fl)

    def update_fl(self, value):
        self.fl = value
        if self.analysis_worker is not None:
            self.analysis_worker.set_geometry_config(self.s_w, self.s_h, self.fl)

    def start_body_measurement(self):
        if not self.auto_measure_radio.isChecked() or self.state != self.STATE_IDLE:
            return

        self.measurement_frames = []
        self.state = self.STATE_BODY_MEASURING

        self.set_input_source_enabled(False)
        self.body_measure_btn.setEnabled(False)
        self.manual_fill_btn.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.record_btn.setEnabled(False)
        self.status_bar.showMessage("正在加载人体测量模型...")
        self.display_black_frame(640, 480, "正在加载人体测量模型")
        QApplication.processEvents()

        try:
            self.initMediaPipe()
            self.initMoGe()
        except Exception as exc:
            self.state = self.STATE_IDLE
            self.set_input_source_enabled(True)
            self.body_measure_btn.setEnabled(True)
            self.manual_fill_btn.setEnabled(self.manual_measure_radio.isChecked())
            self.record_btn.setEnabled(True)
            self.validate_body_params()
            self.status_bar.showMessage(f"人体测量模型加载失败: {exc}")
            return

        self.reset_camera_if_file()
        self.measurement_start_time = time.monotonic()
        self.status_bar.showMessage("人体测量中：前 3 秒黑屏，前 1 秒采集人体参数")
        self.timer.start(30)

    def start_analysis(self):
        if self.state != self.STATE_IDLE:
            return
        if not self.validate_body_params():
            self.status_bar.showMessage("人体参数未填满或存在非法值，不能开始测量")
            return
        if (self.cap is None or not self.cap.isOpened()) and not self.open_capture():
            self.status_bar.showMessage("输入源打开失败，不能开始测量")
            return

        self.body_params = self.read_body_params_from_fields()
        if self.joint_z_offsets is None:
            self.joint_z_offsets = np.zeros(33, dtype=np.float32)

        try:
            self.initMediaPipe()
        except Exception as exc:
            self.state = self.STATE_IDLE
            self.set_input_source_enabled(True)
            self.body_measure_btn.setEnabled(self.auto_measure_radio.isChecked())
            self.manual_fill_btn.setEnabled(self.manual_measure_radio.isChecked())
            self.auto_measure_radio.setEnabled(True)
            self.manual_measure_radio.setEnabled(True)
            self.stop_btn.setEnabled(False)
            self.record_btn.setEnabled(True)
            self.validate_body_params()
            self.status_bar.showMessage(f"开始测量失败，MediaPipe 初始化失败: {exc}")
            return

        self.reset_camera_if_file()
        self.reset_analysis_data()
        self.state = self.STATE_ANALYZING
        self.start_time = time.time()

        self.set_input_source_enabled(False)
        self.body_measure_btn.setEnabled(False)
        self.manual_fill_btn.setEnabled(False)
        self.auto_measure_radio.setEnabled(False)
        self.manual_measure_radio.setEnabled(False)
        self.start_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.record_btn.setEnabled(False)
        try:
            SAVE_DIR.mkdir(parents=True, exist_ok=True)
            debug_path = SAVE_DIR / f"gait_debug_v3_{self.gait_session_timestamp}.jsonl"
            parameter_get.configure_gait_debug(debug_path)
        except OSError as exc:
            print(f"调试日志文件不可写，继续保留内存诊断: {exc}")
        self.analysis_worker = AnalysisWorker(self)
        self.analysis_worker.finished.connect(self._on_analysis_worker_finished)
        self.analysis_worker.start()
        self.timer.start(30)
        self.patient_window.game.begin_session()
        self.show_patient_window()
        self.body_parameter_panel.set_expanded(False)
        self.stance_feedback_panel.set_expanded(True)
        self.stance_feedback_panel.show()
        QTimer.singleShot(0, self.scroll_to_stance_feedback)
        self.status_bar.showMessage("步态测量中：仅使用 MediaPipe 和人体参数恢复 3D")

    def stop_analysis(self):
        if self.state == self.STATE_IDLE:
            return
        self._stopping = True
        self.patient_cue.reset()
        self.patient_window.game.pause_session()
        if self.analysis_worker is not None and self.analysis_worker.isRunning():
            self.stop_btn.setEnabled(False)
            self.analysis_worker.request_stop()
            self.status_bar.showMessage("正在完成当前帧和末尾周期...")
            return
        if self.analysis_worker is not None:
            self.refresh_analysis_ui(force=True)
            self.analysis_worker.deleteLater()
            self.analysis_worker = None
        parameter_get.configure_gait_debug()
        self.patient_window.game.finish_session()
        self.state = self.STATE_IDLE
        self.timer.stop()
        self.set_input_source_enabled(True)
        self.body_measure_btn.setEnabled(self.auto_measure_radio.isChecked())
        self.manual_fill_btn.setEnabled(self.manual_measure_radio.isChecked())
        self.auto_measure_radio.setEnabled(True)
        self.manual_measure_radio.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.record_btn.setEnabled(True)
        self.validate_body_params()
        self.status_bar.showMessage("测量已停止")
        if self.stance_feedback_panel.expanded:
            QTimer.singleShot(0, self.scroll_to_stance_feedback)

    def scroll_to_stance_feedback(self):
        self.left_scroll.ensureWidgetVisible(self.stance_feedback_panel, 0, 8)

    def _on_analysis_worker_finished(self):
        error = self.analysis_worker.error if self.analysis_worker is not None else None
        self.stop_analysis()
        if error:
            self.status_bar.showMessage(f"测量已停止: {error}")
        if self._close_pending:
            self.close()

    def reset_analysis_data(self):
        self.patient_cue.reset()
        self.patient_window.game.reset_session()
        self.frame_count = 0
        self.fps = 0.0
        self.last_fps_time = time.time()
        self.analysis_frame_count = 0
        self.capture_fps = self.processing_fps = 0.0
        self._last_video_refresh = self._last_parameter_refresh = 0.0
        self._last_snapshot_version = -1
        self._last_live_pose_version = -1
        self._latest_landmarks = None
        self._stopping = False
        self.start_time = time.time()
        self.dict_angles = {}
        self.dict_distances = {}
        self.all_gait_records = []
        self.feedback_history = []
        self.latest_valid_gait = None
        self.quality_history = []
        self.seen_cycle_ids.clear()
        self.support_history = parameter_get.BilateralSupportHistory(require_valid=False)
        self.seen_feedback_ids.clear()
        self.observed_cycle_count = 0
        self.training_baseline = None
        self._feedback_clock_unavailable = False
        self.gait_auto_save_index = 1
        self.gait_session_timestamp = time.strftime("%Y%m%d_%H%M%S")
        self.avg_get_dict = {key: 0.0 for key in ["circle", "left_st", "left_sw", "right_st", "right_sw"]}
        self.avg_counts = {key: 0 for key in self.avg_get_dict}
        self.update_gait_summary()
        self.refresh_stance_feedback()

    def reset_camera_if_file(self):
        if self.camera_is_file and self.cap is not None and self.cap.isOpened():
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    def validate_body_params(self):
        self.update_body_skeleton_params()
        try:
            params = self.read_body_params_from_fields()
        except ValueError:
            params = None

        self.body_params_ready = params is not None
        if self.state == self.STATE_IDLE:
            self.start_btn.setEnabled(self.body_params_ready)
        return self.body_params_ready

    def update_body_skeleton_params(self):
        if not hasattr(self, "body_skeleton_widget"):
            return
        self.body_skeleton_widget.set_body_params(self.body_params_cm)

    def read_body_params_from_fields(self):
        params = {}
        for key, _, _ in BODY_FIELDS:
            value_cm = self.body_params_cm.get(key)
            if value_cm is None:
                raise ValueError(key)
            if value_cm <= 0:
                raise ValueError(key)
            params[key] = value_cm * 10.0
        return params

    def fill_body_parameter_fields(self, params):
        for key, _, _ in BODY_FIELDS:
            value_mm = params.get(key)
            self.body_params_cm[key] = None if value_mm is None else value_mm / 10.0
        self.validate_body_params()

    def update_frame(self):
        if self.state == self.STATE_ANALYZING and self.analysis_worker is not None:
            self.refresh_analysis_ui()
            return
        if self.cap is None or not self.cap.isOpened():
            if not self.open_capture():
                return

        success, image = self.cap.read()
        if not success:
            if self.state == self.STATE_ANALYZING:
                self.stop_analysis()
            return

        image = cv2.flip(image, 1)
        rgb_image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

        if self.state == self.STATE_BODY_MEASURING:
            self.handle_body_measurement_frame(rgb_image)
        elif self.state == self.STATE_ANALYZING:
            self.handle_analysis_frame(rgb_image)

    def handle_body_measurement_frame(self, rgb_image):
        elapsed = time.monotonic() - self.measurement_start_time
        if elapsed <= 1.0:
            self.collect_body_measurement_frame(rgb_image)

        remaining = max(0.0, 3.0 - elapsed)
        self.display_rgb_image_with_notice(rgb_image, f"测试中请勿移动  {remaining:.1f}s")

        if elapsed >= 3.0:
            self.finish_body_measurement()

    def collect_body_measurement_frame(self, rgb_image):
        image_h, image_w, _ = rgb_image.shape
        results = self.pose.process(rgb_image)
        if not results.pose_landmarks:
            return

        try:
            output = self.model.MoGeV2_output(rgb_image)
            depth_map = output["depth"].detach().cpu().numpy()
            pose_xyz = self.landmarks_to_depth_xyz(results.pose_landmarks.landmark, depth_map, image_w, image_h)
        except Exception as exc:
            print(f"人体测量帧处理失败: {exc}")
            return

        if pose_xyz is not None:
            self.measurement_frames.append(pose_xyz)

    def finish_body_measurement(self):
        self.timer.stop()
        self.releaseMoGe()
        self.state = self.STATE_IDLE
        self.set_input_source_enabled(True)
        self.body_measure_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.record_btn.setEnabled(True)

        if not self.measurement_frames:
            self.status_bar.showMessage("人体测量失败：未采集到有效骨架，请调整站位后重试")
            self.validate_body_params()
            return

        params, offsets = self.calculate_body_parameters(self.measurement_frames)
        self.body_params = params
        self.joint_z_offsets = offsets
        self.fill_body_parameter_fields(params)
        self.status_bar.showMessage("人体构建完成，参数已填入，可人工修改后开始测量")

    def handle_analysis_frame(self, rgb_image):
        """Render the most recent completed frame; inference runs in the worker."""
        display_image = rgb_image.copy()
        if self._latest_landmarks is not None:
            self.mp_drawing.draw_landmarks(
                display_image, self._latest_landmarks, self.mp_pose.POSE_CONNECTIONS,
                landmark_drawing_spec=self.mp_drawing_styles.get_default_pose_landmarks_style(),
            )
        cv2.putText(display_image, f"Capture FPS: {self.capture_fps:.1f}", (20, 35),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
        cv2.putText(display_image, f"Processing FPS: {self.processing_fps:.1f}", (20, 70),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
        self.display_rgb_image(display_image)

    def refresh_analysis_ui(self, force=False):
        if self.analysis_worker is None:
            return
        payload, version, records, observations, footsteps = self.analysis_worker.take_snapshot()
        self.accept_gait_records(records)
        self.accept_feedback_records(observations)
        if self.state == self.STATE_ANALYZING:
            self.patient_window.game.award_steps(footsteps)
        now = time.monotonic()
        if payload is not None:
            self.capture_fps = payload["capture_fps"]
            self.processing_fps = payload["processing_fps"]
            self.fps = self.processing_fps
            self.analysis_frame_count = version
            self.dict_angles = payload["angles"]
            self.dict_distances = payload["distances"]
            if version != self._last_live_pose_version:
                self.patient_window.game.update_live_pose(payload["live_legs"], payload["captured_at"],
                                                          payload.get("live_feet"), payload.get("source_at"))
                self._last_live_pose_version = version
            unavailable = self.camera_is_file and version >= self.source_fps and payload["timed_frames"] < 2
            if unavailable != self._feedback_clock_unavailable:
                self._feedback_clock_unavailable = unavailable
                window = self.support_window_box.currentData()
                _, reference, count = self.support_history.snapshot(window)
                self.update_support_reference_label(reference, count, window)
            if (force or now - self._last_video_refresh >= self.VIDEO_REFRESH_SECONDS) and version != self._last_snapshot_version:
                self._latest_landmarks = payload["landmarks"]
                self.handle_analysis_frame(payload["rgb"])
                self._last_snapshot_version = version
                self._last_video_refresh = now
        if force or now - self._last_parameter_refresh >= self.PARAMETER_REFRESH_SECONDS:
            self.update_parameter_display()
            self._last_parameter_refresh = now

    def accept_gait_records(self, records):
        # Final detector decisions remain available in the audit, independently
        # of the observed cycles already shown to the clinician and patient.
        for record in records or []:
            cycle_id = record.get("cycle_id")
            if cycle_id is not None:
                if cycle_id in self.seen_cycle_ids:
                    continue
                self.seen_cycle_ids.add(cycle_id)
            self.quality_history.append(record)
            parameter_get._debug("cycle_final_disposition", cycle_id=cycle_id,
                detector_level=record.get("cycle_confidence"), count_status=cycle_count_status(record),
                score=record.get("score"), raw_score=record.get("raw_score"),
                audit_exclusion=record.get("audit_exclusion"), review_notes=cycle_review_notes(record))

    def accept_feedback_records(self, records):
        feedback_updated = False
        for record in sorted(records or [], key=lambda item: item["st"]):
            if record["cycle_id"] in self.seen_feedback_ids:
                continue
            self.seen_feedback_ids.add(record["cycle_id"])
            if self.support_history.append(record):
                self.all_gait_records.append(record)
                self.feedback_history.append(record)
                self.latest_valid_gait = record
                self.observed_cycle_count += 1
                self.add_gait_average("circle", record["circle"])
                for side in ("left", "right"):
                    phase = record["foot_phases"][side]
                    self.add_gait_average(side + "_st", phase["stance_seconds"])
                    self.add_gait_average(side + "_sw", phase.get("swing_seconds"))
                if self.observed_cycle_count == SUPPORT_REFERENCE_MIN_CYCLES:
                    _, self.training_baseline, _ = self.support_history.snapshot(SUPPORT_REFERENCE_MIN_CYCLES)
                    parameter_get._debug("training_baseline_established", cycles=SUPPORT_REFERENCE_MIN_CYCLES,
                                         baseline_seconds=self.training_baseline, source="first_five_observations")
                self.refresh_stance_feedback()
                parameter_get._debug("cycle_feedback_displayed", cycle_id=record["cycle_id"],
                                     count=self.observed_cycle_count,
                                     trial=self.observed_cycle_count <= SUPPORT_REFERENCE_MIN_CYCLES,
                                     baseline_seconds=self.training_baseline,
                                     left_seconds=record["foot_phases"]["left"]["stance_seconds"],
                                     right_seconds=record["foot_phases"]["right"]["stance_seconds"])
                if self.state == self.STATE_ANALYZING:
                    reference = (self.training_baseline if self.observed_cycle_count > SUPPORT_REFERENCE_MIN_CYCLES else None)
                    self.patient_window.game.accept_cycle(record, reference)
                feedback_updated = True
        if (feedback_updated and self.state == self.STATE_ANALYZING and not self._stopping
                and self.patient_window.isVisible()):
            reference = self.training_baseline if self.observed_cycle_count > SUPPORT_REFERENCE_MIN_CYCLES else None
            self.patient_cue.show_for_cycle(self.stance_chart.pair, reference)
        self.update_gait_summary()
        self.flush_gait_records_if_needed()

    def add_gait_average(self, key, value):
        if value is not None and np.isfinite(value) and value > 0:
            self.avg_counts[key] += 1
            self.avg_get_dict[key] += (value - self.avg_get_dict[key]) / self.avg_counts[key]

    def update_gait_summary(self):
        latest = self.latest_valid_gait or {}
        phases = latest.get("foot_phases", {})
        values = {"circle": latest.get("circle")}
        for side in ("left", "right"):
            phase = phases.get(side) or {}
            values[side + "_st"] = phase.get("stance_seconds")
            values[side + "_sw"] = phase.get("swing_seconds")
        for key, label in self.gait_recent_labels.items():
            value = values[key]
            label.setText(f"{value:.2f} s" if value is not None and np.isfinite(value) and value > 0 else "—")
        for key, label in self.gait_summary_labels.items():
            label.setText(f"{self.avg_get_dict[key]:.2f} s" if self.avg_counts[key] else "—")

    def landmarks_to_depth_xyz(self, landmarks, depth_map, image_w, image_h):
        fx, fy, cx, cy = self.camera_intrinsics(image_w, image_h)
        pose_xyz = []
        for landmark in landmarks:
            pixel = parameter_get.pixel_coordinates(landmark.x, landmark.y, image_w, image_h)
            if pixel is None:
                return None
            pixel_x, pixel_y = pixel
            depth_mm = float(depth_map[pixel_y, pixel_x]) * 1000.0
            if not np.isfinite(depth_mm) or depth_mm <= 0:
                return None
            pose_xyz.append(np.array(parameter_get.pixel_camera_coords(pixel_x, pixel_y, depth_mm, fx, fy, cx, cy)))
        return np.asarray(pose_xyz, dtype=np.float32)

    def landmarks_to_fixed_depth_xyz(self, landmarks, image_w, image_h):
        fx, fy, cx, cy = self.camera_intrinsics(image_w, image_h)
        hip_z = self.body_params["hip_z"]
        offsets = self.joint_z_offsets if self.joint_z_offsets is not None else np.zeros(33, dtype=np.float32)
        pose_xyz = []
        for index, landmark in enumerate(landmarks):
            pixel = parameter_get.pixel_coordinates(landmark.x, landmark.y, image_w, image_h)
            if pixel is None:
                pose_xyz.append(np.array([np.nan, np.nan, np.nan], dtype=np.float32))
                continue
            pixel_x, pixel_y = pixel
            depth_mm = max(1.0, hip_z + float(offsets[index]))
            pose_xyz.append(np.array(parameter_get.pixel_camera_coords(pixel_x, pixel_y, depth_mm, fx, fy, cx, cy)))
        return np.asarray(pose_xyz, dtype=np.float32)

    def camera_intrinsics(self, image_w, image_h):
        cx = image_w / 2.0
        cy = image_h / 2.0
        fx = self.fl * image_w / self.s_w
        fy = self.fl * image_h / self.s_h
        return fx, fy, cx, cy

    def calculate_body_parameters(self, frames):
        params = {key: [] for key, _, _ in BODY_FIELDS}
        offsets = []

        for pose_xyz in frames:
            left_hip = pose_xyz[PoseIndex.LEFT_HIP]
            right_hip = pose_xyz[PoseIndex.RIGHT_HIP]
            mid_hip = (left_hip + right_hip) / 2.0
            left_shoulder = pose_xyz[PoseIndex.LEFT_SHOULDER]
            right_shoulder = pose_xyz[PoseIndex.RIGHT_SHOULDER]
            mid_shoulder = (left_shoulder + right_shoulder) / 2.0
            left_ankle = pose_xyz[PoseIndex.LEFT_ANKLE]
            right_ankle = pose_xyz[PoseIndex.RIGHT_ANKLE]
            mid_ankle = (left_ankle + right_ankle) / 2.0

            params["hip_z"].append(float(mid_hip[2]))
            params["trunk_length"].append(self.distance(mid_hip, mid_shoulder))
            head_estimate = self.distance(mid_shoulder, pose_xyz[PoseIndex.NOSE]) * 1.35
            params["height"].append(self.distance(mid_ankle, mid_hip) + self.distance(mid_hip, mid_shoulder) + head_estimate)
            for key, (parent, child) in BONE_SEGMENTS.items():
                params[key].append(self.distance(pose_xyz[parent], pose_xyz[child]))
            offsets.append(pose_xyz[:, 2] - mid_hip[2])

        body_params = {}
        for key, values in params.items():
            valid_values = np.asarray([value for value in values if np.isfinite(value) and value > 0], dtype=np.float32)
            body_params[key] = float(np.median(valid_values)) if valid_values.size else None

        offset_array = np.asarray(offsets, dtype=np.float32)
        joint_offsets = np.nanmedian(offset_array, axis=0) if offset_array.size else np.zeros(33, dtype=np.float32)
        joint_offsets = np.nan_to_num(joint_offsets, nan=0.0)
        return body_params, joint_offsets

    def apply_body_constraints(self, pose_xyz):
        corrected = pose_xyz.copy()

        mid_hip = (corrected[PoseIndex.LEFT_HIP] + corrected[PoseIndex.RIGHT_HIP]) / 2.0
        self.set_symmetric_pair(corrected, mid_hip, PoseIndex.LEFT_HIP, PoseIndex.RIGHT_HIP, self.body_params["hip_width"])

        mid_shoulder = (corrected[PoseIndex.LEFT_SHOULDER] + corrected[PoseIndex.RIGHT_SHOULDER]) / 2.0
        torso_direction = self.safe_unit(mid_shoulder - mid_hip)
        target_mid_shoulder = mid_hip + torso_direction * self.body_params["trunk_length"]
        self.set_symmetric_pair(
            corrected,
            target_mid_shoulder,
            PoseIndex.LEFT_SHOULDER,
            PoseIndex.RIGHT_SHOULDER,
            self.body_params["shoulder_width"],
        )

        self.set_child_length(corrected, PoseIndex.LEFT_HIP, PoseIndex.LEFT_KNEE, self.body_params["left_thigh"])
        self.set_child_length(corrected, PoseIndex.LEFT_KNEE, PoseIndex.LEFT_ANKLE, self.body_params["left_shank"])
        self.set_child_length(corrected, PoseIndex.RIGHT_HIP, PoseIndex.RIGHT_KNEE, self.body_params["right_thigh"])
        self.set_child_length(corrected, PoseIndex.RIGHT_KNEE, PoseIndex.RIGHT_ANKLE, self.body_params["right_shank"])

        self.set_child_length(corrected, PoseIndex.LEFT_SHOULDER, PoseIndex.LEFT_ELBOW, self.body_params["left_upper_arm"])
        self.set_child_length(corrected, PoseIndex.LEFT_ELBOW, PoseIndex.LEFT_WRIST, self.body_params["left_forearm"])
        self.set_child_length(corrected, PoseIndex.RIGHT_SHOULDER, PoseIndex.RIGHT_ELBOW, self.body_params["right_upper_arm"])
        self.set_child_length(corrected, PoseIndex.RIGHT_ELBOW, PoseIndex.RIGHT_WRIST, self.body_params["right_forearm"])

        self.set_child_length(corrected, PoseIndex.LEFT_HEEL, PoseIndex.LEFT_FOOT_INDEX, self.body_params["left_foot"])
        self.set_child_length(corrected, PoseIndex.RIGHT_HEEL, PoseIndex.RIGHT_FOOT_INDEX, self.body_params["right_foot"])
        return corrected

    def set_symmetric_pair(self, pose_xyz, center, left_index, right_index, target_length):
        direction = self.safe_unit(pose_xyz[left_index] - pose_xyz[right_index])
        pose_xyz[left_index] = center + direction * target_length / 2.0
        pose_xyz[right_index] = center - direction * target_length / 2.0

    def set_child_length(self, pose_xyz, parent_index, child_index, target_length):
        direction = self.safe_unit(pose_xyz[child_index] - pose_xyz[parent_index])
        pose_xyz[child_index] = pose_xyz[parent_index] + direction * target_length

    def safe_unit(self, vector):
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm < 1e-6:
            return np.array([0.0, 1.0, 0.0], dtype=np.float32)
        return vector / norm

    def distance(self, point_a, point_b):
        return float(np.linalg.norm(point_a - point_b))

    def update_realtime_parameters(self, pose_xyz):
        try:
            self.dict_angles = parameter_get.landmark_to_angle(pose_xyz)
            distance_foot = np.linalg.norm(pose_xyz[PoseIndex.LEFT_FOOT_INDEX] - pose_xyz[PoseIndex.RIGHT_FOOT_INDEX])
            distance_heel = np.linalg.norm(pose_xyz[PoseIndex.LEFT_HEEL] - pose_xyz[PoseIndex.RIGHT_HEEL])
            self.dict_distances = {"distance_foot": distance_foot / 10.0, "distance_heel": distance_heel / 10.0}
        except Exception as exc:
            print(f"角度距离计算错误: {exc}")

    def update_gait_buffers(self, pose_xyz):
        self.left_heel_y.append(float(pose_xyz[PoseIndex.LEFT_HEEL][1]))
        self.right_heel_y.append(float(pose_xyz[PoseIndex.RIGHT_HEEL][1]))
        self.left_foot_y.append(float(pose_xyz[PoseIndex.LEFT_FOOT_INDEX][1]))
        self.right_foot_y.append(float(pose_xyz[PoseIndex.RIGHT_FOOT_INDEX][1]))

    def update_parameter_display(self):
        if "LHip_angle" in self.dict_angles:
            self.lhip_label.setText(f"左髋: {self.dict_angles['LHip_angle']:.2f}°")
        if "RHip_angle" in self.dict_angles:
            self.rhip_label.setText(f"右髋: {self.dict_angles['RHip_angle']:.2f}°")
        if "LAnkle_angle" in self.dict_angles:
            self.lankle_label.setText(f"左踝: {self.dict_angles['LAnkle_angle']:.2f}°")
        if "RAnkle_angle" in self.dict_angles:
            self.rankle_label.setText(f"右踝: {self.dict_angles['RAnkle_angle']:.2f}°")
        if "LShouderX_angle" in self.dict_angles:
            self.lshoulder_x_label.setText(f"左肩(X): {self.dict_angles['LShouderX_angle']:.2f}°")
        if "RShouderX_angle" in self.dict_angles:
            self.rshoulder_x_label.setText(f"右肩(X): {self.dict_angles['RShouderX_angle']:.2f}°")
        if "LShouderY_angle" in self.dict_angles:
            self.lshoulder_y_label.setText(f"左肩(Y): {self.dict_angles['LShouderY_angle']:.2f}°")
        if "RShouderY_angle" in self.dict_angles:
            self.rshoulder_y_label.setText(f"右肩(Y): {self.dict_angles['RShouderY_angle']:.2f}°")
        if "LWrist_angle" in self.dict_angles:
            self.lwrist_label.setText(f"左腕: {self.dict_angles['LWrist_angle']:.2f}°")
        if "RWrist_angle" in self.dict_angles:
            self.rwrist_label.setText(f"右腕: {self.dict_angles['RWrist_angle']:.2f}°")

        if "distance_heel" in self.dict_distances:
            self.heel_distance_label.setText(f"足跟距离: {self.dict_distances['distance_heel']:.2f} cm")
        if "distance_foot" in self.dict_distances:
            self.foot_distance_label.setText(f"足尖距离: {self.dict_distances['distance_foot']:.2f} cm")

    def format_point(self, point):
        return f"({point[0] / 10.0:.1f}, {point[1] / 10.0:.1f}, {point[2] / 10.0:.1f}) cm"

    def flush_gait_records_if_needed(self):
        while len(self.all_gait_records) >= 50:
            records = self.all_gait_records[:50]
            filename = self.next_gait_auto_save_filename()
            self.write_gait_records_file(records, filename, f"自动保存步态观测周期 - 第 {self.gait_auto_save_index} 批")
            del self.all_gait_records[:50]
            self.gait_auto_save_index += 1
            self.status_bar.showMessage("已自动保存 50 个步态周期")

    def next_gait_auto_save_filename(self):
        if self.gait_session_timestamp is None:
            self.gait_session_timestamp = time.strftime("%Y%m%d_%H%M%S")
        return SAVE_DIR / f"gait_cycles_v3_{self.gait_session_timestamp}_part{self.gait_auto_save_index:03d}.txt"

    def write_gait_records_file(self, records, filename, title):
        SAVE_DIR.mkdir(parents=True, exist_ok=True)
        with open(filename, "w", encoding="utf-8") as f:
            f.write(f"{title}\n")
            f.write("=" * 50 + "\n")
            self.write_realtime_cycle_log_section(f)
            self.write_quality_audit_section(f)
            f.write("\n其他信息 · 本分片实时支撑观测（非终审）:\n")
            self.write_gait_records_section(f, records, legacy_format=True)

    def write_realtime_cycle_log_section(self, file_obj):
        file_obj.write("\n步态周期实时日志（实时支撑观测，终审结果见下一节）:\n")
        self.write_gait_records_section(file_obj, self.feedback_history)

    def write_other_output_section(self, file_obj):
        file_obj.write("\n其他测量信息:\n")
        file_obj.write("人体参数:\n")
        for key, label, unit in BODY_FIELDS:
            value = self.body_params_cm.get(key)
            text = "empty" if value is None else f"{value:.2f}"
            file_obj.write(f"  {label}: {text} {unit}\n")
        file_obj.write("关节角度:\n")
        for label in (self.lhip_label, self.rhip_label, self.lankle_label, self.rankle_label):
            file_obj.write(f"  {label.text()}\n")
        file_obj.write("距离参数:\n")
        file_obj.write(f"  {self.heel_distance_label.text()}\n")
        file_obj.write(f"  {self.foot_distance_label.text()}\n")
        file_obj.write(f"游戏金币: {self.patient_window.game.coins}\n")
        file_obj.write("\n兼容格式 · 剩余未自动保存的实时支撑观测（原始快照，非终审）:\n")
        self.write_gait_records_section(file_obj, self.all_gait_records, legacy_format=True)

    def write_gait_records_section(self, file_obj, records, legacy_format=False):
        file_obj.write("  本节为实时支撑观测，不是终审合法周期清单；观察编号与终审候选编号分别管理。\n")
        file_obj.write("  观察时诊断保留原始快照；重复候选排除不表示步态动作质量不合格。终审结果见后续质量审计。\n")
        if not records:
            file_obj.write("  暂无步态周期\n")
            return

        for index, record in enumerate(records, 1):
            if legacy_format:
                file_obj.write(f"  周期 {index}\n")
                file_obj.write(f"    观察编号: {record.get('cycle_id', '未知')}\n")
                file_obj.write(f"    检测质量等级(诊断): {record.get('cycle_confidence', 'unknown')}\n")
                file_obj.write("    字段说明: 仅为兼容旧读取工具保留的观察时快照，不是终审等级\n")
            else:
                file_obj.write(f"  实时观测 {index}（观察编号 {record.get('cycle_id', '未知')}）\n")
            status = cycle_count_status(record)
            label = CYCLE_COUNT_LABELS[status] if status.startswith("EXCLUDED_") else "实时支撑观测，等待终审"
            file_obj.write(f"    观察时计数状态（非终审）: {label}\n")
            file_obj.write(f"    观察时诊断等级快照（非终审）: {record.get('cycle_confidence', 'unknown')}\n")
            matched = self.match_final_observation(record)
            if matched is None:
                file_obj.write("    同参考侧候选终审: 尚未匹配；不使用另一脚候选冒充同一周期\n")
            else:
                file_obj.write(f"    同参考侧候选终审: 候选 {matched.get('cycle_id')}，{CYCLE_COUNT_LABELS[cycle_count_status(matched)]}\n")
            self.write_cycle_evidence(file_obj, record)

    def match_final_observation(self, record):
        matches = []
        for final in self.quality_history:
            if final.get("cycle_side") != record.get("cycle_side"):
                continue
            bounds = [row.get(key) for row in (record, final) for key in ("st", "ed")]
            if not all(value is not None and np.isfinite(value) for value in bounds):
                continue
            start, end, other_start, other_end = bounds
            overlap = max(0.0, min(end, other_end) - max(start, other_start))
            ratio = overlap / max(end - start, other_end - other_start, 1e-9)
            distance = max(abs(start - other_start), abs(end - other_end))
            if ratio > .7 or distance <= .12:
                matches.append((ratio, -distance, final))
        return max(matches, key=lambda item: item[:2])[2] if matches else None

    def write_cycle_evidence(self, file_obj, record):
        file_obj.write(f"    原始动作证据分（去重前）: {record.get('raw_score', record.get('score', 'unknown'))}\n")
        file_obj.write(f"    检测审计分（含去重处理）: {record.get('score', 'unknown')}\n")
        file_obj.write(f"    原始诊断原因: {', '.join(record.get('penalty_reason', [])) or record.get('reason') or '无'}\n")
        file_obj.write(f"    审计排除原因: {record.get('audit_exclusion') or '无'}\n")
        file_obj.write(f"    周期来源: {record.get('cycle_source', 'unknown')} ({record.get('cycle_side', 'unknown')})\n")
        file_obj.write(f"    开始时间(北京时间): {self.format_beijing_time(record.get('st'))}\n")
        file_obj.write(f"    结束时间(北京时间): {self.format_beijing_time(record.get('ed'))}\n")
        file_obj.write(f"    步态周期时长: {self.format_seconds(record.get('circle'))}\n")
        for side, label in (("left", "左"), ("right", "右")):
            phase = (record.get("foot_phases") or {}).get(side) or {}
            file_obj.write(f"    {label}支撑相时间: {self.format_seconds(phase.get('stance_seconds'))}\n")
            file_obj.write(f"    {label}摆动相时间: {self.format_seconds(phase.get('swing_seconds'))}\n")
        notes = cycle_review_notes(record)
        file_obj.write(f"    人工复核提示（不改变检测等级）: {'；'.join(notes) if notes else '无额外提示'}\n")

    def write_quality_audit_section(self, file_obj):
        file_obj.write("\nVersion3.1 检测质量审计（终审统计，重复候选排除单列）:\n")
        groups = {status: [] for status in CYCLE_COUNT_LABELS}
        for record in self.quality_history:
            groups[cycle_count_status(record)].append(record)
        for status, label in (("VALID", "最终合法周期"), ("CANDIDATE", "待复核候选"),
                              ("REJECT", "质量拒绝"), ("EXCLUDED_DUPLICATE", "重复候选排除"),
                              ("EXCLUDED_AUDIT", "其他审计排除"), ("UNKNOWN", "未知状态候选")):
            file_obj.write(f"  {label}: {len(groups[status])}\n")
        retained = [r for r in self.quality_history if not r.get("audit_exclusion")]
        scores = [r["score"] for r in retained if r.get("score") is not None and np.isfinite(r["score"])]
        if scores:
            file_obj.write(f"  保留候选平均检测分（不含审计排除）: {float(np.mean(scores))}\n")
        file_obj.write(f"  最终合法周期中带人工复核提示: {sum(bool(cycle_review_notes(r)) for r in groups['VALID'])}\n")
        file_obj.write("  说明: 重复候选只排除重复计数；原始REJECT包含此类记录，不能当作质量拒绝数量。\n")
        file_obj.write("\n保留候选终审明细（观察记录不在本节重复计数）:\n")
        for index, record in enumerate(retained, 1):
            file_obj.write(f"  终审周期 {index}（候选 {record.get('cycle_id', '?')}）\n")
            file_obj.write(f"    终审计数状态: {CYCLE_COUNT_LABELS[cycle_count_status(record)]}\n")
            file_obj.write(f"    终审检测等级: {record.get('cycle_confidence', 'unknown')}\n")
            self.write_cycle_evidence(file_obj, record)
        file_obj.write("\n审计排除明细（不计入质量拒绝，不新增周期）:\n")
        for record in self.quality_history:
            if record.get("audit_exclusion"):
                file_obj.write(f"  候选 {record.get('cycle_id', '?')}: {CYCLE_COUNT_LABELS[cycle_count_status(record)]}，"
                               f"原因={record['audit_exclusion']}，原始分={record.get('raw_score')}，审计分={record.get('score')}\n")
        file_obj.write("\n完整原始诊断审计（兼容字段，REJECT和mean_score均包含去重排除记录）:\n")
        summary = parameter_get.summarize_cycles(self.quality_history)
        for key in ("candidate_total", "VALID", "CANDIDATE", "REJECT", "mean_cycle", "std_cycle", "mean_score", "latest_score"):
            file_obj.write(f"  {key}: {summary[key]}\n")
        for record in self.quality_history:
            file_obj.write(f"  候选 {record.get('cycle_id', '?')}: "
                           f"{record['cycle_confidence']}, {record['circle']:.3f}s, "
                           f"{record['cycle_side']}, score={record.get('score')}, "
                           f"raw_score={record.get('raw_score')}, {record['reason']}, "
                           f"penalty_reason={record.get('penalty_reason', [])}\n")

    def display_black_frame(self, width, height, text):
        black = np.zeros((height, width, 3), dtype=np.uint8)
        self.display_rgb_image_with_notice(black, text)

    def display_rgb_image(self, rgb_image):
        height, width, channel = rgb_image.shape
        qt_image = QImage(rgb_image.data, width, height, channel * width, QImage.Format_RGB888)
        pixmap = QPixmap.fromImage(qt_image)
        scaled_pixmap = pixmap.scaled(self.video_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.video_label.setPixmap(scaled_pixmap)

    def display_rgb_image_with_notice(self, rgb_image, notice):
        height, width, channel = rgb_image.shape
        qt_image = QImage(rgb_image.data, width, height, channel * width, QImage.Format_RGB888)
        pixmap = QPixmap.fromImage(qt_image)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setFont(make_ui_font(QFont.Bold))
        notice_rect = QRect(max(0, width // 2 - 340), max(0, height // 2 - 44), 680, 88)
        painter.fillRect(notice_rect, QColor(0, 0, 0, 165))
        painter.setPen(QPen(QColor("#FFFFFF")))
        painter.drawText(notice_rect, Qt.AlignCenter, notice)
        painter.end()

        scaled_pixmap = pixmap.scaled(self.video_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.video_label.setPixmap(scaled_pixmap)

    def record_data(self):
        if self.state != self.STATE_IDLE:
            self.status_bar.showMessage("请先结束当前测量，再保存数据")
            return

        try:
            timestamp = time.strftime("%Y%m%d_%H%M%S")
            SAVE_DIR.mkdir(parents=True, exist_ok=True)
            filename = SAVE_DIR / f"gait_data_v3_{timestamp}.txt"
            with open(filename, "w", encoding="utf-8") as f:
                f.write(f"步态分析数据 - {timestamp}\n")
                f.write("=" * 50 + "\n")
                self.write_realtime_cycle_log_section(f)
                self.write_quality_audit_section(f)
                self.write_other_output_section(f)

            remaining_count = len(self.all_gait_records)
            self.all_gait_records = []
            self.status_bar.showMessage(f"数据已保存到: {filename}，包含剩余 {remaining_count} 个步态周期")
        except Exception as exc:
            self.status_bar.showMessage(f"保存数据失败: {exc}")

    def format_beijing_time(self, epoch_seconds):
        try:
            beijing_tz = timezone(timedelta(hours=8))
            return datetime.fromtimestamp(float(epoch_seconds), tz=beijing_tz).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        except (TypeError, ValueError, OSError):
            return "计算失败"

    def format_seconds(self, value):
        try:
            return f"{float(value):.3f} s" if np.isfinite(float(value)) else "未知"
        except (TypeError, ValueError):
            return "未知"

    def closeEvent(self, event):
        if self.analysis_worker is not None and self.analysis_worker.isRunning():
            self._close_pending = True
            self.stop_analysis()
            event.ignore()
            return
        self.timer.stop()
        self.patient_cue.reset()
        self.patient_window.close()
        parameter_get.configure_gait_debug()
        if self.pose is not None:
            self.pose.close()
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self.releaseMoGe()
        event.accept()


class MediaFrameClock:
    """Use presentation time when the video backend supplies it."""
    def __init__(self, source_fps, video_path=None, frame_count=0):
        self.step = 1 / source_fps
        self.video_path, self.frame_count = video_path, frame_count
        self.origin = 0.0
        self.last = None
        self.index = -1
        self.anchors = deque(maxlen=2)
        self.probed = False
        self.probe_times = None
        self.recovered_frames = 0

    def observe(self, position_ms):
        self.index += 1
        seconds = position_ms / 1000.0
        if self.last is None:
            self.origin = seconds if np.isfinite(seconds) and seconds >= 0 else 0.0
        relative = seconds - self.origin
        minimum = -1e-9 if self.last is None else self.last + 1e-9
        if np.isfinite(relative) and relative > minimum:
            self.last = relative
            self.anchors.append((self.index, relative))
            if self.probe_times is not None:
                if self.index >= len(self.probe_times) or abs(relative - self.probe_times[self.index]) > 0.002:
                    self.probe_times = None
            return relative, True

        if not self.probed:
            self.probed = True
            self.probe_times = self.read_presentation_times()
        if self.probe_times is not None and self.index < len(self.probe_times):
            recovered = self.probe_times[self.index]
            if recovered > minimum:
                self.recovered_frames += 1
                self.last = recovered
                return recovered, True
        # Keep analysis monotonic, but an estimated time cannot measure a phase.
        self.last = 0.0 if self.last is None else self.last + self.step
        return self.last, False

    def read_presentation_times(self):
        # Some OpenCV backends return zero for all delayed frames at EOF.
        # Optional ffprobe supplies per-frame timestamps without changing decoding.
        probe = shutil.which("ffprobe")
        if not probe or not self.video_path or not self.frame_count or not Path(self.video_path).is_file():
            return None
        try:
            result = subprocess.run(
                [probe, "-v", "error", "-threads", "2", "-select_streams", "v:0", "-show_frames",
                 "-show_entries", "frame=pts_time", "-of", "json", str(Path(self.video_path).resolve())],
                capture_output=True, check=True, timeout=8,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            times = np.asarray([float(frame["pts_time"]) for frame in json.loads(result.stdout)["frames"]])
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            return None
        if len(times) != self.frame_count or not np.all(np.isfinite(times)) or np.any(np.diff(times) <= 0):
            return None
        times -= times[0]
        if any(abs(times[index] - clock) > 0.002 for index, clock in self.anchors):
            return None
        return times


class AnalysisWorker(QThread):
    """Capture and compute every frame; GUI polls a bounded latest-frame slot.

    Capture/MediaPipe have one owner during analysis. Snapshot copies contain
    ordinary Python/NumPy data, and this thread never touches a QWidget.
    """
    # Use the same geometry and parameter formulas as the window.
    landmarks_to_fixed_depth_xyz = GaitAnalysisApp.landmarks_to_fixed_depth_xyz
    camera_intrinsics = GaitAnalysisApp.camera_intrinsics
    apply_body_constraints = GaitAnalysisApp.apply_body_constraints
    set_symmetric_pair = GaitAnalysisApp.set_symmetric_pair
    set_child_length = GaitAnalysisApp.set_child_length
    safe_unit = GaitAnalysisApp.safe_unit
    update_realtime_parameters = GaitAnalysisApp.update_realtime_parameters
    update_gait_buffers = GaitAnalysisApp.update_gait_buffers

    def __init__(self, app):
        super().__init__(app)
        self.cap, self.pose = app.cap, app.pose
        self.camera_is_file, self.source_fps = app.camera_is_file, app.source_fps
        self.video_path = app.video_source if app.camera_is_file else None
        self.body_params = app.body_params.copy()
        self.joint_z_offsets = np.array(app.joint_z_offsets, copy=True)
        self.s_w, self.s_h, self.fl = app.s_w, app.s_h, app.fl
        self.start_time = app.start_time
        self.left_heel_y, self.right_heel_y = [], []
        self.left_foot_y, self.right_foot_y = [], []
        self.gait_projection = []
        self.sample_times = []
        self.source_times = []
        self.dict_angles, self.dict_distances = {}, {}
        self._stop_event = threading.Event()
        self._snapshot_lock = threading.Lock()
        self._geometry_config = (self.s_w, self.s_h, self.fl)
        self._latest_payload, self._version, self._pending_records = None, 0, []
        self.cycle_tracker = parameter_get.GaitCycleTracker()
        self.live_feedback = parameter_get.LiveBilateralFeedback()
        self._pending_feedback = []
        self.footstep_events = parameter_get.LiveFootstepEvents()
        self._pending_steps = []
        self._last_gait_update = float("-inf")
        self.error = None

    def request_stop(self):
        self._stop_event.set()

    def set_geometry_config(self, sensor_width, sensor_height, focal_length):
        with self._snapshot_lock:
            self._geometry_config = (sensor_width, sensor_height, focal_length)

    def take_snapshot(self):
        with self._snapshot_lock:
            records = self._pending_records
            self._pending_records = []
            observations = self._pending_feedback
            self._pending_feedback = []
            footsteps = self._pending_steps
            self._pending_steps = []
            return self._latest_payload, self._version, records, observations, footsteps

    def run(self):
        begun = time.monotonic()
        fps_window, window_frames, processing_seconds = begun, 0, 0.0
        capture_fps = processing_fps = 0.0
        frame_index = timed_frames = 0
        media_clock = None
        if self.camera_is_file:
            count = self.cap.get(cv2.CAP_PROP_FRAME_COUNT)
            media_clock = MediaFrameClock(self.source_fps, self.video_path, int(count) if np.isfinite(count) else 0)
        try:
            while not self._stop_event.is_set():
                success, image = self.cap.read()
                if not success:
                    break
                captured_at = time.monotonic()
                if media_clock is not None:
                    timestamp, timed = media_clock.observe(self.cap.get(cv2.CAP_PROP_POS_MSEC))
                    delay = begun + timestamp - captured_at
                    if delay > 0 and self._stop_event.wait(delay):
                        break
                else:
                    timestamp, timed = captured_at - begun, True
                processing_begin = time.monotonic()
                # Same input preprocessing and the SAME Pose instance/config.
                rgb_image = cv2.cvtColor(cv2.flip(image, 1), cv2.COLOR_BGR2RGB)
                result = self.pose.process(rgb_image)
                self.process_pose_frame(result, rgb_image)
                self.sample_times.append(timestamp)
                self.source_times.append(timestamp if timed else np.nan)
                timed_frames += int(timed)
                processing_seconds += time.monotonic() - processing_begin
                window_frames += 1
                elapsed = time.monotonic() - fps_window
                if elapsed >= 1.0:
                    capture_fps = window_frames / elapsed
                    processing_fps = window_frames / max(processing_seconds, 1e-6)
                    fps_window, window_frames, processing_seconds = time.monotonic(), 0, 0.0
                payload = {"rgb": rgb_image, "landmarks": result.pose_landmarks,
                           "angles": self.dict_angles.copy(), "distances": self.dict_distances.copy(),
                           "capture_fps": capture_fps, "processing_fps": processing_fps,
                           "live_legs": self.project_live_legs(result.pose_landmarks, rgb_image.shape[1], rgb_image.shape[0]),
                           "live_feet": self.project_live_feet(result.pose_landmarks, rgb_image.shape[1], rgb_image.shape[0]),
                           "captured_at": captured_at,
                           "source_at": timestamp,
                           "timed_frames": timed_frames}
                with self._snapshot_lock:
                    self._latest_payload = payload
                    self._version = frame_index + 1
                frame_index += 1
                if timestamp - self._last_gait_update >= 0.1:
                    self.process_gait_window()
                    self._last_gait_update = timestamp
                self.trim_gait_buffers(timestamp)
        except Exception as exc:
            self.error = str(exc)
        finally:
            try:
                self.process_gait_window(force=True)
            except Exception as exc:
                self.error = self.error or str(exc)
            parameter_get._debug("capture_clock", source="video_pts" if media_clock is not None else "camera_monotonic",
                                 frames=frame_index, timed_frames=timed_frames,
                                 recovered_frames=media_clock.recovered_frames if media_clock is not None else 0)

    def process_pose_frame(self, result, rgb_image):
        with self._snapshot_lock:
            self.s_w, self.s_h, self.fl = self._geometry_config
        if result.pose_landmarks is None:
            for values in (self.left_heel_y, self.right_heel_y, self.left_foot_y, self.right_foot_y):
                values.append(float("nan"))
            self.gait_projection.append(np.full(parameter_get.SAGITTAL_PROJECTION_COLUMNS, np.nan))
            return
        height, width = rgb_image.shape[:2]
        landmarks = result.pose_landmarks.landmark
        self.gait_projection.append(self.project_gait_landmarks(landmarks, width, height))
        pose_xyz = self.landmarks_to_fixed_depth_xyz(landmarks, width, height)
        pose_xyz = self.apply_body_constraints(pose_xyz)
        self.update_realtime_parameters(pose_xyz)
        self.update_gait_buffers(pose_xyz)

    @staticmethod
    def project_live_feet(pose_landmarks, width, height):
        """Foot clearance/pitch from the original current image, for animation.

        Keep the mirrored-input anatomical convention used by gait records.
        Image-leg units avoid dependence on body-measurement depth offsets.
        """
        if pose_landmarks is None or width <= 0 or height <= 0:
            return None
        points = pose_landmarks.landmark
        aspect = width / height
        feet = []
        for indices in ((PoseIndex.RIGHT_HIP, PoseIndex.RIGHT_KNEE, PoseIndex.RIGHT_ANKLE,
                         PoseIndex.RIGHT_HEEL, PoseIndex.RIGHT_FOOT_INDEX),
                        (PoseIndex.LEFT_HIP, PoseIndex.LEFT_KNEE, PoseIndex.LEFT_ANKLE,
                         PoseIndex.LEFT_HEEL, PoseIndex.LEFT_FOOT_INDEX)):
            hip, knee, ankle, heel, toe = joints = [points[index] for index in indices]
            values = np.array([(joint.x, joint.y, joint.visibility) for joint in joints])
            if (not np.all(np.isfinite(values)) or
                    np.min(values[:, 2]) < parameter_get.SAGITTAL_MIN_VISIBILITY or
                    np.any(values[:, :2] < 0) or np.any(values[:, :2] > 1)):
                feet.append(None)
                continue
            length = (math.hypot((knee.x - hip.x) * aspect, knee.y - hip.y) +
                      math.hypot((ankle.x - knee.x) * aspect, ankle.y - knee.y))
            if length < 0.025:
                feet.append(None)
                continue
            foot_dx = (toe.x - heel.x) * aspect
            feet.append(dict(ground_y=max(heel.y, toe.y), leg_length=length,
                             forward=(ankle.x - hip.x) * aspect / length,
                             pitch=math.atan2(heel.y - toe.y, max(abs(foot_dx), 1e-4)),
                             heading=foot_dx / length))
        return tuple(feet)

    @staticmethod
    def project_live_legs(pose_landmarks, width, height):
        if pose_landmarks is None:
            return None
        points = pose_landmarks.landmark
        aspect = width / height
        directions = [points[toe].x - points[heel].x for heel, toe in (
            (PoseIndex.RIGHT_HEEL, PoseIndex.RIGHT_FOOT_INDEX),
            (PoseIndex.LEFT_HEEL, PoseIndex.LEFT_FOOT_INDEX))
            if min(points[heel].visibility, points[toe].visibility) >= parameter_get.SAGITTAL_MIN_VISIBILITY]
        heading = -1 if directions and np.mean(directions) < 0 else 1
        legs = []
        for indices in ((PoseIndex.RIGHT_HIP, PoseIndex.RIGHT_KNEE, PoseIndex.RIGHT_ANKLE),
                        (PoseIndex.LEFT_HIP, PoseIndex.LEFT_KNEE, PoseIndex.LEFT_ANKLE)):
            joints = [points[index] for index in indices]
            if min(joint.visibility for joint in joints) < parameter_get.SAGITTAL_MIN_VISIBILITY:
                legs.append(None)
                continue
            segments = [np.array([(b.x - a.x) * aspect * heading, b.y - a.y]) for a, b in zip(joints, joints[1:])]
            lengths = [np.linalg.norm(segment) for segment in segments]
            if any(not np.isfinite(length) or length < 1e-4 for length in lengths):
                legs.append(None)
                continue
            knee = segments[0] / lengths[0] * 54
            ankle = knee + segments[1] / lengths[1] * 50
            legs.append((*map(float, knee), *map(float, ankle)))
        return tuple(legs) if any(leg is not None for leg in legs) else None

    @staticmethod
    def project_gait_landmarks(landmarks, width, height):
        # Pose is run on a mirrored frame. Use the original body's side labels
        # in gait records so they can be compared to the pressure insoles.
        foot_indices = (PoseIndex.RIGHT_HEEL, PoseIndex.LEFT_HEEL,
                        PoseIndex.RIGHT_FOOT_INDEX, PoseIndex.LEFT_FOOT_INDEX)
        hips = (PoseIndex.LEFT_HIP, PoseIndex.RIGHT_HIP)
        shoulders = (PoseIndex.LEFT_SHOULDER, PoseIndex.RIGHT_SHOULDER)
        if any(max(landmarks[i].visibility for i in pair) < parameter_get.SAGITTAL_MIN_VISIBILITY
               for pair in (hips, shoulders)):
            return np.full(parameter_get.SAGITTAL_PROJECTION_COLUMNS, np.nan)
        hip = np.mean([(landmarks[i].x, landmarks[i].y) for i in hips], axis=0)
        shoulder = np.mean([(landmarks[i].x, landmarks[i].y) for i in shoulders], axis=0)
        aspect = width / height
        torso = np.hypot((shoulder[0] - hip[0]) * aspect, shoulder[1] - hip[1])
        if not np.isfinite(torso) or torso < 0.025:
            return np.full(parameter_get.SAGITTAL_PROJECTION_COLUMNS, np.nan)
        feet = [landmarks[i] for i in foot_indices]
        offsets = [(foot.x - hip[0]) * aspect / torso for foot in feet]
        visibility = [foot.visibility if 0 <= foot.x <= 1 and 0 <= foot.y <= 1 else 0.0
                      for foot in feet]
        span = abs(landmarks[shoulders[0]].x - landmarks[shoulders[1]].x) * aspect / torso
        pitch = [(feet[i + 2].y - feet[i].y) / torso for i in (0, 1)]
        return np.asarray([*offsets, *visibility, span, *pitch])

    def trim_gait_buffers(self, timestamp):
        # Bounded context even through prolonged occlusion or a static scene.
        cut = int(np.searchsorted(self.sample_times, timestamp - 8.0))
        if cut:
            for values in (self.sample_times, self.source_times, self.left_heel_y, self.right_heel_y, self.left_foot_y,
                           self.right_foot_y, self.gait_projection):
                del values[:cut]

    def process_gait_window(self, force=False):
        if len(self.sample_times) < 8:
            return
        times = np.asarray(self.sample_times)
        source_times = self.start_time + np.asarray(self.source_times)
        # Apply the same original-body side convention to the height fallback.
        signals = np.asarray((self.right_heel_y, self.left_heel_y, self.right_foot_y, self.left_foot_y))
        projection = np.asarray(self.gait_projection)
        sampling_rate = self.source_fps
        nominal_grid = times[0] + np.arange(len(times)) / sampling_rate
        if not self.camera_is_file or not np.allclose(times, nominal_grid, rtol=0, atol=0.0005):
            dt = float(np.median(np.diff(times)))
            if not np.isfinite(dt) or dt <= 0:
                return
            sampling_rate = 1 / dt
            grid = np.arange(times[0], times[-1] + dt * 0.01, dt)
            fields = np.vstack((signals, projection.T))
            uniform = np.full((len(fields), len(grid)), np.nan)
            for channel, signal in enumerate(fields):
                for begin, end in parameter_get._finite_runs(np.isfinite(signal)):
                    if end - begin >= 2:
                        valid = (grid >= times[begin]) & (grid <= times[end - 1])
                        uniform[channel, valid] = np.interp(grid[valid], times[begin:end], signal[begin:end])
            for index in np.flatnonzero(np.diff(times) > parameter_get.MAX_OCCLUSION_SECONDS):
                # Apply the same missing interval to every projected landmark.
                uniform[:, (grid > times[index]) & (grid < times[index + 1])] = np.nan
            times, signals, projection = grid, uniform[:4], uniform[4:].T
        records = self.cycle_tracker.process(
            *signals, sampling_rate, self.start_time + float(times[0]), final=force, sagittal=projection,
            source_times=source_times,
        )
        observations = self.live_feedback.process(self.cycle_tracker.observed_records)
        footsteps = self.footstep_events.process(self.cycle_tracker.observed_bundles, source_times)
        for step in footsteps:
            parameter_get._debug("footstep_observed", **step,
                                 media_event=step["contact_time"] - self.start_time,
                                 media_emitted=float(self.sample_times[-1]))
        for record in observations:
            parameter_get._cycle_debug("cycle_observed", record, final=False, observation=True,
                                       media_emitted=float(self.sample_times[-1]),
                                       media_start=record["st"] - self.start_time,
                                       media_end=record["ed"] - self.start_time)
        with self._snapshot_lock:
            self._pending_records.extend(records)
            self._pending_feedback.extend(observations)
            self._pending_steps.extend(footsteps)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(make_ui_font())
    app.setStyleSheet(
        """
        QMainWindow { background-color: #f5f5f5; }
        QGroupBox {
            font-weight: bold;
            font-size: 18px;
            border: 2px solid #4CAF50;
            border-radius: 5px;
            margin-top: 10px;
            padding-top: 10px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 5px 0 5px;
        }
        QLabel { font-size: 18px; color: #333; }
        QRadioButton { font-size: 18px; color: #333; }
        QSpinBox { font-size: 18px; }
        QStatusBar { font-size: 18px; }
        QPushButton {
            background-color: #4CAF50;
            color: white;
            border: none;
            padding: 8px 16px;
            border-radius: 4px;
            font-size: 18px;
        }
        QPushButton:disabled { background-color: #cccccc; }
        QPushButton:hover:enabled { background-color: #45a049; }
        """
    )
    window = GaitAnalysisApp()
    window.show()
    window.show_patient_window()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
