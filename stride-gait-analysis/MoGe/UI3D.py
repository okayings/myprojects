"""Independent 3D patient-view copy; UI3.0 and parameter3.0 stay untouched."""
import importlib.util
import json
import sys
import time
from pathlib import Path

# Initialize MediaPipe's native libraries before Qt WebEngine / torch on Windows.
import mediapipe
import numpy as np

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (QApplication, QCheckBox, QFileDialog, QGroupBox,
                             QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                             QMessageBox, QPushButton, QVBoxLayout)
from clinician_cycle_log import ClinicianCycleLog
from body_calibration import (BodyCalibration, MAX_CAPTURE_SECONDS,
                              TARGET_FRONTAL_FRAMES, frontal_pose, positive)

# Qt requires this before QApplication when an embedded browser is used.
QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
try:
    from patient3d import make_patient_window, configure_score_dialog
except ImportError as exc:
    raise SystemExit("三维副本需要安装界面组件：\n"
                     "venv\\Scripts\\python.exe -m pip install -r MoGe\\requirements_patient3d.txt\n"
                     f"{exc}") from exc

spec = importlib.util.spec_from_file_location("stride_ui3_legacy", Path(__file__).with_name("UI3.0.py"))
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)
legacy.SAVE_DIR = legacy.PROJECT_ROOT / "save" / "patient3d"


class AnalysisWorker3D(legacy.AnalysisWorker):
    """Keep the event detector intact; isolate optional body geometry."""
    def __init__(self, app):
        super().__init__(app)
        self.timing_only = bool(getattr(app, "timing_only", False))
        self._body_camera = getattr(app, "active_body_camera", None)
        self._body_camera_config = self._geometry_config
        # A calibration pose's per-joint depths are not walking joint depths.
        # Retain them on the owner for diagnosis, never apply them dynamically.
        self.joint_z_offsets = np.zeros(33, dtype=np.float32)

    def camera_intrinsics(self, width, height):
        camera = self._body_camera
        if (camera and (self.s_w, self.s_h, self.fl) == self._body_camera_config
                and abs(width / height - camera["aspect"]) < 1e-4):
            matrix = camera["normalized_intrinsics"]
            # The legacy projector uses integer pixel indices; MoGe uses centres.
            return (matrix[0][0] * width, matrix[1][1] * height,
                    matrix[0][2] * width - 0.5, matrix[1][2] * height - 0.5)
        return super().camera_intrinsics(width, height)

    def process_pose_frame(self, result, rgb_image):
        if not self.timing_only:
            return super().process_pose_frame(result, rgb_image)
        # No dummy body sizes or millimetre signals for missing measurements.
        # The original sagittal projection, source clock and detector are reused.
        for values in (self.left_heel_y, self.right_heel_y, self.left_foot_y, self.right_foot_y):
            values.append(float("nan"))
        height, width = rgb_image.shape[:2]
        projection = (self.project_gait_landmarks(result.pose_landmarks.landmark, width, height)
                      if result.pose_landmarks is not None else np.full(legacy.parameter_get.SAGITTAL_PROJECTION_COLUMNS, np.nan))
        self.gait_projection.append(projection)


legacy.AnalysisWorker = AnalysisWorker3D


class FixedSideStanceChart(legacy.StanceFeedbackChart):
    """Keep anatomical left/right positions; affected side is a label only."""
    def bars(self):
        values = self.pair or (None, None)
        return (("左足", values[0]), ("右足", values[1]))

    def plot_rect(self):
        plot = super().plot_rect()
        # Reserve the same top row with or without a marker, avoiding jumps.
        return legacy.QRectF(plot.left(), plot.top() + 34, plot.width(), max(1, plot.height() - 34))

    def set_feedback(self, pair, reference, affected_side, trial_mode=False):
        super().set_feedback(pair, reference, affected_side, trial_mode)
        if affected_side in ("left", "right"):
            self.setAccessibleDescription(self.accessibleDescription() +
                ("，左足为患侧" if affected_side == "left" else "，右足为患侧"))

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.affected_side not in ("left", "right"):
            return
        plot = self.plot_rect()
        x = plot.left() + plot.width() * (0.265 if self.affected_side == "left" else 0.735)
        painter = legacy.QPainter(self)
        painter.setRenderHint(legacy.QPainter.Antialiasing)
        painter.setPen(legacy.QPen(legacy.QColor("#90AD8A"), 1))
        painter.setBrush(legacy.QColor("#F2F7E9"))
        marker = legacy.QRectF(x - 21, 4, 42, 32)
        painter.drawRoundedRect(marker, 7, 7)
        font = legacy.make_ui_font(legacy.QFont.Bold)
        font.setPixelSize(26)
        painter.setFont(font)
        painter.setPen(legacy.QColor("#30564B"))
        painter.drawText(marker, Qt.AlignCenter, "患")
        painter.end()


legacy.StanceFeedbackChart = FixedSideStanceChart


