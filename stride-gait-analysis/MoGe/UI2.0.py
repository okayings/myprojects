import sys
import time
import importlib.util
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np
import torch
from PyQt5.QtCore import QRect, QThread, QTimer, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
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
    QVBoxLayout,
    QWidget,
)

# A dot in parameter2.0.py prevents a normal Python import. Keep the old local
# name for existing call sites, but load ONLY the upgraded copy.
_parameter_spec = importlib.util.spec_from_file_location(
    "stride_parameter_v2", Path(__file__).with_name("parameter2.0.py")
)
parameter_get = importlib.util.module_from_spec(_parameter_spec)
_parameter_spec.loader.exec_module(parameter_get)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAVE_DIR = PROJECT_ROOT / "save"
UI_FONT_FAMILY = "Microsoft YaHei UI"
UI_FONT_SIZE = 18


def make_ui_font(weight=QFont.Normal):
    font = QFont(UI_FONT_FAMILY)
    font.setPixelSize(UI_FONT_SIZE)
    font.setWeight(weight)
    return font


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


def isWithinTargetRange(value, targetRange):
    lower_bound, upper_bound = targetRange
    return lower_bound <= value <= upper_bound


def getFootContactStatus(value, targetRange):
    lower_bound, upper_bound = targetRange
    if value < lower_bound:
        return "低于阈值", QColor("#C62828")
    if value > upper_bound:
        return "超出阈值", QColor("#C62828")
    return "达标", QColor("#2E7D32")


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