class _MeasurementScheduling:
    """Opt this process out of background throttling only during measurement."""
    def __init__(self):
        self.saved = None

    def acquire(self):
        if self.saved is not None:
            return dict(applied=True, reason="already_active")
        if sys.platform != "win32":
            return dict(applied=False, reason="platform_default")
        try:
            import ctypes
            from ctypes import wintypes

            class PowerState(ctypes.Structure):
                _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                            ("StateMask", wintypes.ULONG)]

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.GetCurrentProcess.restype = wintypes.HANDLE
            for name in ("GetProcessInformation", "SetProcessInformation"):
                function = getattr(kernel, name)
                function.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
                function.restype = wintypes.BOOL
            handle = kernel.GetCurrentProcess()
            original = PowerState(1, 0, 0)
            if not kernel.GetProcessInformation(handle, 4, ctypes.byref(original), ctypes.sizeof(original)):
                return dict(applied=False, reason="query_failed", error=ctypes.get_last_error())
            # EXECUTION_SPEED=1, IGNORE_TIMER_RESOLUTION=4. Explicitly keep
            # normal execution speed and honor Qt's precise timers when this
            # two-window app loses foreground focus. No priority/affinity change.
            for mask in (5, 1):
                requested = PowerState(1, original.ControlMask | mask, original.StateMask & ~mask)
                if kernel.SetProcessInformation(handle, 4, ctypes.byref(requested), ctypes.sizeof(requested)):
                    self.saved = (kernel, handle, original)
                    return dict(applied=True, controlled_mask=mask,
                                previous_control=int(original.ControlMask), previous_state=int(original.StateMask))
            return dict(applied=False, reason="request_failed", error=ctypes.get_last_error())
        except (AttributeError, OSError) as exc:
            return dict(applied=False, reason=str(exc))

    def release(self):
        if self.saved is None:
            return True
        import ctypes
        kernel, handle, original = self.saved
        restored = bool(kernel.SetProcessInformation(handle, 4, ctypes.byref(original), ctypes.sizeof(original)))
        if restored:
            self.saved = None
        return restored


class GaitAnalysis3D(legacy.GaitAnalysisApp):
    # UI.py displays each processed frame. Do the same here, while preserving
    # the worker and its source timestamps; the former 50 ms gate halved FPS.
    VIDEO_REFRESH_SECONDS = 0.0

    def __init__(self):
        self._body_sources = {}
        self._body_camera = None
        self.active_body_camera = None
        self._body_calibration = None
        self._body_calibration_audit = None
        self._session_body_geometry = None
        self._active_reference_cycles = None
        self._training_reference_context = None
        self.body_video_source = ""
        self._capture_role = "gait"
        self._capture_key = None
        self._preview_camera = False
        self._camera_prompt_pending = False
        super().__init__()
        self._measurement_scheduling = _MeasurementScheduling()
        self.displayed_frame_count = 0
        self._display_monitor = None
        self._monitor_layout_timer = QTimer(self)
        self._monitor_layout_timer.setSingleShot(True)
        self._monitor_layout_timer.timeout.connect(self._resize_monitor_area)
        self._monitor_layout_timer.start(0)
        self.setWindowTitle("医生端 · 步态分析 · 三维患者端副本")
        for action in self.menuBar().actions():
            if action.text() == "打开患者游戏窗口":
                action.setText("打开三维患者窗口")
        score_action = self.menuBar().addAction("步行评分设置")
        score_action.triggered.connect(lambda: configure_score_dialog(self.patient_window.game, self))
        self._sync_input_controls()

    def _setup_body_parameter_panel(self, parent_layout):
        panel = super()._setup_body_parameter_panel(parent_layout)
        self.body_measurement_hint = QLabel("人体尺寸请正面测量或人工填写；身高请填写实测值。侧面视频用于步态训练。")
        self.body_measurement_hint.setWordWrap(True)
        self.body_measurement_hint.setStyleSheet("color:#526a60; font-size:15px;")
        panel.content_layout.insertWidget(1, self.body_measurement_hint)
        self.timing_only_box = QCheckBox("仅分析步态时间（无需填满人体参数）")
        self.timing_only_box.toggled.connect(self.validate_body_params)
        panel.content_layout.insertWidget(2, self.timing_only_box)
        self.body_view_warning = QLabel("人体参数建议正面测量；侧面测量保留为不准确估计。")
        self.body_view_warning.setWordWrap(True)
        self.body_view_warning.setStyleSheet("color:#a15c00; font-size:16px;")
        panel.content_layout.insertWidget(panel.content_layout.indexOf(self.body_measure_btn), self.body_view_warning)
        self.body_measure_btn.setText("人体参数测量")
        return panel

    def _setup_stance_feedback(self, parent_layout):
        panel = super()._setup_stance_feedback(parent_layout)
        self.support_window_box.setItemText(0, "前 5 个周期（滚动）")
        self.support_window_box.addItem("前 10 个周期（滚动）", 10)
        self.support_window_box.setAccessibleName("训练基准周期数")
        self.support_window_box.setToolTip("每个周期参考此前5或10个完整双侧观察周期的平均支撑时间，不含当前比较周期；独立于步行评分窗口")
        self.support_window_box.currentIndexChanged.connect(self._reference_window_changed)
        return panel

    def _chosen_reference_cycles(self):
        value = self.support_window_box.currentData() if hasattr(self, "support_window_box") else 5
        return int(value) if value in (5, 10) else 5

    @property
    def training_reference_cycles(self):
        return self._active_reference_cycles or self._chosen_reference_cycles()

    def _publish_reference_window(self):
        if hasattr(self, "patient_window"):
            bridge = self.patient_window.game.bridge
            bridge.state["reference_cycles"] = self.training_reference_cycles
            bridge.emit_event("training_reference", {"cycles": self.training_reference_cycles})
            self._publish_affected_side()

    def _publish_affected_side(self):
        if not hasattr(self, "patient_window"):
            return
        side = self.affected_side_box.currentData()
        bridge = self.patient_window.game.bridge
        if "affected_side" not in bridge.state or bridge.state["affected_side"] != side:
            bridge.state["affected_side"] = side
            bridge.emit_event("affected_side", {"side": side})

    def _reference_window_changed(self):
        if self.state != self.STATE_IDLE:
            blocked = self.support_window_box.blockSignals(True)
            self.support_window_box.setCurrentIndex(self.support_window_box.findData(self.training_reference_cycles))
            self.support_window_box.blockSignals(blocked)
        elif not self.observed_cycle_count:
            self._active_reference_cycles = None
            self._publish_reference_window()
        self._sync_control_reference_window()
        self.refresh_stance_feedback()

    def _sync_control_reference_window(self):
        if hasattr(self, "training_reference_box"):
            blocked = self.training_reference_box.blockSignals(True)
            self.training_reference_box.setCurrentIndex(
                self.training_reference_box.findData(self._chosen_reference_cycles()))
            self.training_reference_box.blockSignals(blocked)

    def _control_reference_window_changed(self):
        self.support_window_box.setCurrentIndex(
            self.support_window_box.findData(self.training_reference_box.currentData()))
        self._sync_control_reference_window()

    def refresh_stance_feedback(self):
        window = self.training_reference_cycles
        pair, reference, count = self.support_history.snapshot(window)
        self.stance_chart.set_feedback(pair, self.training_baseline, self.affected_side_box.currentData(),
                                       trial_mode=self.observed_cycle_count <= window or self.training_baseline is None)
        self.update_support_reference_label(reference, count, window)
        self._publish_affected_side()

    def update_support_reference_label(self, reference, count, window):
        window = self.training_reference_cycles
        if self._feedback_clock_unavailable and reference is None:
            text = "当前视频未提供可用的时间戳"
        elif self.training_baseline is None:
            text = f"尝试期 {min(self.observed_cycle_count, window)}/{window} · 每个周期实时反馈"
        else:
            text = f"前 {window} 周期滚动参考 {self.training_baseline:.2f} s · 合理范围 ±{legacy.SUPPORT_REFERENCE_TOLERANCE:.0%}"
        pending = self._chosen_reference_cycles()
        if self.state == self.STATE_IDLE and self.observed_cycle_count and pending != window:
            text += f" · 下次测量使用 {pending} 周期窗口"
        self.support_reference_label.setText(text)

    def _setup_control_panel(self, parent_layout):
        panel = super()._setup_control_panel(parent_layout)
        self.video_source_radio.setText("本地视频")
        self.camera_source_radio.setText("相机")
        self.video_input_panel = QGroupBox("视频选择")
        video_layout = QVBoxLayout(self.video_input_panel)
        self._video_path_fields = {}
        for key, label in (("gait", "步态视频选择"), ("body", "人体参数正面视频选择")):
            video_layout.addWidget(QLabel(label))
            row = QHBoxLayout()
            path = QLineEdit(self.video_source if key == "gait" else self.body_video_source)
            path.setReadOnly(True)
            path.setPlaceholderText("请选择本地视频")
            button = QPushButton("选择文件…")
            button.clicked.connect(lambda checked=False, role=key: self.choose_video(role))
            row.addWidget(path, 1)
            row.addWidget(button)
            video_layout.addLayout(row)
            self._video_path_fields[key] = path
        panel.layout().insertWidget(1, self.video_input_panel)
        note = QLabel("请确认两段视频属于同一患者；更换患者后请重新填写或测量人体参数。")
        note.setWordWrap(True)
        note.setStyleSheet("font-size:15px; color:#526a60;")
        video_layout.addWidget(note)
        self.camera_input_panel = QGroupBox("相机操作")
        camera_layout = QVBoxLayout(self.camera_input_panel)
        row = QHBoxLayout()
        row.addWidget(QLabel("相机编号"))
        self.camera_index_box = legacy.QSpinBox()
        self.camera_index_box.setRange(0, 15)
        self.camera_index_box.setValue(self.camera_source)
        self.camera_index_box.valueChanged.connect(self.on_camera_index_changed)
        row.addWidget(self.camera_index_box)
        camera_layout.addLayout(row)
        self.camera_body_btn = QPushButton("1. 进入人体参数测量")
        self.camera_body_btn.clicked.connect(self.enter_camera_body_setup)
        self.camera_gait_btn = QPushButton("2. 开始步态采集")
        self.camera_gait_btn.clicked.connect(self.start_analysis)
        camera_layout.addWidget(self.camera_body_btn)
        camera_layout.addWidget(self.camera_gait_btn)
        panel.layout().insertWidget(2, self.camera_input_panel)
        reference_row = QHBoxLayout()
        reference_row.addWidget(QLabel("支撑参考窗口（滚动）"))
        self.training_reference_box = legacy.QComboBox()
        self.training_reference_box.addItem("前 5 个周期（滚动）", 5)
        self.training_reference_box.addItem("前 10 个周期（滚动）", 10)
        self.training_reference_box.setToolTip("开始前选择窗口长度，测量中窗口长度固定、参考值逐周期更新；结束后更改用于下一次测量。与步行评分窗口独立。")
        self.training_reference_box.currentIndexChanged.connect(self._control_reference_window_changed)
        reference_row.addWidget(self.training_reference_box, 1)
        panel.layout().insertLayout(3, reference_row)
        self._sync_control_reference_window()
        self._sync_input_controls()
        return panel

    def _sync_input_controls(self):
        if not hasattr(self, "video_input_panel"):
            return
        self.video_input_panel.setVisible(self.camera_is_file)
        self.camera_input_panel.setVisible(not self.camera_is_file)
        self.camera_gait_btn.setEnabled(self.state == self.STATE_IDLE and self.body_params_ready)
        self.auto_measure_radio.setText("视频测量" if self.camera_is_file else "相机测量")
        self.manual_measure_radio.setText("人工填写")
        for role, field in self._video_path_fields.items():
            value = self.video_source if role == "gait" else self.body_video_source
            field.setText(value)
            field.setToolTip(value)

    def choose_video(self, role):
        path, _ = QFileDialog.getOpenFileName(self, "选择步态视频" if role == "gait" else "选择人体参数正面视频",
                                             str(legacy.PROJECT_ROOT), "视频文件 (*.mp4 *.avi *.mov *.mkv *.wmv);;所有文件 (*)")
        return self.set_video_path(role, path) if path else False

    def set_video_path(self, role, path):
        if self.state != self.STATE_IDLE or role not in ("gait", "body"):
            return False
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            self.status_bar.showMessage("视频文件不存在，原选择保持不变")
            return False
        probe = legacy.cv2.VideoCapture(str(candidate))
        try:
            readable = probe.isOpened() and probe.read()[0]
        finally:
            probe.release()
        if not readable:
            self.status_bar.showMessage("视频无法读取，原选择保持不变")
            return False
        if role == "gait":
            self.video_source = str(candidate.resolve())
        else:
            self.body_video_source = str(candidate.resolve())
        self._sync_input_controls()
        self.status_bar.showMessage("步态视频已选择" if role == "gait" else "人体参数视频已选择；建议使用同一患者的正面视频")
        return True

    def _source_for_role(self, role):
        if not self.camera_is_file:
            return self.camera_source
        return self.body_video_source if role == "body" else self.video_source

    def open_capture(self):
        source = self._source_for_role(self._capture_role)
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self.cap = legacy.cv2.VideoCapture(source) if source != "" else None
        opened = self.cap is not None and self.cap.isOpened()
        reported = float(self.cap.get(legacy.cv2.CAP_PROP_FPS)) if opened else 0.0
        self.source_fps = reported if positive(reported) else 30.0
        self._capture_key = (self.camera_is_file, str(source)) if opened else None
        return opened

    def _ensure_capture_for(self, role):
        self._capture_role = role
        key = (self.camera_is_file, str(self._source_for_role(role)))
        if self.cap is not None and self.cap.isOpened() and self._capture_key == key:
            return True
        return self.open_capture()

    def _reset_pose_session(self):
        # Independent clips must not inherit a previous clip's tracking ROI.
        # The existing initMediaPipe() recreates exactly the same model/config.
        if self.pose is not None:
            self.pose.close()
        self.pose = None

    def set_input_source_enabled(self, enabled):
        super().set_input_source_enabled(enabled)
        for name in ("video_input_panel", "camera_input_panel"):
            if hasattr(self, name):
                getattr(self, name).setEnabled(enabled)

    def on_input_source_changed(self):
        if self.state != self.STATE_IDLE:
            return
        was_file = self.camera_is_file
        self.camera_is_file = self.video_source_radio.isChecked()
        self._preview_camera = False
        self.timer.stop()
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self._capture_key = None
        self._capture_role = "gait"
        self._sync_input_controls()
        if not self.camera_is_file and was_file and not self._camera_prompt_pending:
            self._camera_prompt_pending = True
            QTimer.singleShot(0, self._show_camera_entry)
        else:
            self.status_bar.showMessage("本地视频模式：人体测量与步态分析分别读取对应视频")

    def _camera_entry_choice(self):
        box = QMessageBox(self)
        box.setWindowTitle("相机输入：人体参数准备")
        box.setText("是否先准备人体参数？可选择人工填写或相机测量。暂时跳过后，仅分析步态时间与游戏反馈。")
        enter = box.addButton("进入人体参数测量", QMessageBox.AcceptRole)
        skip = box.addButton("暂时跳过", QMessageBox.RejectRole)
        box.exec_()
        return "body" if box.clickedButton() is enter else "skip" if box.clickedButton() is skip else None

    def on_camera_index_changed(self, value):
        if self.state != self.STATE_IDLE:
            return
        previewing = self._preview_camera
        self._preview_camera = False
        self.timer.stop()
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self._capture_key = None
        self.camera_source = value
        if previewing and not self.camera_is_file:
            self._start_camera_preview()

    def _show_camera_entry(self):
        self._camera_prompt_pending = False
        if self.camera_is_file or self.state != self.STATE_IDLE:
            return
        choice = self._camera_entry_choice()
        if choice == "body":
            self.enter_camera_body_setup()
        elif choice == "skip":
            self.timing_only_box.setChecked(True)
            self.body_parameter_panel.set_expanded(False)
            opened = self._start_camera_preview()
            self.status_bar.showMessage("已暂时跳过人体参数，当前仅时间模式；点击开始步态采集" if opened else
                                        "已跳过人体参数；相机打开失败，请检查连接或选择正确编号")

    def _start_camera_preview(self):
        if not self._ensure_capture_for("body"):
            self.status_bar.showMessage("相机打开失败；仍可人工填写参数，请检查相机连接")
            return False
        self._preview_camera = True
        self.timer.start(30)
        return True

    def enter_camera_body_setup(self):
        if self.state != self.STATE_IDLE or self.camera_is_file:
            return
        self.body_parameter_panel.show()
        self.body_parameter_panel.set_expanded(True)
        opened = self._start_camera_preview()
        self.status_bar.showMessage("请选择人工填写或相机测量；相机测量请正对镜头，再点击人体参数测量" if opened else
                                    "相机打开失败，仍可人工填写；请检查连接或选择正确相机编号")
        QTimer.singleShot(0, lambda: self.left_scroll.ensureWidgetVisible(self.body_parameter_panel, 0, 8))

    @property
    def timing_only(self):
        return hasattr(self, "timing_only_box") and self.timing_only_box.isChecked()

    def validate_body_params(self):
        self.update_body_skeleton_params()
        complete = all(positive(self.body_params_cm.get(key)) for key, *_ in legacy.BODY_FIELDS)
        self.body_params_ready = bool(self.timing_only or complete)
        if self.state == self.STATE_IDLE:
            self.start_btn.setEnabled(self.body_params_ready)
            if hasattr(self, "camera_gait_btn"):
                self.camera_gait_btn.setEnabled(self.body_params_ready)
        if hasattr(self, "body_measurement_hint"):
            missing = sum(not positive(self.body_params_cm.get(key)) for key, *_ in legacy.BODY_FIELDS)
            self.body_measurement_hint.setText(
                "仅时间模式：直接反馈周期、支撑时间和游戏；角度及厘米距离暂不计算。"
                if self.timing_only else
                f"人体尺寸请正面测量或人工填写；身高用实测值。待填写 {missing} 项；自动尺寸为估计值。")
            self.body_skeleton_widget.setToolTip("\n".join(
                f"{label}：{'人工填写' if self._body_sources.get(key) == 'manual' else '侧面估计不准确，请正面测量' if self._body_sources.get(key) == 'automatic_side' else '自动估计，需核对' if self._body_sources.get(key) == 'automatic' else '未测量'}"
                for key, label, _ in legacy.BODY_FIELDS))
        return self.body_params_ready

    def read_body_params_from_fields(self):
        if not self.timing_only:
            return super().read_body_params_from_fields()
        return {key: float(self.body_params_cm[key]) * 10 if positive(self.body_params_cm.get(key)) else None
                for key, *_ in legacy.BODY_FIELDS}

    def fill_body_parameter_fields(self, params):
        self._body_sources.update({key: "manual" for key, value in params.items() if positive(value)})
        super().fill_body_parameter_fields(params)

    def prompt_body_param(self, key):
        value, accepted = QInputDialog.getDouble(
            self, "填写实测人体尺寸", f"{self.body_field_label(key)} (cm):",
            self.body_params_cm.get(key) or 0.0, 0.001, 10000.0, 2)
        if accepted:
            self.body_params_cm[key] = value
            self._body_sources[key] = "manual"
            # Editing a length does not erase unrelated camera/pose diagnostics.
            self.validate_body_params()

    def _body_source_key(self):
        return str(Path(self._source_for_role(self._capture_role)).resolve()) if self.camera_is_file else f"camera:{self.camera_source}"

    def _camera_controls_enabled(self, enabled):
        for widget in (self.sw_spin, self.sh_spin, self.fl_spin, self.timing_only_box,
                       self.support_window_box, self.training_reference_box):
            widget.setEnabled(enabled)

    def update_sensor_params(self):
        super().update_sensor_params()
        self._body_camera = None

    def update_fl(self, value):
        super().update_fl(value)
        self._body_camera = None

    def start_body_measurement(self):
        if not self.auto_measure_radio.isChecked() or self.state != self.STATE_IDLE:
            return
        if self.camera_is_file and not self.body_video_source and not self.choose_video("body"):
            return
        self._preview_camera = False
        self.timer.stop()
        if not self._ensure_capture_for("body"):
            self.status_bar.showMessage("人体参数输入源无法打开，请重新选择视频或检查相机")
            return
        self._reset_pose_session()
        self._body_calibration = BodyCalibration(allow_side=True)
        self._body_camera = None
        super().start_body_measurement()
        if self.state == self.STATE_BODY_MEASURING:
            self._camera_controls_enabled(False)
            self.auto_measure_radio.setEnabled(False)
            self.manual_measure_radio.setEnabled(False)
            self.stop_btn.setEnabled(True)
            self.status_bar.showMessage(f"请正对镜头测量；侧面功能保留但数据不准确，最多{MAX_CAPTURE_SECONDS:g}秒；停止可提前结束")

    def update_frame(self):
        if self.state == self.STATE_IDLE and self._preview_camera:
            success, image = self.cap.read() if self.cap is not None else (False, None)
            if success:
                self.display_rgb_image(legacy.cv2.cvtColor(legacy.cv2.flip(image, 1), legacy.cv2.COLOR_BGR2RGB))
            else:
                self.timer.stop()
                self._preview_camera = False
                self.status_bar.showMessage("相机预览中断，请检查连接")
            return
        if self.state != self.STATE_BODY_MEASURING:
            return super().update_frame()
        if self.cap is None or not self.cap.isOpened():
            self.finish_body_measurement()
            return
        success, image = self.cap.read()
        if not success:
            self.finish_body_measurement()
            return
        image = legacy.cv2.cvtColor(legacy.cv2.flip(image, 1), legacy.cv2.COLOR_BGR2RGB)
        self.handle_body_measurement_frame(image)

    def collect_body_measurement_frame(self, rgb_image):
        result = self.pose.process(rgb_image)
        landmarks = result.pose_landmarks.landmark if result.pose_landmarks else None
        height, width = rgb_image.shape[:2]
        frontal, message, torso = frontal_pose(landmarks, width, height)
        side = not frontal and torso is not None
        if side:
            self.body_view_warning.setText("当前人体测量为侧面，数据不准确，请转到正面测量。")
        elif frontal:
            self.body_view_warning.setText("当前人体测量为正面；自动尺寸仍为估计，需人工核对。")
        else:
            self.body_view_warning.setText(message)
        if not frontal and not (side and self._body_calibration.allow_side):
            self._body_calibration.attempts += 1
            self._body_calibration.last_message = message
            return
        try:
            output = self.model.MoGeV2_output(rgb_image)
            fields = {key: output[key].detach().cpu().numpy() for key in ("depth", "intrinsics", "mask") if key in output}
            self._body_calibration.observe(landmarks, fields, width, height)
        except Exception as exc:
            self._body_calibration.attempts += 1
            self._body_calibration.last_message = "深度计算失败，当前帧未录入"
            legacy.parameter_get._debug("body_calibration_frame_failed", reason=str(exc))

    def handle_body_measurement_frame(self, rgb_image):
        self.collect_body_measurement_frame(rgb_image)
        count = self._body_calibration.valid_frames
        message = self._body_calibration.last_message
        self.display_rgb_image_with_notice(rgb_image, f"{message}  {count}/{TARGET_FRONTAL_FRAMES}")
        if count >= TARGET_FRONTAL_FRAMES or time.monotonic() - self.measurement_start_time >= MAX_CAPTURE_SECONDS:
            self.finish_body_measurement()

    def finish_body_measurement(self):
        self.timer.stop()
        self.releaseMoGe()
        self.state = self.STATE_IDLE
        self.set_input_source_enabled(True)
        self.auto_measure_radio.setEnabled(True)
        self.manual_measure_radio.setEnabled(True)
        self.body_measure_btn.setEnabled(self.auto_measure_radio.isChecked())
        self.manual_fill_btn.setEnabled(self.manual_measure_radio.isChecked())
        self.stop_btn.setEnabled(False)
        self.record_btn.setEnabled(True)
        self._camera_controls_enabled(True)
        snapshot = self._body_calibration.snapshot()
        applied = []
        for key, value in snapshot["parameters_mm"].items():
            if positive(value) and self._body_sources.get(key) != "manual":
                self.body_params_cm[key] = value / 10.0
                self._body_sources[key] = "automatic_side" if snapshot["view"] == "side" else "automatic"
                applied.append(key)
            elif not positive(value) and self._body_sources.get(key) in ("automatic", "automatic_side"):
                self.body_params_cm[key] = None
                self._body_sources.pop(key, None)
        if snapshot["normalized_intrinsics"] is not None:
            width, height = snapshot["image_size"]
            self._body_camera = dict(normalized_intrinsics=snapshot["normalized_intrinsics"],
                                     aspect=width / height, source=self._body_source_key(),
                                     controls=[self.s_w, self.s_h, self.fl])
        self._body_calibration_audit = {**snapshot, "applied_fields": applied,
                                        "input_source": self._body_source_key(),
                                        "static_joint_depth_used": False}
        # Keep bone dimensions separate from acquisition-pose depth offsets.
        self.body_params = {key: self.body_params_cm[key] * 10 if positive(self.body_params_cm.get(key)) else None
                            for key, *_ in legacy.BODY_FIELDS}
        self.validate_body_params()
        self.body_view_warning.setText("当前人体测量为侧面，数据不准确，请转到正面测量。"
                                       if snapshot["view"] == "side" else "当前为正面人体估计，请人工核对尺寸。"
                                       if snapshot["view"] == "frontal" else "未取得可用人体测量，请调整站位或人工填写。")
        self.status_bar.showMessage("侧面测量完成，数据不准确，请转到正面测量；人工值保留。" if snapshot["view"] == "side" else
            f"正面样本 {snapshot['frontal_frames']} 帧，更新 {len(applied)} 项估计尺寸；人工值保留，身高及空项请填写。"
            if snapshot["frontal_frames"] else
            "未得到可用正面样本，人工尺寸保留；请正面重测、人工填写，或选择仅分析步态时间。")
        if self.cap is not None and self.cap.isOpened():
            self.cap.release()
        self._capture_key = None
        self._capture_role = "gait"
        self._sync_input_controls()

    def _setup_distance_panel(self, parent_layout):
        super()._setup_distance_panel(parent_layout)
        self._distance_stretch = parent_layout.stretch(parent_layout.count() - 1)
        self._hidden_distance_panel = parent_layout.takeAt(parent_layout.count() - 1).widget()
        self._hidden_distance_panel.setParent(self)
        self._hidden_distance_panel.hide()

    def _setup_gait_parameters(self, parent_layout):
        super()._setup_gait_parameters(parent_layout)
        weight = self._distance_stretch + parent_layout.stretch(parent_layout.count() - 1)
        self._hidden_gait_panel = parent_layout.takeAt(parent_layout.count() - 1).widget()
        self._hidden_gait_panel.setParent(self)
        self._hidden_gait_panel.hide()
        # Keep the old labels for the unchanged calculation/export API.
        self._baseline_monitor_panels = (parent_layout.itemAt(0).widget(),
                                        self._hidden_distance_panel, self._hidden_gait_panel)
        self._baseline_monitor_panels[0].setTitle("关节角度（估计，度）")
        self._monitor_layout = parent_layout
        self.cycle_log = ClinicianCycleLog(tolerance=legacy.SUPPORT_REFERENCE_TOLERANCE)
        parent_layout.addWidget(self.cycle_log, weight)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "_monitor_layout_timer"):
            self._monitor_layout_timer.start(0)

    def _resize_monitor_area(self):
        layout = self.video_label.parentWidget().layout()
        monitor_index = next(index for index in range(layout.count())
                             if layout.itemAt(index).layout() is self._monitor_layout)
        margins = layout.contentsMargins()
        width = max(1, self.video_label.parentWidget().width() - margins.left() - margins.right())
        column_width = int((width - self._monitor_layout.spacing() * 2) / 3)
        old_monitor_height = max(panel.heightForWidth(column_width) if panel.hasHeightForWidth()
                                 else panel.sizeHint().height() for panel in self._baseline_monitor_panels)
        available = (self.video_label.parentWidget().height() - margins.top() - margins.bottom()
                     - layout.itemAt(0).sizeHint().height() - layout.spacing() * (layout.count() - 1))
        old_video_height = max(0, available - old_monitor_height)
        video_height = max(self.video_label.minimumHeight(), round(old_video_height * .90))
        layout.setStretch(layout.indexOf(self.video_label), video_height)
        layout.setStretch(monitor_index, max(1, available - video_height))

    def reset_analysis_data(self):
        self._active_reference_cycles = self._chosen_reference_cycles()
        self._training_reference_context = None
        super().reset_analysis_data()
        self._publish_reference_window()
        self.cycle_log.reset()
        self._session_body_geometry = None

    def start_analysis(self):
        scheduling = None
        if self.state == self.STATE_IDLE:
            self._preview_camera = False
            self.timer.stop()
            if not self._ensure_capture_for("gait"):
                self.status_bar.showMessage("步态输入源无法打开，请选择步态视频或检查相机")
                return
            self._reset_pose_session()
            self.displayed_frame_count = 0
            self._display_monitor = None
            scheduling = self._measurement_scheduling.acquire()
            camera = self._body_camera
            self.active_body_camera = (camera if camera and camera["source"] == self._body_source_key()
                                       and camera["controls"] == [self.s_w, self.s_h, self.fl] else None)
        try:
            super().start_analysis()
        finally:
            if self.state != self.STATE_ANALYZING:
                self._measurement_scheduling.release()
        if self.state == self.STATE_ANALYZING:
            self._camera_controls_enabled(False)
            # begin_session() resets the bridge; publish the frozen window again.
            self._publish_reference_window()
            self._session_body_geometry = json.loads(json.dumps({
                "timing_only": self.timing_only, "field_sources": self._body_sources,
                "parameters_mm": self.body_params, "camera": self.active_body_camera,
                "source": self._body_source_key(), "static_joint_depth_used": False,
                "gait_video": self.video_source if self.camera_is_file else None,
                "body_video": self.body_video_source if self.camera_is_file else None,
                "training_reference_cycles": self.training_reference_cycles,
                "calibration": self._body_calibration_audit}, ensure_ascii=False, allow_nan=False))
            self.timer.setTimerType(Qt.PreciseTimer)
            self.timer.setInterval(15)
            if scheduling is not None:
                legacy.parameter_get._debug("measurement_scheduling", **scheduling)
            legacy.parameter_get._debug("body_geometry_mode", timing_only=self.timing_only,
                                        static_joint_depth_used=False,
                                        intrinsics_source="not_used" if self.timing_only else
                                        "moge_estimate" if self.active_body_camera else "camera_controls",
                                        field_sources=self._body_sources)
            if self.timing_only:
                for label in (self.lhip_label, self.rhip_label, self.lankle_label, self.rankle_label,
                              self.lshoulder_x_label, self.rshoulder_x_label, self.lshoulder_y_label,
                              self.rshoulder_y_label, self.lwrist_label, self.rwrist_label,
                              self.heel_distance_label, self.foot_distance_label):
                    label.setText(label.text().split(':')[0] + ': —')
            self.status_bar.showMessage("步态时间与游戏实时反馈中；未计算角度和厘米距离" if self.timing_only else
                                        "步态测量中；人体尺寸和角度为估计，固定姿态深度已停用")

    def stop_analysis(self):
        if self.state == self.STATE_BODY_MEASURING:
            self.finish_body_measurement()
            return
        super().stop_analysis()
        if self.state == self.STATE_IDLE:
            self._camera_controls_enabled(True)
            if not self._measurement_scheduling.release():
                legacy.parameter_get._debug("measurement_scheduling_restore_failed")

    def handle_analysis_frame(self, rgb_image):
        super().handle_analysis_frame(rgb_image)
        now = time.monotonic()
        self.displayed_frame_count += 1
        if self._display_monitor is None:
            self._display_monitor = dict(start=now, last=now, frames=0, peak=0.0)
            return
        monitor = self._display_monitor
        monitor["peak"] = max(monitor["peak"], now - monitor["last"])
        monitor["last"] = now
        monitor["frames"] += 1
        elapsed = now - monitor["start"]
        if elapsed >= 1.0:
            legacy.parameter_get._debug("ui_display_performance", display_fps=monitor["frames"] / elapsed,
                                        frames_displayed=self.displayed_frame_count,
                                        frames_processed=self.analysis_frame_count,
                                        capture_fps=self.capture_fps, processing_fps=self.processing_fps,
                                        max_display_interval_ms=monitor["peak"] * 1000)
            monitor.update(start=now, frames=0, peak=0.0)

    def accept_gait_records(self, records):
        previous = len(self.quality_history)
        super().accept_gait_records(records)
        self.patient_window.game.accept_score_records(records, self.start_time)
        self.cycle_log.append_records(self.quality_history[previous:], self.start_time,
                                      reference_records=self.feedback_history)

    def accept_feedback_records(self, records):
        # Same observation / phase pipeline as UI3.0, with a session-local N.
        if self._active_reference_cycles is None:
            self._active_reference_cycles = self._chosen_reference_cycles()
        window = self.training_reference_cycles
        feedback_updated = False
        for record in sorted(records or [], key=lambda item: item["st"]):
            if record["cycle_id"] in self.seen_feedback_ids:
                continue
            self.seen_feedback_ids.add(record["cycle_id"])
            # Take the previous window BEFORE appending the cycle being judged.
            # This also preserves all N samples when the bounded deque is full.
            _, previous_reference, previous_count = self.support_history.snapshot(window)
            if not self.support_history.append(record):
                continue
            count = self.observed_cycle_count + 1
            if count == window:
                _, self.training_baseline, _ = self.support_history.snapshot(window)
            elif count > window:
                self.training_baseline = previous_reference if previous_count == window else None
            else:
                self.training_baseline = None
            first = max(1, count - window) if count > window else 1
            last = count - 1 if count > window else count
            context = {"mode": "rolling_previous_cycles", "cycles": window,
                       "baseline_seconds": self.training_baseline,
                       "sample_count": min(count, window),
                       "first_observed_cycle": first, "last_observed_cycle": last,
                       "includes_current_cycle": count <= window, "trial": count <= window}
            self._training_reference_context = context
            record = {**record, "support_reference": context}
            self.all_gait_records.append(record)
            self.feedback_history.append(record)
            self.latest_valid_gait = record
            self.observed_cycle_count += 1
            self.add_gait_average("circle", record["circle"])
            for side in ("left", "right"):
                phase = record["foot_phases"][side]
                self.add_gait_average(side + "_st", phase["stance_seconds"])
                self.add_gait_average(side + "_sw", phase.get("swing_seconds"))
            if self.training_baseline is not None:
                event = "training_baseline_established" if count == window else "training_baseline_updated"
                legacy.parameter_get._debug(event, cycles=window,
                    baseline_seconds=self.training_baseline,
                    source="previous_observed_bilateral_cycles", reference_context=context)
            self.refresh_stance_feedback()
            legacy.parameter_get._debug("cycle_feedback_displayed", cycle_id=record["cycle_id"],
                count=self.observed_cycle_count, trial=self.observed_cycle_count <= window,
                reference_cycles=window, baseline_seconds=self.training_baseline,
                reference_context=context,
                left_seconds=record["foot_phases"]["left"]["stance_seconds"],
                right_seconds=record["foot_phases"]["right"]["stance_seconds"])
            if self.state == self.STATE_ANALYZING:
                self.patient_window.game.accept_cycle(record, self.training_baseline)
            feedback_updated = True
        if (feedback_updated and self.state == self.STATE_ANALYZING and not self._stopping
                and self.patient_window.isVisible()):
            reference = self.training_baseline if self.observed_cycle_count > window else None
            self.patient_cue.show_for_cycle(self.stance_chart.pair, reference)
        self.update_gait_summary()
        self.flush_gait_records_if_needed()
        if feedback_updated:
            self.cycle_log.update_cycle_references(self.feedback_history)
        self.cycle_log.set_reference(self.training_baseline)

    def write_realtime_cycle_log_section(self, file_obj):
        self.cycle_log.write_section(file_obj)

    def write_other_output_section(self, file_obj):
        legacy.GaitAnalysisApp.write_other_output_section(self, file_obj)
        self.patient_window.game.write_score_summary(file_obj)
        file_obj.write("\n人体标定与几何计算:\n")
        # Save measurement-time inputs even if the operator edits fields later.
        data = self._session_body_geometry or {"timing_only": self.timing_only,
                                  "training_reference_cycles": self.training_reference_cycles,
                                  "field_sources": self._body_sources,
                                  "camera": self.active_body_camera,
                                  "static_joint_depth_used": False,
                                  "calibration": self._body_calibration_audit}
        data = {**data, "affected_side": self.affected_side_box.currentData(),
                "training_reference": {"cycles": self.training_reference_cycles,
                "baseline_seconds": self.training_baseline, "observed_cycles": self.observed_cycle_count,
                "ready": self.training_baseline is not None, "source": "previous_observed_bilateral_cycles",
                "mode": "rolling_previous_cycles", "latest_window": self._training_reference_context,
                "cycle_references": [{"cycle_id": record["cycle_id"], **record["support_reference"]}
                                     for record in self.feedback_history if "support_reference" in record]}}
        file_obj.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n")

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            self._measurement_scheduling.release()
            self.patient_window.game.shutdown()


legacy.PatientGameWindow = lambda doctor: make_patient_window(doctor, legacy)


def main():
    if "--preview" in sys.argv:
        app = QApplication(sys.argv)
        window = make_patient_window(None, legacy)
        window.setWindowTitle("三维患者端外观预览 · 未连接测量")
        window.game.bridge.state["preview"] = True
        app.aboutToQuit.connect(window.game.shutdown)
        window.show()
        sys.exit(app.exec_())
    legacy.GaitAnalysisApp = GaitAnalysis3D
    legacy.main()


if __name__ == "__main__":
    main()