class FootContactMonitorWidget(QWidget):
    def __init__(self, title, threshold, target_range, parent=None):
        super().__init__(parent)
        self.title = title
        self.threshold = threshold
        self.target_range = target_range
        self.value = 0.0
        self.display_value = 0.0
        self.animation_start_value = 0.0
        self.animation_target_value = 0.0
        self.animation_start_time = 0.0
        self.animation_duration = 0.28
        self.drop_animation_timer = QTimer(self)
        self.drop_animation_timer.timeout.connect(self.update_drop_animation)
        self.drop_animation_timer.setInterval(16)
        self.setMinimumHeight(260)
        self.setFixedWidth(230)

    def set_threshold_config(self, threshold, target_range):
        if self.threshold == threshold and self.target_range == target_range:
            return
        self.threshold = threshold
        self.target_range = target_range
        self.update()

    def set_contact_time(self, value):
        try:
            new_value = max(0.0, float(value))
        except (TypeError, ValueError):
            new_value = 0.0

        if abs(new_value - self.value) < 0.001:
            return

        previous_display_value = self.display_value
        self.value = new_value
        if new_value >= previous_display_value:
            self.drop_animation_timer.stop()
            self.display_value = new_value
        else:
            self.animation_start_value = previous_display_value
            self.animation_target_value = new_value
            self.animation_start_time = time.monotonic()
            self.animation_duration = min(0.36, max(0.18, (previous_display_value - new_value) * 0.10))
            if not self.drop_animation_timer.isActive():
                self.drop_animation_timer.start()
        self.update()

    def update_drop_animation(self):
        elapsed = time.monotonic() - self.animation_start_time
        progress = min(1.0, elapsed / self.animation_duration)
        ease_progress = 1.0 - (1.0 - progress) * (1.0 - progress)
        self.display_value = self.animation_start_value + (
            self.animation_target_value - self.animation_start_value
        ) * ease_progress
        if progress >= 1.0:
            self.display_value = self.animation_target_value
            self.drop_animation_timer.stop()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))

        margin = 18
        title_rect = QRect(margin, 10, self.width() - margin * 2, 42)
        painter.setFont(make_ui_font(QFont.Bold))
        painter.setPen(QPen(QColor("#263238")))
        painter.drawText(title_rect, Qt.AlignCenter, self.title)

        _, status_color = getFootContactStatus(self.value, self.target_range)
        value_text = f"{self.value:.2f} s"
        painter.setFont(make_ui_font(QFont.Bold))
        painter.setPen(QPen(status_color))
        painter.drawText(QRect(margin, 54, self.width() - margin * 2, 36), Qt.AlignCenter, value_text)

        chart_rect = QRect(margin, 96, self.width() - margin * 2, self.height() - 112)
        if chart_rect.height() <= 20:
            return

        lower_bound, upper_bound = self.target_range
        max_scale = max(upper_bound * 1.5, self.threshold * 1.5, 0.1)

        def y_for(seconds):
            ratio = min(max(seconds / max_scale, 0.0), 1.0)
            return chart_rect.bottom() - int(ratio * chart_rect.height())

        painter.setPen(QPen(QColor("#CFD8DC"), 1))
        painter.setBrush(QColor("#FAFAFA"))
        painter.drawRoundedRect(chart_rect, 6, 6)

        target_top = y_for(upper_bound)
        target_bottom = y_for(lower_bound)
        target_rect = QRect(chart_rect.left(), target_top, chart_rect.width(), max(2, target_bottom - target_top))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(76, 175, 80, 70))
        painter.drawRect(target_rect)

        threshold_y = y_for((lower_bound + upper_bound) / 2.0)
        threshold_pen = QPen(QColor("#455A64"), 2, Qt.DashLine)
        painter.setPen(threshold_pen)
        painter.drawLine(chart_rect.left(), threshold_y, chart_rect.right(), threshold_y)

        bar_width = min(92, max(58, chart_rect.width() // 3))
        bar_x = chart_rect.center().x() - bar_width // 2
        bar_top = y_for(self.display_value)
        bar_rect = QRect(bar_x, bar_top, bar_width, max(2, chart_rect.bottom() - bar_top))
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#43A047") if isWithinTargetRange(self.value, self.target_range) else QColor("#E53935"))
        painter.drawRoundedRect(bar_rect, 5, 5)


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
    FOOT_CONTACT_HISTORY_MAX = 180
    FOOT_CONTACT_MIN_HISTORY = 8
    FOOT_CONTACT_CONFIRM_FRAMES = 3
    FOOT_RELEASE_CONFIRM_FRAMES = 3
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
        self.contact_threshold = 1.0
        self.contact_target_range = (1.0, 1.6)
        self.foot_contact_state = {}
        self.leftFootContactTime = 0.0
        self.rightFootContactTime = 0.0
        self.reset_foot_contact_tracking()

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
        self._latest_landmarks = None
        self._stopping = False
        self._close_pending = False

        self.left_heel_y = []
        self.right_heel_y = []
        self.left_foot_y = []
        self.right_foot_y = []
        self.dict_angles = {}
        self.dict_distances = {}
        self.pending_gait_records = []
        self.all_gait_records = []
        self.gait_auto_save_index = 1
        self.gait_session_timestamp = None
        self.avg_get_dict = {key: 0.0 for key in ["circle", "left_st", "left_sw", "right_st", "right_sw"]}
        self.avg_counts = {key: 0 for key in self.avg_get_dict}
        self.latest_gait_record = None

        self.history_content_layout = None
        self.recent_gait_labels = {}

        self.initUI()
        self.initCamera()
        self.validate_body_params()

    def initUI(self):
        self.setWindowTitle("步态分析系统 - 人体测量 + MediaPipe")
        self.setGeometry(0, 0, 1920, 1080)
        self.setMinimumSize(1600, 900)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QHBoxLayout(central_widget)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_widget.setFixedWidth(760)

        self._setup_body_parameter_panel(left_layout)
        self._setup_gait_parameters(left_layout)
        self._setup_control_panel(left_layout)
        left_layout.addStretch()

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        left_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        left_scroll.setWidget(left_widget)
        left_scroll.setFixedWidth(790)

        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)

        self.video_label = QLabel()
        self.video_label.setAlignment(Qt.AlignCenter)
        self.video_label.setStyleSheet("border: 2px solid #ccc; background-color: black;")
        self.video_label.setMinimumSize(860, 620)
        right_layout.addWidget(QLabel("测量画面"))
        right_layout.addWidget(self.video_label, 1)

        bottom_monitor_layout = QHBoxLayout()
        bottom_monitor_layout.setSpacing(8)
        self._setup_joint_panel(bottom_monitor_layout)
        self._setup_distance_panel(bottom_monitor_layout)
        self.left_foot_contact_monitor = FootContactMonitorWidget(
            "左足着地时间",
            self.contact_threshold,
            self.contact_target_range,
        )
        self.right_foot_contact_monitor = FootContactMonitorWidget(
            "右足着地时间",
            self.contact_threshold,
            self.contact_target_range,
        )
        bottom_monitor_layout.addWidget(self.left_foot_contact_monitor, 0)
        bottom_monitor_layout.addWidget(self.right_foot_contact_monitor, 0)
        right_layout.addLayout(bottom_monitor_layout)

        main_layout.addWidget(left_scroll)
        main_layout.addWidget(right_widget)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_frame)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)
        self.status_bar.showMessage("系统就绪，请先完成人体测量或手动填写人体参数")

    def _setup_joint_panel(self, parent_layout):
        joint_group = QGroupBox("关节角度 (度)")
        joint_layout = QGridLayout()
        joint_layout.setHorizontalSpacing(10)
        joint_layout.setVerticalSpacing(8)
        joint_group.setMinimumWidth(350)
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
            joint_layout.addWidget(left_label, row, 0)
            joint_layout.addWidget(right_label, row, 1)

        joint_group.setLayout(joint_layout)
        parent_layout.addWidget(joint_group)

    def _setup_distance_panel(self, parent_layout):
        distance_group = QGroupBox("距离参数 (厘米)")
        distance_layout = QVBoxLayout()
        distance_group.setMinimumWidth(230)
        distance_group.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.heel_distance_label = QLabel("足跟距离: 0.00 cm")
        self.foot_distance_label = QLabel("足尖距离: 0.00 cm")
        distance_layout.addWidget(self.heel_distance_label)
        distance_layout.addWidget(self.foot_distance_label)
        distance_group.setLayout(distance_layout)
        parent_layout.addWidget(distance_group)

    def _setup_body_parameter_panel(self, parent_layout):
        group = QGroupBox("人体参数")
        layout = QVBoxLayout()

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
        layout.addWidget(self.body_skeleton_widget)

        self.body_measure_btn = QPushButton("人体测量")
        self.body_measure_btn.clicked.connect(self.start_body_measurement)
        self.manual_fill_btn = QPushButton("手动填写全部")
        self.manual_fill_btn.clicked.connect(self.manual_fill_all_body_params)
        self.manual_fill_btn.setEnabled(False)

        layout.addWidget(self.body_measure_btn)
        layout.addWidget(self.manual_fill_btn)

        group.setLayout(layout)
        parent_layout.addWidget(group)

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

    def _setup_gait_parameters(self, parent_layout):
        gait_group = QGroupBox("步态参数")
        gait_group_layout = QHBoxLayout()

        avg_group = QGroupBox("平均步态参数")
        gait_layout_avg = QVBoxLayout()
        self.circle_avg = QLabel("平均步态周期: 计算中...")
        self.left_stand_avg = QLabel("左支撑相平均时间: 计算中...")
        self.left_swing_avg = QLabel("左摆动相平均时间: 计算中...")
        self.right_stand_avg = QLabel("右支撑相平均时间: 计算中...")
        self.right_swing_avg = QLabel("右摆动相平均时间: 计算中...")
        gait_layout_avg.addWidget(self.circle_avg)
        gait_layout_avg.addWidget(self.left_stand_avg)
        gait_layout_avg.addWidget(self.left_swing_avg)
        gait_layout_avg.addWidget(self.right_stand_avg)
        gait_layout_avg.addWidget(self.right_swing_avg)
        avg_group.setLayout(gait_layout_avg)

        recent_group = QGroupBox("最近步态周期")
        self.history_content_layout = QVBoxLayout()
        self.history_content_layout.setSpacing(10)
        self.history_content_layout.setContentsMargins(6, 6, 6, 6)
        self.recent_gait_labels = {
            "circle": QLabel("步态周期时长: 计算中..."),
            "left_st": QLabel("左支撑相时间: 计算中..."),
            "left_sw": QLabel("左摆动相时间: 计算中..."),
            "right_st": QLabel("右支撑相时间: 计算中..."),
            "right_sw": QLabel("右摆动相时间: 计算中..."),
        }
        for label in self.recent_gait_labels.values():
            self.history_content_layout.addWidget(label)
        self.cycle_confidence_label = QLabel("周期置信度: 计算中...")
        self.history_content_layout.addWidget(self.cycle_confidence_label)
        self.history_content_layout.addStretch(1)
        recent_group.setLayout(self.history_content_layout)

        gait_group_layout.addWidget(avg_group, 1)
        gait_group_layout.addWidget(recent_group, 1)
        gait_group.setLayout(gait_group_layout)
        parent_layout.addWidget(gait_group)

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
            debug_path = SAVE_DIR / f"gait_debug_v2_{self.gait_session_timestamp}.jsonl"
            parameter_get.configure_gait_debug(debug_path)
        except OSError as exc:
            print(f"调试日志文件不可写，继续保留内存诊断: {exc}")
        self.analysis_worker = AnalysisWorker(self)
        self.analysis_worker.finished.connect(self._on_analysis_worker_finished)
        self.analysis_worker.start()
        self.timer.start(30)
        self.status_bar.showMessage("步态测量中：仅使用 MediaPipe 和人体参数恢复 3D")

    def stop_analysis(self):
        if self.state == self.STATE_IDLE:
            return
        if self.analysis_worker is not None and self.analysis_worker.isRunning():
            self._stopping = True
            self.stop_btn.setEnabled(False)
            self.analysis_worker.request_stop()
            self.status_bar.showMessage("正在完成当前帧和末尾周期...")
            return
        if self.analysis_worker is not None:
            self.refresh_analysis_ui(force=True)
            self.analysis_worker.deleteLater()
            self.analysis_worker = None
        parameter_get.configure_gait_debug()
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

    def _on_analysis_worker_finished(self):
        error = self.analysis_worker.error if self.analysis_worker is not None else None
        self.stop_analysis()
        if error:
            self.status_bar.showMessage(f"测量已停止: {error}")
        if self._close_pending:
            self.close()

    def reset_analysis_data(self):
        self.frame_count = 0
        self.fps = 0.0
        self.last_fps_time = time.time()
        self.analysis_frame_count = 0
        self.capture_fps = self.processing_fps = 0.0
        self._last_video_refresh = self._last_parameter_refresh = 0.0
        self._last_snapshot_version = -1
        self._latest_landmarks = None
        self._stopping = False
        self.start_time = time.time()
        self.left_heel_y = []
        self.right_heel_y = []
        self.left_foot_y = []
        self.right_foot_y = []
        self.dict_angles = {}
        self.dict_distances = {}
        self.pending_gait_records = []
        self.all_gait_records = []
        self.gait_auto_save_index = 1
        self.gait_session_timestamp = time.strftime("%Y%m%d_%H%M%S")
        self.avg_get_dict = {key: 0.0 for key in ["circle", "left_st", "left_sw", "right_st", "right_sw"]}
        self.avg_counts = {key: 0 for key in self.avg_get_dict}
        self.latest_gait_record = None
        self.reset_foot_contact_tracking()
        self.clear_gait_history_ui()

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
        payload, version, records = self.analysis_worker.take_snapshot()
        self.accept_gait_records(records)
        now = time.monotonic()
        if payload is not None:
            self.capture_fps = payload["capture_fps"]
            self.processing_fps = payload["processing_fps"]
            self.fps = self.processing_fps
            self.analysis_frame_count = version
            self.dict_angles = payload["angles"]
            self.dict_distances = payload["distances"]
            self.leftFootContactTime, self.rightFootContactTime = payload["contact_times"]
            if (force or now - self._last_video_refresh >= self.VIDEO_REFRESH_SECONDS) and version != self._last_snapshot_version:
                self._latest_landmarks = payload["landmarks"]
                self.handle_analysis_frame(payload["rgb"])
                self._last_snapshot_version = version
                self._last_video_refresh = now
        if force or now - self._last_parameter_refresh >= self.PARAMETER_REFRESH_SECONDS:
            self.update_parameter_display()
            self.update_foot_contact_monitors()
            self._last_parameter_refresh = now

    def accept_gait_records(self, records):
        if not records:
            return
        self.pending_gait_records.extend(records)
        self.all_gait_records.extend(records)
        self.flush_gait_records_if_needed()
        for record in records:
            for key in self.avg_get_dict:
                value = record.get(key)
                if value is None or not np.isfinite(value):
                    continue
                self.avg_counts[key] += 1
                self.avg_get_dict[key] += (value - self.avg_get_dict[key]) / self.avg_counts[key]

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

    def reset_foot_contact_tracking(self, clear_history=True):
        if clear_history or not self.foot_contact_state:
            self.foot_contact_state = {
                "left": {"history": [], "in_contact": False, "start_time": None, "contact_frames": 0, "release_frames": 0},
                "right": {"history": [], "in_contact": False, "start_time": None, "contact_frames": 0, "release_frames": 0},
            }
        else:
            for state in self.foot_contact_state.values():
                state["in_contact"] = False
                state["start_time"] = None
                state["contact_frames"] = 0
                state["release_frames"] = 0

        self.leftFootContactTime = 0.0
        self.rightFootContactTime = 0.0
        self.update_foot_contact_monitors()

    def update_realtime_foot_contact_times(self, pose_xyz):
        current_time = time.time()
        left_foot_y = max(float(pose_xyz[PoseIndex.LEFT_HEEL][1]), float(pose_xyz[PoseIndex.LEFT_FOOT_INDEX][1]))
        right_foot_y = max(float(pose_xyz[PoseIndex.RIGHT_HEEL][1]), float(pose_xyz[PoseIndex.RIGHT_FOOT_INDEX][1]))

        self.leftFootContactTime = self.update_single_foot_contact_time("left", left_foot_y, current_time)
        self.rightFootContactTime = self.update_single_foot_contact_time("right", right_foot_y, current_time)
        self.update_foot_contact_monitors()

    def update_single_foot_contact_time(self, side, foot_y, current_time):
        state = self.foot_contact_state[side]
        if not np.isfinite(foot_y):
            state["in_contact"] = False
            state["start_time"] = None
            state["contact_frames"] = 0
            state["release_frames"] += 1
            return 0.0

        history = state["history"]
        history.append(foot_y)
        if len(history) > self.FOOT_CONTACT_HISTORY_MAX:
            del history[: len(history) - self.FOOT_CONTACT_HISTORY_MAX]

        contact_candidate = self.is_foot_contact_candidate(history)
        if contact_candidate:
            state["contact_frames"] += 1
            state["release_frames"] = 0
        else:
            state["release_frames"] += 1
            state["contact_frames"] = 0

        if not state["in_contact"] and state["contact_frames"] >= self.FOOT_CONTACT_CONFIRM_FRAMES:
            state["in_contact"] = True
            state["start_time"] = current_time

        if state["in_contact"] and state["release_frames"] >= self.FOOT_RELEASE_CONFIRM_FRAMES:
            state["in_contact"] = False
            state["start_time"] = None
            return 0.0

        if not state["in_contact"] or state["start_time"] is None:
            return 0.0
        return max(0.0, current_time - state["start_time"])

    def is_foot_contact_candidate(self, history):
        if len(history) < self.FOOT_CONTACT_MIN_HISTORY:
            return False

        recent = np.asarray(history, dtype=np.float32)
        foot_y = float(recent[-1])
        ground_y = float(np.percentile(recent, 90))
        lower_y = float(np.percentile(recent, 10))
        motion_range = max(ground_y - lower_y, 1.0)
        ground_tolerance = max(8.0, motion_range * 0.18)

        speed_window = recent[-min(30, recent.size):]
        diffs = np.abs(np.diff(speed_window))
        speed_tolerance = max(5.0, float(np.percentile(diffs, 60)) * 1.5) if diffs.size else 8.0
        current_speed = abs(float(recent[-1] - recent[-2]))

        near_ground = foot_y >= ground_y - ground_tolerance
        stable = current_speed <= speed_tolerance
        very_near_ground = foot_y >= ground_y - max(4.0, ground_tolerance * 0.45)
        return near_ground and (stable or very_near_ground)

    def maybe_update_gait_parameters(self):
        fps = self.source_fps
        min_samples = max(60, int(fps * 2.5))
        stride = max(10, int(fps * 0.5))
        if len(self.left_heel_y) < min_samples or self.analysis_frame_count % stride != 0:
            return

        try:
            sp, self.start_time, records = parameter_get.realtime_analysis(
                self.left_heel_y,
                self.right_heel_y,
                self.left_foot_y,
                self.right_foot_y,
                fps,
                self.start_time,
            )
        except Exception as exc:
            print(f"步态分析错误: {exc}")
            return

        if sp is not False and sp > 0:
            self.left_heel_y = self.left_heel_y[sp:]
            self.right_heel_y = self.right_heel_y[sp:]
            self.left_foot_y = self.left_foot_y[sp:]
            self.right_foot_y = self.right_foot_y[sp:]

        self.accept_gait_records(records)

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

        if self.pending_gait_records:
            self.update_gait_history_ui(self.pending_gait_records[-1])
        self.pending_gait_records = []

        if self.avg_counts["circle"]:
            self.circle_avg.setText(f"平均步态周期: {self.avg_get_dict['circle']:.2f} s")
        for key, label, title in [
            ("left_sw", self.left_swing_avg, "左摆动相平均时间"),
            ("left_st", self.left_stand_avg, "左支撑相平均时间"),
            ("right_sw", self.right_swing_avg, "右摆动相平均时间"),
            ("right_st", self.right_stand_avg, "右支撑相平均时间"),
        ]:
            label.setText(f"{title}: {self.avg_get_dict[key]:.2f} s" if self.avg_counts[key] else f"{title}: 计算中...")

    def format_point(self, point):
        return f"({point[0] / 10.0:.1f}, {point[1] / 10.0:.1f}, {point[2] / 10.0:.1f}) cm"

    def update_gait_history_ui(self, new_gait_data):
        if self.history_content_layout is None:
            return

        self.latest_gait_record = new_gait_data
        self.cycle_confidence_label.setText(f"周期置信度: {new_gait_data.get('cycle_confidence', 'unknown')}")

        label_titles = {
            "circle": "步态周期时长",
            "left_st": "左支撑相时间",
            "left_sw": "左摆动相时间",
            "right_st": "右支撑相时间",
            "right_sw": "右摆动相时间",
        }
        for key, label in self.recent_gait_labels.items():
            label.setText(f"{label_titles[key]}: {self.format_gait_value(new_gait_data.get(key))}")

    def update_foot_contact_monitors(self):
        if hasattr(self, "left_foot_contact_monitor"):
            self.left_foot_contact_monitor.set_threshold_config(self.contact_threshold, self.contact_target_range)
            self.left_foot_contact_monitor.set_contact_time(self.leftFootContactTime)
        if hasattr(self, "right_foot_contact_monitor"):
            self.right_foot_contact_monitor.set_threshold_config(self.contact_threshold, self.contact_target_range)
            self.right_foot_contact_monitor.set_contact_time(self.rightFootContactTime)

    def clear_gait_history_ui(self):
        if hasattr(self, "cycle_confidence_label"):
            self.cycle_confidence_label.setText("周期置信度: 计算中...")
        if not self.recent_gait_labels:
            return
        default_titles = {
            "circle": "步态周期时长",
            "left_st": "左支撑相时间",
            "left_sw": "左摆动相时间",
            "right_st": "右支撑相时间",
            "right_sw": "右摆动相时间",
        }
        for key, label in self.recent_gait_labels.items():
            label.setText(f"{default_titles[key]}: 计算中...")

    def format_gait_value(self, value):
        try:
            return f"{float(value):.2f} s" if np.isfinite(float(value)) else "未知"
        except (TypeError, ValueError):
            return "未知"

    def flush_gait_records_if_needed(self):
        while len(self.all_gait_records) >= 50:
            records = self.all_gait_records[:50]
            filename = self.next_gait_auto_save_filename()
            self.write_gait_records_file(records, filename, f"自动保存步态周期 - 第 {self.gait_auto_save_index} 批")
            del self.all_gait_records[:50]
            self.gait_auto_save_index += 1
            self.status_bar.showMessage(f"已自动保存 50 个步态周期到: {filename}")

    def next_gait_auto_save_filename(self):
        if self.gait_session_timestamp is None:
            self.gait_session_timestamp = time.strftime("%Y%m%d_%H%M%S")
        return SAVE_DIR / f"gait_cycles_{self.gait_session_timestamp}_part{self.gait_auto_save_index:03d}.txt"

    def write_gait_records_file(self, records, filename, title):
        SAVE_DIR.mkdir(parents=True, exist_ok=True)
        with open(filename, "w", encoding="utf-8") as f:
            f.write(f"{title}\n")
            f.write("=" * 50 + "\n")
            self.write_gait_records_section(f, records)

    def write_gait_records_section(self, file_obj, records):
        if not records:
            file_obj.write("  暂无步态周期\n")
            return

        for index, record in enumerate(records, 1):
            file_obj.write(f"  周期 {index}\n")
            file_obj.write(f"    周期置信度: {record.get('cycle_confidence', 'unknown')}\n")
            file_obj.write(f"    周期来源: {record.get('cycle_source', 'unknown')} ({record.get('cycle_side', 'unknown')})\n")
            file_obj.write(f"    开始时间(北京时间): {self.format_beijing_time(record.get('st'))}\n")
            file_obj.write(f"    结束时间(北京时间): {self.format_beijing_time(record.get('ed'))}\n")
            file_obj.write(f"    步态周期时长: {self.format_seconds(record.get('circle'))}\n")
            file_obj.write(f"    左支撑相时间: {self.format_seconds(record.get('left_st'))}\n")
            file_obj.write(f"    左摆动相时间: {self.format_seconds(record.get('left_sw'))}\n")
            file_obj.write(f"    右支撑相时间: {self.format_seconds(record.get('right_st'))}\n")
            file_obj.write(f"    右摆动相时间: {self.format_seconds(record.get('right_sw'))}\n")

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
            filename = SAVE_DIR / f"gait_data_{timestamp}.txt"
            with open(filename, "w", encoding="utf-8") as f:
                f.write(f"步态分析数据 - {timestamp}\n")
                f.write("=" * 50 + "\n")
                f.write("人体参数:\n")
                for key, label, unit in BODY_FIELDS:
                    value = self.body_params_cm.get(key)
                    text = "empty" if value is None else f"{value:.2f}"
                    f.write(f"  {label}: {text} {unit}\n")
                f.write("关节角度:\n")
                f.write(f"  {self.lhip_label.text()}\n")
                f.write(f"  {self.rhip_label.text()}\n")
                f.write(f"  {self.lankle_label.text()}\n")
                f.write(f"  {self.rankle_label.text()}\n")
                f.write("距离参数:\n")
                f.write(f"  {self.heel_distance_label.text()}\n")
                f.write(f"  {self.foot_distance_label.text()}\n")
                f.write("剩余未自动保存的步态周期:\n")
                self.write_gait_records_section(f, self.all_gait_records)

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
        parameter_get.configure_gait_debug()
        if self.pose is not None:
            self.pose.close()
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self.releaseMoGe()
        event.accept()


class AnalysisWorker(QThread):
    """Capture and compute every frame; GUI polls a bounded latest-frame slot.

    Capture/MediaPipe have one owner during analysis. Snapshot copies contain
    ordinary Python/NumPy data, and this thread never touches a QWidget.
    """
    FOOT_CONTACT_HISTORY_MAX = GaitAnalysisApp.FOOT_CONTACT_HISTORY_MAX
    FOOT_CONTACT_MIN_HISTORY = GaitAnalysisApp.FOOT_CONTACT_MIN_HISTORY
    FOOT_CONTACT_CONFIRM_FRAMES = GaitAnalysisApp.FOOT_CONTACT_CONFIRM_FRAMES
    FOOT_RELEASE_CONFIRM_FRAMES = GaitAnalysisApp.FOOT_RELEASE_CONFIRM_FRAMES

    # Share the existing geometry and contact formulas without changing them.
    landmarks_to_fixed_depth_xyz = GaitAnalysisApp.landmarks_to_fixed_depth_xyz
    camera_intrinsics = GaitAnalysisApp.camera_intrinsics
    apply_body_constraints = GaitAnalysisApp.apply_body_constraints
    set_symmetric_pair = GaitAnalysisApp.set_symmetric_pair
    set_child_length = GaitAnalysisApp.set_child_length
    safe_unit = GaitAnalysisApp.safe_unit
    update_realtime_parameters = GaitAnalysisApp.update_realtime_parameters
    update_gait_buffers = GaitAnalysisApp.update_gait_buffers
    update_single_foot_contact_time = GaitAnalysisApp.update_single_foot_contact_time
    is_foot_contact_candidate = GaitAnalysisApp.is_foot_contact_candidate

    def __init__(self, app):
        super().__init__(app)
        self.cap, self.pose = app.cap, app.pose
        self.camera_is_file, self.source_fps = app.camera_is_file, app.source_fps
        self.body_params = app.body_params.copy()
        self.joint_z_offsets = np.array(app.joint_z_offsets, copy=True)
        self.s_w, self.s_h, self.fl = app.s_w, app.s_h, app.fl
        self.start_time = app.start_time
        self.left_heel_y, self.right_heel_y = [], []
        self.left_foot_y, self.right_foot_y = [], []
        self.sample_times = []
        self.dict_angles, self.dict_distances = {}, {}
        self.foot_contact_state = {
            side: {"history": [], "in_contact": False, "start_time": None,
                   "contact_frames": 0, "release_frames": 0}
            for side in ("left", "right")
        }
        self._stop_event = threading.Event()
        self._snapshot_lock = threading.Lock()
        self._geometry_config = (self.s_w, self.s_h, self.fl)
        self._latest_payload, self._version, self._pending_records = None, 0, []
        self._last_cycle_end = float("-inf")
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
            return self._latest_payload, self._version, records

    def run(self):
        begun = time.monotonic()
        fps_window, window_frames, processing_seconds = begun, 0, 0.0
        capture_fps = processing_fps = 0.0
        frame_index = 0
        try:
            while not self._stop_event.is_set():
                success, image = self.cap.read()
                if not success:
                    break
                captured_at = time.monotonic()
                timestamp = frame_index / self.source_fps if self.camera_is_file else captured_at - begun
                processing_begin = time.monotonic()
                # Same input preprocessing and the SAME Pose instance/config.
                rgb_image = cv2.cvtColor(cv2.flip(image, 1), cv2.COLOR_BGR2RGB)
                result = self.pose.process(rgb_image)
                contact_times = self.process_pose_frame(result, rgb_image, timestamp)
                self.sample_times.append(timestamp)
                if timestamp - self._last_gait_update >= 0.5:
                    self.process_gait_window()
                    self._last_gait_update = timestamp
                self.trim_gait_buffers(timestamp)
                processing_seconds += time.monotonic() - processing_begin
                window_frames += 1
                elapsed = time.monotonic() - fps_window
                if elapsed >= 1.0:
                    capture_fps = window_frames / elapsed
                    processing_fps = window_frames / max(processing_seconds, 1e-6)
                    fps_window, window_frames, processing_seconds = time.monotonic(), 0, 0.0
                payload = {"rgb": rgb_image, "landmarks": result.pose_landmarks,
                           "angles": self.dict_angles.copy(), "distances": self.dict_distances.copy(),
                           "contact_times": contact_times, "capture_fps": capture_fps,
                           "processing_fps": processing_fps}
                with self._snapshot_lock:
                    self._latest_payload = payload
                    self._version = frame_index + 1
                frame_index += 1
                if self.camera_is_file:
                    # Keep file playback on its media clock without skipping frames.
                    delay = begun + frame_index / self.source_fps - time.monotonic()
                    if delay > 0:
                        self._stop_event.wait(delay)
        except Exception as exc:
            self.error = str(exc)
        finally:
            try:
                self.process_gait_window(force=True)
            except Exception as exc:
                self.error = self.error or str(exc)

    def process_pose_frame(self, result, rgb_image, timestamp):
        with self._snapshot_lock:
            self.s_w, self.s_h, self.fl = self._geometry_config
        if result.pose_landmarks is None:
            for values in (self.left_heel_y, self.right_heel_y, self.left_foot_y, self.right_foot_y):
                values.append(float("nan"))
            for state in self.foot_contact_state.values():
                state.update(in_contact=False, start_time=None, contact_frames=0, release_frames=0)
            return 0.0, 0.0
        height, width = rgb_image.shape[:2]
        pose_xyz = self.landmarks_to_fixed_depth_xyz(result.pose_landmarks.landmark, width, height)
        pose_xyz = self.apply_body_constraints(pose_xyz)
        self.update_realtime_parameters(pose_xyz)
        self.update_gait_buffers(pose_xyz)
        contacts = []
        for side, heel, toe in (("left", PoseIndex.LEFT_HEEL, PoseIndex.LEFT_FOOT_INDEX),
                                ("right", PoseIndex.RIGHT_HEEL, PoseIndex.RIGHT_FOOT_INDEX)):
            foot_y = max(float(pose_xyz[heel][1]), float(pose_xyz[toe][1]))
            contacts.append(self.update_single_foot_contact_time(side, foot_y, self.start_time + timestamp))
        return tuple(contacts)

    def trim_gait_buffers(self, timestamp):
        # Bounded context even through prolonged occlusion or a static scene.
        cut = int(np.searchsorted(self.sample_times, timestamp - 8.0))
        if cut:
            for values in (self.sample_times, self.left_heel_y, self.right_heel_y, self.left_foot_y, self.right_foot_y):
                del values[:cut]

    def process_gait_window(self, force=False):
        if len(self.sample_times) < 8:
            return
        times = np.asarray(self.sample_times)
        signals = np.asarray((self.left_heel_y, self.right_heel_y, self.left_foot_y, self.right_foot_y))
        sampling_rate = self.source_fps
        if not self.camera_is_file:
            dt = float(np.median(np.diff(times)))
            if not np.isfinite(dt) or dt <= 0:
                return
            sampling_rate = 1 / dt
            grid = np.arange(times[0], times[-1] + dt * 0.01, dt)
            uniform = np.full((4, len(grid)), np.nan)
            for side, signal in enumerate(signals):
                for begin, end in parameter_get._finite_runs(np.isfinite(signal)):
                    if end - begin >= 2:
                        valid = (grid >= times[begin]) & (grid <= times[end - 1])
                        # A capture stall is an unknown interval, not a new step.
                        uniform[side, valid] = np.interp(grid[valid], times[begin:end], signal[begin:end])
                for index in np.flatnonzero(np.diff(times) > parameter_get.MAX_OCCLUSION_SECONDS):
                    uniform[side, (grid > times[index]) & (grid < times[index + 1])] = np.nan
            times, signals = grid, uniform
        if not force and len(times) < max(60, int(sampling_rate * 2.5)):
            return
        _, _, records = parameter_get.realtime_analysis(
            *signals, sampling_rate, self.start_time + float(times[0])
        )
        cutoff = self.start_time + float(times[-1]) - (0.0 if force else 0.25)
        accepted = []
        for record in records or []:
            if record["ed"] > cutoff:
                continue
            if record["st"] < self._last_cycle_end - 1e-6:
                parameter_get._debug("cycle_candidate", st=record["st"], ed=record["ed"],
                                     status="rejected", reason="already_finalized_or_overlap")
                continue
            self._last_cycle_end = record["ed"]
            accepted.append(record)
            parameter_get._debug("cycle_emitted", st=record["st"], ed=record["ed"],
                                 confidence=record["cycle_confidence"], force=force)
        with self._snapshot_lock:
            self._pending_records.extend(accepted)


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
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
