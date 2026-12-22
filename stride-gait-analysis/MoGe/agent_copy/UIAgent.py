"""Optional coach entry point. Existing UI3D and gait algorithms are reused intact."""
import json
import sys
import time
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path

# UI3D deliberately initializes MediaPipe before Qt WebEngine/native dependencies.
sys.path.append(str(Path(__file__).resolve().parents[1]))
import UI3D as base
from PyQt5.QtCore import QIODevice, QObject, QProcess, QProcessEnvironment, QSaveFile, QTimer, Qt, pyqtSignal
from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QFrame, QGroupBox,
                             QHBoxLayout, QLabel, QLineEdit, QPushButton, QPlainTextEdit, QScrollArea,
                             QToolButton, QVBoxLayout, QSpinBox, QWidget)
from rehab_credentials import DATA_DIR, ROOT, save_key, save_model, settings
from rehab_memory import MAX_RECENT_CYCLES, REVIEW_PROMPT, compact_cycle, identity
from rehab_training import TrainingSession, TrainingJournal, training_config, number, FEEDBACK_LABELS
from rehab_patient import install_patient_feedback
from PyQt5.QtWebEngineWidgets import QWebEngineProfile


class CoachClient(QObject):
    response = pyqtSignal(dict)
    problem = pyqtSignal(str)
    REQUEST_TIMEOUT_MS = 40000
    RECOVERABLE_COMMANDS = frozenset({"sync_journal", "training_reviews", "approve_training_review", "approve_next_duration"})
    RECOVERABLE_TURNS = frozenset({"clinician_note", "session_end"})

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(lambda: self.process.readAllStandardError())
        self.process.errorOccurred.connect(self._process_error)
        self.process.finished.connect(self._finished)
        self.buffer = b""
        self.pending = deque()
        self.inflight = None
        self.ready = False
        self.closed = False
        self._timed_out = False
        self._restart_attempted = False
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self._timeout)

    def submit(self, command):
        if self.closed:
            return False
        item = {**command, "request_id": uuid.uuid4().hex}
        if "_wire_payload" in item:
            raise ValueError("reserved coach request field")
        # Freeze at submission: session intervals can change while this request waits.
        # Validate before coalescing so bad input cannot evict an accepted request.
        payload = (json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        item = json.loads(payload)
        item["_wire_payload"] = payload
        # Keep the freshest trend snapshot, never a backlog of obsolete coaching.
        if item.get("trigger") == "cycles":
            self.pending = deque(p for p in self.pending if p.get("trigger") != "cycles")
        if item.get("command") == "sync_journal":
            self.pending = deque(p for p in self.pending if not (p.get("command") == "sync_journal"
                and p.get("patient") == item.get("patient") and p.get("session") == item.get("session")))
        if len(self.pending) >= 8:
            self.problem.emit("教练请求较多，请稍后重试；即时反馈继续运行")
            return False
        needs_worker = self.process.state() == QProcess.NotRunning
        if needs_worker and not self.pending:
            self._restart_attempted = False
        self.pending.append(item)
        if needs_worker and not self._start_worker():
            return False
        self._send()
        return True

    def _start_worker(self):
        executable = ROOT / "venv" / "coach" / "Scripts" / "python.exe"
        if not executable.is_file():
            self.pending.clear()
            self.problem.emit("尚未安装教练独立环境，请按 docs/rehab_agent_workflow.md 安装")
            return False
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("PYTHONIOENCODING", "utf-8")
        environment.insert("PYTHONUNBUFFERED", "1")
        environment.insert("LANGSMITH_TRACING", "false")
        environment.insert("LANGCHAIN_TRACING_V2", "false")
        self.process.setProcessEnvironment(environment)
        self.process.setWorkingDirectory(str(ROOT))
        self.deadline.start(self.REQUEST_TIMEOUT_MS)
        self.process.start(str(executable), [str(Path(__file__).with_name("rehab_agent.py")), "--serve"])
        return True

    def _send(self):
        if not self.ready or self.inflight is not None or not self.pending or self.process.state() != QProcess.Running:
            return
        self.deadline.start(self.REQUEST_TIMEOUT_MS)
        if self.process.write(self.pending[0]["_wire_payload"]) < 0:
            return
        item = self.pending.popleft()
        item.pop("_wire_payload")
        self.inflight = {**item, "_sent_at": time.monotonic()}

    def _read(self):
        chunk = bytes(self.process.readAllStandardOutput())
        if self.closed or self._timed_out:
            return
        self.buffer += chunk
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                message = json.loads(line)
            except (UnicodeDecodeError, ValueError):
                continue
            if message.get("event") == "ready":
                self.ready = True
                self.deadline.stop()
            elif self.inflight and message.get("request_id") == self.inflight["request_id"]:
                self.deadline.stop()
                sent = self.inflight
                self.inflight = None
                self._restart_attempted = False
                self.response.emit({**message, "request": sent})
            self._send()

    def _timeout(self):
        self._timed_out = True
        self.ready = False
        self.process.kill()

    def _process_error(self, error):
        if self.closed or error == QProcess.Crashed:
            return
        if error == QProcess.FailedToStart:
            self.deadline.stop()
            self.pending.clear()
        self.problem.emit("教练进程不可用，请刷新历史记录；即时步态反馈继续运行。")

    def _restart_pending(self):
        if not self.closed and self.pending and self.process.state() == QProcess.NotRunning:
            self._start_worker()

    def _finished(self, *_):
        cause = "教练请求超时" if self._timed_out else "教练进程已退出"
        unconfirmed = self.inflight is not None
        self._timed_out = False
        self.ready = False
        self.inflight = None
        self.buffer = b""
        self.deadline.stop()
        if self.closed:
            return
        # An in-flight command might have already committed. Only continue
        # queued background work that was never handed to the process.
        self.pending = deque(item for item in self.pending if item.get("command") in self.RECOVERABLE_COMMANDS or (
            item.get("command") == "turn" and item.get("trigger") in self.RECOVERABLE_TURNS))
        if unconfirmed:
            cause += "，已发送请求的结果待核对"
        if self.pending and not self._restart_attempted:
            self._restart_attempted = True
            self.problem.emit(cause + "。尚未发送的归档与审核请求将继续处理。")
            QTimer.singleShot(0, self._restart_pending)
        else:
            self.pending.clear()
            self.problem.emit(cause + "。可刷新历史记录，即时步态反馈继续运行。")

    def shutdown(self):
        self.closed = True
        self.deadline.stop()
        self.pending.clear()
        if self.process.state() != QProcess.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(300):
                self.process.kill()
                self.process.waitForFinished(300)


class CoachPanel(QDialog):
    """Clinician-facing config and observations only; execution detail stays in logs."""
    def __init__(self, owner):
        super().__init__(owner, Qt.Window)
        self.owner = owner
        self.setWindowTitle("患者与训练配置")
        available = self.screen().availableGeometry()
        self.resize(min(670, available.width() - 40), min(910, available.height() - 70))
        outer = QVBoxLayout(self)
        scroll = QScrollArea(self)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(12)

        profile = self._group_form(layout, "患者资料")
        self.patient = QLineEdit("research-demo")
        self._fields_patient = self.patient.text()
        self._note_drafts = {}
        self.nickname = QLineEdit()
        self.nickname.setPlaceholderText("可选，保存在本机")
        self.age = QSpinBox(); self.age.setRange(0, 120); self.age.setSpecialValueText("未填写")
        profile.addRow("患者编号", self.patient)
        profile.addRow("患者昵称", self.nickname)
        profile.addRow("年龄", self.age)
        profile.addRow(self._hint("请填写匿名编号。可使用字母、数字、下划线、短横线和点号。"))

        training = self._group_form(layout, "本次训练")
        self.duration = QDoubleSpinBox(); self.duration.setRange(.1, 120); self.duration.setValue(5); self.duration.setSuffix(" 分钟")
        self.target = QDoubleSpinBox(); self.target.setRange(0, 10); self.target.setDecimals(2); self.target.setSpecialValueText("自动建立初始参考"); self.target.setSuffix(" s")
        self.adaptive = QCheckBox("根据患者疲劳反馈调整评分参考"); self.adaptive.setChecked(True)
        self.comparison_context = None
        conditions = QPushButton("设置可比训练条件")
        conditions.clicked.connect(self._comparison_conditions)
        training.addRow("本次训练时长", self.duration)
        training.addRow("初始评分参考", self.target)
        training.addRow(self._hint("选择自动时，由开始阶段有效周期的双侧支撑时间建立参考。保存的配置在测量开始后用于本次训练。"))
        training.addRow(self.adaptive)
        training.addRow(conditions)
        training.addRow(self._hint("可比训练条件选填，用于跨次比较首次自报疲劳的时间。"))
        self._training_lock_info = self._hint("训练进行中。请在下次测量开始前编辑患者资料与训练参数。")
        self._training_lock_info.hide()
        training.addRow(self._training_lock_info)

        coach = self._group_form(layout, "智能教练")
        self.enabled = QCheckBox("启用智能教练"); self.enabled.setChecked(True)
        self.mode = QComboBox(); self.mode.addItem("离线模式（不调用模型）", "demo"); self.mode.addItem("DeepSeek", "deepseek")
        key = QPushButton("模型连接设置")
        key.clicked.connect(self._credentials)
        coach.addRow(self.enabled)
        coach.addRow("运行模式", self.mode)
        coach.addRow(key)
        coach.addRow(self._hint("DeepSeek 使用保存在本机的连接设置。下方「保存配置」用于保存患者与训练配置。"))

        advanced_group = QGroupBox("高级调节参数")
        advanced_layout = QVBoxLayout(advanced_group)
        advanced_toggle = QToolButton()
        advanced_toggle.setObjectName("advanced_parameters_toggle")
        advanced_toggle.setAccessibleName("高级调节参数详情")
        advanced_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        advanced_toggle.setCheckable(True)
        advanced_layout.addWidget(advanced_toggle, alignment=Qt.AlignLeft)
        advanced_content = QWidget(advanced_group)
        advanced = QFormLayout(advanced_content)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setRowWrapPolicy(QFormLayout.WrapLongRows)
        advanced.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.slowdown = QDoubleSpinBox(); self.slowdown.setRange(1, 60); self.slowdown.setValue(15); self.slowdown.setSuffix(" %")
        self.reduction = QDoubleSpinBox(); self.reduction.setRange(0, 50); self.reduction.setValue(20); self.reduction.setSuffix(" %")
        self.reference_cap = QDoubleSpinBox(); self.reference_cap.setRange(0, 50); self.reference_cap.setValue(20); self.reference_cap.setSuffix(" %")
        advanced.addRow("步频下降询问阈值", self.slowdown)
        advanced.addRow(self._hint("步频下降达到此阈值时，可以触发疲劳询问。"))
        advanced.addRow("时长建议减少比例", self.reduction)
        advanced.addRow(self._hint("按剩余有效训练时间生成减少建议，医护确认后方可生效。"))
        advanced.addRow("训练参考上调上限", self.reference_cap)
        advanced.addRow(self._hint("按初始评分参考计算允许的最大上调幅度。"))
        advanced_layout.addWidget(advanced_content)
        layout.addWidget(advanced_group)

        def show_advanced(expanded):
            advanced_toggle.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)
            advanced_toggle.setText("收起参数" if expanded else "展开参数")
            advanced_content.setVisible(expanded)

        advanced_toggle.toggled.connect(show_advanced)
        show_advanced(False)

        clinical = QGroupBox("医护观察与训练处理")
        clinical_layout = QVBoxLayout(clinical)
        layout.addWidget(clinical)
        clinical_layout.addWidget(self._hint("观察备注会保存原文，并提取关键信息供后续训练参考。"))
        self.notes = QPlainTextEdit(); self.notes.setPlaceholderText("例如：训练第3分钟自诉疲劳，休息后缓解；无明显疼痛。")
        self.notes.setAccessibleName("医护观察备注")
        self.notes.setTabChangesFocus(True)
        self.notes.setMaximumHeight(170)
        clinical_layout.addWidget(self.notes)
        note = QPushButton("保存观察备注")
        note.clicked.connect(owner.save_clinician_note)
        clinical_layout.addWidget(note)
        self.confirm_duration = QPushButton("确认本次训练时长")
        self.confirm_duration.setEnabled(False)
        self.confirm_duration.clicked.connect(owner.confirm_training_duration)
        clinical_layout.addWidget(self.confirm_duration)
        self.resume = QPushButton("医护确认继续训练")
        self.resume.clicked.connect(owner.resume_by_clinician)
        self.resume.setEnabled(False)
        clinical_layout.addWidget(self.resume)
        self.review_group = QGroupBox("待确认训练摘要")
        review_layout = QVBoxLayout(self.review_group)
        self.review_choice = QComboBox(); review_layout.addWidget(self.review_choice)
        self.review_detail = QLabel(); self.review_detail.setWordWrap(True)
        self.review_detail.setTextFormat(Qt.PlainText); review_layout.addWidget(self.review_detail)
        self.review_choice.currentIndexChanged.connect(self._show_review_detail)
        self.approve_summary = QPushButton("确认并纳入历史"); self.approve_summary.clicked.connect(owner.approve_training_review)
        review_layout.addWidget(self.approve_summary); clinical_layout.addWidget(self.review_group)
        self.review_group.hide()
        self.training_history = QLabel(); self.training_history.setWordWrap(True)
        self.training_history.setTextFormat(Qt.PlainText)
        self.training_history.hide(); clinical_layout.addWidget(self.training_history)
        self.next_duration_group = QGroupBox("下次训练时长建议")
        duration_layout = QVBoxLayout(self.next_duration_group)
        self.next_duration_detail = QLabel(); self.next_duration_detail.setWordWrap(True)
        duration_layout.addWidget(self.next_duration_detail)
        self.approve_next_duration = QPushButton("医护确认此建议")
        self.approve_next_duration.clicked.connect(owner.approve_next_duration); duration_layout.addWidget(self.approve_next_duration)
        self.use_next_duration = QCheckBox("下次开始时采用已确认时长")
        duration_layout.addWidget(self.use_next_duration); clinical_layout.addWidget(self.next_duration_group)
        self.next_duration_group.hide()
        self.next_duration_plan = None
        layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        footer = QHBoxLayout()
        self.status = self._hint("患者反馈按钮位于患者游戏画面下方。")
        self.status.setAccessibleName("操作状态")
        footer.addWidget(self.status, 1)
        save = QPushButton("保存配置")
        save.clicked.connect(owner.save_coach_config)
        save.setDefault(True)
        footer.addWidget(save)
        outer.addLayout(footer)

        tab_order = (self.patient, self.nickname, self.age, self.duration, self.target, self.adaptive, conditions,
                     self.enabled, self.mode, key, advanced_toggle, self.slowdown, self.reduction, self.reference_cap,
                     self.notes, note, self.confirm_duration, self.resume, self.review_choice, self.approve_summary,
                     self.approve_next_duration, self.use_next_duration, save)
        for current, following in zip(tab_order, tab_order[1:]):
            self.setTabOrder(current, following)
        self.patient.textChanged.connect(lambda _: self.show_training_reviews({}))
        self.patient.textChanged.connect(owner.clear_duration_preflight)
        self.patient.textChanged.connect(self._switch_patient_fields)
        self.patient.editingFinished.connect(owner.load_coach_config)
        self.patient.editingFinished.connect(owner.refresh_training_reviews)

    @staticmethod
    def _group_form(layout, title):
        group = QGroupBox(title)
        form = QFormLayout(group)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        layout.addWidget(group)
        return form

    @staticmethod
    def _hint(text):
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.PlainText)
        return label

    def _switch_patient_fields(self, text):
        if self.owner.training_session and self.owner.state == self.owner.STATE_ANALYZING:
            return
        try:
            patient = identity(text.strip())
        except ValueError:
            patient = None
        if patient == self._fields_patient:
            return
        draft = self.notes.toPlainText()
        if self._fields_patient and draft:
            self._note_drafts[self._fields_patient] = draft
        self._fields_patient = patient
        self.notes.clear()
        self.apply_patient_config({}, training_config(), "demo")
        self.status.setText("请确认患者编号和本次训练配置。")

    def restore_note_draft(self, patient):
        if not self.notes.toPlainText() and patient in self._note_drafts:
            self.notes.setPlainText(self._note_drafts.pop(patient))

    def apply_patient_config(self, profile, config, mode):
        self.nickname.setText(profile.get("nickname", ""))
        self.age.setValue(profile.get("age") or 0)
        self.duration.setValue(config["duration_seconds"] / 60)
        self.target.setValue(config["reference_seconds"] or 0)
        self.adaptive.setChecked(config["auto_adapt"])
        self.slowdown.setValue(config["slowdown_percent"])
        self.reduction.setValue(config["duration_reduction_percent"])
        self.reference_cap.setValue(config["max_reference_increase_percent"])
        self.comparison_context = config["comparison_context"]
        self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))

    def show_training_reviews(self, result):
        self.review_choice.blockSignals(True)
        self.review_choice.clear()
        for item in result.get("pending", []):
            date = datetime.fromtimestamp(item["payload"]["finished_at"]).strftime("%m-%d %H:%M")
            self.review_choice.addItem(f"{date} · 训练 {item['session'][:8]}", item)
        self.review_choice.blockSignals(False)
        self.review_group.setVisible(bool(self.review_choice.count()))
        self.approve_summary.setEnabled(bool(self.review_choice.count()))
        self._show_review_detail()

        comparison = result.get("comparison") or {}
        approved = result.get("approved", [])
        lines = [f"已确认摘要 {len(approved)} 条（最近 8 次）"] if approved else []
        if comparison.get("answerable"):
            before, after = [row["first_seconds"] for row in comparison["measurements"]]
            refs = "、".join(item.removeprefix("session:")[:8] for item in comparison["evidence_ids"])
            lines.append(f"同条件下首次自报疲劳：{before:.1f} → {after:.1f} 秒（{after-before:+.1f} 秒）")
            lines.append(f"来源会话：{refs}")
        elif comparison:
            reasons = comparison.get("reasons", [])
            if any(r.startswith(("missing_comparison_conditions:", "different_comparison_conditions:")) for r in reasons):
                why = "训练条件不完整或不同"
            elif "no_fatigue_observed_is_a_lower_bound" in reasons:
                why = "至少一次训练未报告疲劳"
            elif "different_response_origins" in reasons:
                why = "反馈触发方式不同"
            else:
                why = "疲劳时间或证据不足"
            lines.append(f"暂不能比较首次疲劳时间：{why}。")
        self.training_history.setText("\n".join(lines))
        self.training_history.setToolTip("\n".join(comparison.get("evidence_ids", [])))
        self.training_history.setVisible(bool(lines))
        self.show_next_duration(result.get("next_duration"))

    def show_next_duration(self, plan):
        previous = self.next_duration_plan
        if not plan or not previous or plan["id"] != previous["id"] or plan["status"] != "approved":
            self.use_next_duration.setChecked(False)
        self.next_duration_plan = plan
        self.next_duration_group.setVisible(bool(plan))
        if plan:
            self.next_duration_detail.setText(f"沿用上次医护确认的 {plan['proposed_seconds']:.2f} 秒 · 来源训练 {plan['source_session'][:8]}")
            self.next_duration_detail.setToolTip(f"训练版本 {plan['source_training_version']}\n确认记录 {plan['confirmation_event_id']}")
            pending = plan["status"] == "pending"
            self.approve_next_duration.setVisible(pending)
            self.approve_next_duration.setEnabled(pending)
            self.use_next_duration.setVisible(not pending)
            self.use_next_duration.setEnabled(self.owner.state == self.owner.STATE_IDLE)

    def _show_review_detail(self):
        item = self.review_choice.currentData()
        if item is None:
            self.review_detail.clear()
            self.review_detail.setToolTip("")
            return
        payload = item["payload"]
        window = payload["measured_window"]
        fatigue = payload["fatigue"].get("first_seconds")
        fatigue_text = f"{fatigue:.1f} 秒" if number(fatigue) else "暂无可用时点"
        source_ids = payload["measured_window"]["observations"]["evidence_cycle_ids"]
        evidence = "、".join(source_ids) if source_ids else "暂无周期"
        self.review_detail.setText(f"已记录 {window['total_observations']} 个周期 · 首次自报疲劳 {fatigue_text}\n"
                                   f"结束记录 {payload['source_event_id'][:12]} · 周期来源 {evidence}")
        self.review_detail.setToolTip(f"训练会话 {item['session']}\n结束记录 {payload['source_event_id']}")

    def profile(self):
        return {"patient_id": identity(self.patient.text().strip()), "nickname": self.nickname.text().strip()[:80],
                "age": self.age.value() or None}

    def training_config(self):
        conditions = dict(self.comparison_context) if self.comparison_context else None
        if conditions is not None:
            conditions["question_policy"] = f"cadence3-v1-threshold{self.slowdown.value():g}-cooldown30"
        return training_config({"duration_seconds": self.duration.value() * 60,
            "reference_seconds": self.target.value() or None, "reference_cycles": self.owner._chosen_reference_cycles(),
            "slowdown_percent": self.slowdown.value(), "duration_reduction_percent": self.reduction.value(),
            "max_reference_increase_percent": self.reference_cap.value(),
            "comparison_context": conditions,
            "auto_adapt": self.adaptive.isChecked()})

    def lock(self, active):
        for widget in (self.patient, self.nickname, self.age, self.duration, self.target, self.adaptive,
                       self.slowdown, self.reduction, self.reference_cap):
            widget.setEnabled(not active)
        self.use_next_duration.setEnabled(not active)
        self._training_lock_info.setVisible(active)

    def _comparison_conditions(self):
        if self.owner.state == self.owner.STATE_ANALYZING:
            self.status.setText("训练中保留原比较条件，请在下次开始前设置。")
            return
        dialog = QDialog(self); dialog.setWindowTitle("医护记录的可比训练条件")
        form = QFormLayout(dialog); current = self.comparison_context or {}
        mode = QComboBox(); mode.addItem("未记录", "unknown"); mode.addItem("跑台", "treadmill"); mode.addItem("地面", "overground")
        mode.setCurrentIndex(max(0, mode.findData(current.get("exercise_mode", "unknown"))))
        workload = QLineEdit(current.get("workload", "")); workload.setPlaceholderText("例如跑台设置/既定负荷；未知留空")
        assistance = QLineEdit(current.get("assistance", "")); assistance.setPlaceholderText("例如四脚拐杖、固定扶持；未知留空")
        fatigue = QComboBox(); fatigue.addItem("未询问", "unknown"); fatigue.addItem("开始前不累", "not_tired"); fatigue.addItem("开始前已累", "tired")
        fatigue.setCurrentIndex(max(0, fatigue.findData(current.get("pre_session_fatigue", "unknown"))))
        for label, widget in (("训练场景", mode), ("负荷设置", workload), ("助行/扶持", assistance), ("训练前感受", fatigue)): form.addRow(label, widget)
        save = QPushButton("记录条件"); form.addRow(save)
        def commit():
            self.comparison_context = {"exercise_mode": mode.currentData(), "workload": workload.text().strip() or "unknown",
                "assistance": assistance.text().strip() or "unknown", "pre_session_fatigue": fatigue.currentData(),
                "question_policy": f"cadence3-v1-threshold{self.slowdown.value():g}-cooldown30"}
            dialog.accept()
        save.clicked.connect(commit); dialog.exec_()

    def _credentials(self):
        dialog = QDialog(self); dialog.setWindowTitle("DeepSeek 连接设置")
        form = QFormLayout(dialog)
        model = QLineEdit(settings()["model"]); key = QLineEdit(); key.setEchoMode(QLineEdit.Password)
        key.setPlaceholderText("留空保留已有加密凭据")
        form.addRow("模型", model); form.addRow("API Key", key)
        save = QPushButton("保存本机加密配置"); form.addRow(save)
        def commit():
            try:
                if key.text().strip(): save_key(key.text())
                save_model(model.text()); self.owner.restart_coach_client(); dialog.accept()
                self.status.setText("连接配置已保存。")
            except (OSError, ValueError, RuntimeError):
                self.status.setText("连接配置保存失败，请检查输入。")
        save.clicked.connect(commit); dialog.exec_()


class AgentGaitAnalysis(base.GaitAnalysis3D):
    def __init__(self):
        self._coach_patient = None
        self._duration_preflight = None
        self._coach_last_count = 0
        self.training_session = self.journal = None
        self._training_owner = None
        self._deferred_coach_prompt = None
        self._last_coach_prompt = ("", 0.0)
        self._interaction_revision = 0
        self._last_timed_frames = 0
        self._training_finished = False
        profile = QWebEngineProfile.defaultProfile()
        profile.setCachePath(str(DATA_DIR / "web_cache"))
        profile.setPersistentStoragePath(str(DATA_DIR / "web_profile"))
        super().__init__()
        self._baseline_cycle_cue = self.patient_cue.show_for_cycle
        self.patient_cue.show_for_cycle = self._cycle_cue_with_training_state
        self.coach_client = self._new_client()
        self.coach_panel = CoachPanel(self)
        self.patient_feedback = install_patient_feedback(self.patient_window)
        self.patient_feedback.feedback.connect(self.patient_button_feedback)
        self.patient_feedback.update_training(None)
        self.menuBar().addAction("患者与训练配置", self.show_coach_panel)
        game = self.patient_window.game
        original_pose = game.update_live_pose
        def pose(*args, **kwargs):
            original_pose(*args, **kwargs)
            value = kwargs.get("source_at", args[3] if len(args) > 3 else None)
            worker = self.analysis_worker
            payload = getattr(worker, "_latest_payload", None) or {}
            timed = payload.get("timed_frames", 0)
            if self.training_session and (not self.camera_is_file or timed > self._last_timed_frames):
                self._last_timed_frames = timed
                before = self.training_session.status
                self.training_session.tick(value)
                if before != self.training_session.status:
                    self._save_state()
                    self._sync_game_status()
        game.update_live_pose = pose
        original_steps = game.award_steps
        game.award_steps = lambda steps: original_steps(steps) if not self.training_session or self.training_session.status == "running" else None
        self._coach_prompt_timer = QTimer(self)
        self._coach_prompt_timer.timeout.connect(self._training_ui_tick)
        self._coach_prompt_timer.start(250)
        self.setWindowTitle("医生端 · 步行花园 · 自适应教练副本")
        self.load_coach_config()

    def _new_client(self):
        client = CoachClient(self)
        client.response.connect(self._coach_response)
        client.problem.connect(self._coach_problem)
        return client

    def _coach_problem(self, text):
        self.clear_duration_preflight()
        self.coach_panel.status.setText(text)
        self.coach_panel.approve_summary.setEnabled(bool(self.coach_panel.review_choice.count()))
        self.coach_panel.approve_next_duration.setEnabled(bool(self.coach_panel.next_duration_plan))

    def show_coach_panel(self):
        self.coach_panel.show(); self.coach_panel.raise_()
        self.refresh_training_reviews()

    def refresh_training_reviews(self):
        if self.coach_panel.isVisible():
            self._submit_coach({"command": "training_reviews"})

    def approve_training_review(self):
        item = self.coach_panel.review_choice.currentData()
        if item and item["patient"] == self._coach_scope()["patient"]:
            accepted = self._submit_coach({"command": "approve_training_review", "memory_id": item["id"],
                                           "source_session": item["session"], "source_event_id": item["payload"]["source_event_id"]})
            if accepted:
                self.coach_panel.approve_summary.setEnabled(False)

    def approve_next_duration(self):
        plan = self.coach_panel.next_duration_plan
        if plan and plan["patient"] == self._coach_scope()["patient"]:
            if self._submit_coach({"command": "approve_next_duration", "memory_id": plan["id"]}):
                self.coach_panel.approve_next_duration.setEnabled(False)

    def clear_duration_preflight(self):
        self._duration_preflight = None

    def restart_coach_client(self):
        self.coach_client.shutdown(); self.coach_client.deleteLater(); self.coach_client = self._new_client()

    def _profile_path(self):
        import hashlib
        patient = identity(self.coach_panel.patient.text().strip())
        return DATA_DIR / "patients" / (hashlib.sha256(patient.encode()).hexdigest() + ".json")

    def load_coach_config(self):
        if self.training_session and self.state == self.STATE_ANALYZING:
            return
        panel = self.coach_panel
        try:
            patient = identity(panel.patient.text().strip())
        except ValueError:
            panel.status.setText("患者编号无效，请核对后再保存配置。")
            return
        panel.restore_note_draft(patient)
        try:
            path = self._profile_path()
            if not path.is_file(): return
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Invalid patient config file")
            profile, saved_config = data.get("profile", {}), data.get("config")
            if not isinstance(profile, dict) or (saved_config is not None and not isinstance(saved_config, dict)):
                raise ValueError("Invalid patient config fields")
            age = profile.get("age")
            if (profile.get("patient_id", patient) != patient or not isinstance(profile.get("nickname", ""), str) or
                    (age is not None and (type(age) is not int or not 0 <= age <= 120))):
                raise ValueError("Invalid patient profile")
            config = training_config(saved_config)
            mode = "deepseek" if data.get("mode") == "deepseek" else "demo"
        except (ValueError, OSError):
            panel.apply_patient_config({}, training_config(), "demo")
            panel.status.setText("该患者的配置无法读取，已显示默认值，请核对本次训练配置。")
            return
        panel.apply_patient_config(profile, config, mode)

    def save_coach_config(self):
        panel = self.coach_panel
        try:
            path = self._profile_path()
        except ValueError:
            panel.status.setText("患者编号无效，请用字母、数字、下划线、短横线或点号填写匿名编号。")
            return
        try:
            data = {"profile": panel.profile(), "config": panel.training_config(), "mode": panel.mode.currentData()}
            payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        except (TypeError, ValueError):
            panel.status.setText("配置内容无效，请核对本次训练配置。")
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            target = QSaveFile(str(path))
            if not target.open(QIODevice.WriteOnly):
                raise OSError(target.errorString())
            if target.write(payload) != len(payload):
                target.cancelWriting()
                raise OSError(target.errorString())
            if not target.commit():
                raise OSError(target.errorString())
        except OSError:
            panel.status.setText("配置保存失败。请检查存储空间和写入权限后重试，原有配置已保留。")
            return
        panel.status.setText("配置已保存，测量开始后将用于本次训练。")

    def _coach_scope(self):
        return {"patient": identity(self._coach_patient or self.coach_panel.patient.text().strip()),
                "session": self.patient_window.game.bridge.state["session"]}

    def _clean_cycles(self, records, stream):
        output = []
        for record in records:
            item = dict(record)
            for key, old in (("media_start", "st"), ("media_end", "ed")):
                if not number(item.get(key)) and number(item.get(old)):
                    item[key] = item[old] - self.start_time
            cycle = compact_cycle(item, stream)
            if cycle: output.append(cycle)
        return output

    def _snapshot_for_coach(self):
        if self._training_owner != self._coach_scope():
            return {}
        return {"observations": self._clean_cycles(self.feedback_history[-MAX_RECENT_CYCLES:], "observation"),
                "finalized": self._clean_cycles(self.quality_history[-MAX_RECENT_CYCLES:], "finalized"),
                "rolling_reference": self.training_baseline, "reference_window": self.training_reference_cycles,
                "affected_side": self.affected_side_box.currentData(), "total_observations": self.observed_cycle_count}

    def _context_for_agent(self):
        if not self.training_session or self._training_owner != self._coach_scope():
            return {}
        context = self.training_session.context()
        context = {**context, "versions": context.get("versions", [])[-4:],
                   "activity_intervals": context.get("activity_intervals", [])[-4:],
                   "fatigue_points": [{k: p.get(k) for k in ("kind", "source_seconds", "active_elapsed_seconds", "occurred_at")}
                                      for p in context.get("fatigue_points", [])[-5:]]}
        return context

    def _submit_coach(self, command):
        try:
            return self.coach_client.submit({**self._coach_scope(), **command})
        except (ValueError, TypeError):
            self.coach_panel.status.setText("教练数据暂不可用，视频与原有检测继续运行。")
            return False

    def _journal(self, kind, data):
        if self.journal:
            try: return self.journal.append(kind, data)
            except (ValueError, TypeError, OSError):
                self.coach_panel.status.setText("历史记录写入失败，请检查数据或保存目录；即时脚步反馈继续。")
        return None

    def _open_journal(self, scope):
        try:
            return TrainingJournal(DATA_DIR, **scope)
        except (ValueError, OSError):
            self.coach_panel.status.setText("无法打开本机训练日志，请检查保存目录与已有记录。")
            return None

    def _save_state(self, kind="session_state"):
        if self.training_session:
            self._journal(kind, {"state": self.training_session.context()})

    def _sync_journal(self):
        if self.journal: self._submit_coach({"command": "sync_journal"})

    def _coach_turn(self, trigger, text="", comfort="unspecified", feedback_event=None, clinician_note=None):
        self._sync_journal()
        if not self.coach_panel.enabled.isChecked(): return False
        return self._submit_coach({"command": "turn", "mode": self.coach_panel.mode.currentData(), "trigger": trigger,
            "patient_text": text, "comfort": comfort, "snapshot": self._snapshot_for_coach(),
            "training_context": self._context_for_agent(), "feedback_event": feedback_event or {},
            "clinician_note": clinician_note or {}, "interaction_revision": self._interaction_revision})

    def start_analysis(self):
        if self.state != self.STATE_IDLE: return super().start_analysis()
        try:
            profile, config = self.coach_panel.profile(), self.coach_panel.training_config()
        except ValueError:
            self.coach_panel.status.setText("请检查患者编号和训练配置。"); self.show_coach_panel(); return
        if self.coach_panel.use_next_duration.isChecked():
            if self._duration_preflight is not None:
                return
            plan = self.coach_panel.next_duration_plan
            if not plan or plan["patient"] != profile["patient_id"] or plan["status"] != "approved":
                self.coach_panel.status.setText("请重新查看可用的已确认时长建议。")
                return
            nonce = uuid.uuid4().hex
            self._duration_preflight = nonce
            if not self._submit_coach({"command": "validate_next_duration", "memory_id": plan["id"],
                                       "conditions": config["comparison_context"], "preflight": nonce}):
                self.clear_duration_preflight()
                self.coach_panel.status.setText("未能核对训练建议。可以重试，或取消勾选后按手动时长开始。")
            else:
                self.coach_panel.status.setText("正在核对已确认建议与本次训练条件。")
            return
        self.clear_duration_preflight()
        self._start_with_config(profile, config)

    def _start_with_config(self, profile, config, plan=None):
        self._coach_patient = profile["patient_id"]
        self.training_session = self.journal = None
        super().start_analysis()
        if self.state != self.STATE_ANALYZING:
            self._coach_patient = None; return
        self.training_session = TrainingSession(config)
        scope = self._coach_scope(); self.journal = self._open_journal(scope)
        self._training_owner = dict(scope)
        self._interaction_revision += 1; self._coach_last_count = self._last_timed_frames = 0
        self._training_finished = False; self._deferred_coach_prompt = None
        applied = False
        if plan and plan["expires"] <= time.time():
            plan = None
            self.coach_panel.use_next_duration.setChecked(False)
            self.coach_panel.status.setText("建议已过有效期，本次按手动时长开始。")
        if plan:
            proposed = TrainingSession({**config, "duration_seconds": plan["proposed_seconds"]})
            application = {key: plan[key] for key in ("memory_id", "source_session", "source_event_id",
                "approved_summary_id", "confirmation_event_id", "source_training_version")}
            application.update(applied_seconds=proposed.target_duration, applied_training_version=proposed.version)
            applied = bool(self._journal("session_started", {"profile": profile, "state": proposed.context(),
                                                             "plan_application": application}))
            self.coach_panel.use_next_duration.setChecked(False)
            if applied:
                self.training_session = proposed
                self.coach_panel.status.setText(f"本次已采用 {proposed.target_duration:.2f} 秒，采用记录已保存。")
            else:
                self.coach_panel.status.setText("采用记录未保存，本次按手动时长开始。")
        if not applied:
            self._journal("session_started", {"profile": profile, "state": self.training_session.context()})
        self.coach_panel.lock(True)
        tracker = self.patient_window.game.score_tracker
        original_score = tracker.process_final
        def score(record, origin):
            result, confirmations = original_score(record, origin)
            if result["accepted"] and self.training_session and number(tracker.last_seconds):
                self.training_session.accept_scored_cycle(record, tracker.last_seconds)
                self._journal("cycle_score", self.training_session.scores[-1])
            return result, confirmations
        tracker.process_final = score
        self._sync_journal(); self._sync_training_display()
        self.refresh_training_reviews()

    def stop_analysis(self):
        was_running = self.state == self.STATE_ANALYZING
        super().stop_analysis()
        if (was_running and self.state == self.STATE_IDLE and self.training_session and not self._training_finished):
            self._training_finished = True
            if self.training_session.status != "completed": self.training_session.set_status("finished")
            self._save_state("session_finished"); self._coach_turn("session_end")
            self.coach_panel.lock(False); self._deferred_coach_prompt = None; self._coach_patient = None
            self.refresh_training_reviews()

    def accept_feedback_records(self, records):
        previous = len(self.feedback_history)
        super().accept_feedback_records(records)
        new = self.feedback_history[previous:]
        if not self.training_session or not new: return
        cleaned = self._clean_cycles(new, "observation")
        self._journal("cycles", {"stream": "observation", "records": cleaned})
        before_version = self.training_session.version
        for record in new:
            self.training_session.observe(record, (record.get("ed", self.start_time) - self.start_time))
        if before_version != self.training_session.version: self._save_state()
        question = self.training_session.question()
        if question:
            self._journal("fatigue_question", question); self._save_state()
            self._queue_prompt(question["text"], "ask_fatigue")
        self._sync_training_display(); self._sync_journal()
        if self.observed_cycle_count >= self._coach_last_count + 3 and self.state == self.STATE_ANALYZING:
            self._coach_last_count = self.observed_cycle_count; self._save_state(); self._coach_turn("cycles")

    def accept_gait_records(self, records):
        previous = len(self.quality_history)
        super().accept_gait_records(records)
        if self.training_session:
            new = self.quality_history[previous:]
            if new:
                self._journal("cycles", {"stream": "finalized", "records": self._clean_cycles(new, "finalized")})
                self._sync_training_display()

    def patient_button_feedback(self, kind):
        training = self.training_session
        if not training or self.state != self.STATE_ANALYZING or training.status in ("completed", "finished"):
            return
        self._interaction_revision += 1
        event = training.feedback(kind)
        saved = bool(self._journal("patient_feedback", {**event, "state": training.context()}))
        messages = {"not_tired": "明白了，继续按当前安排练习。", "mild_fatigue": "疲劳已记录，已调整训练反馈。训练时长仍由医护安排。",
                    "rest": "好的，先休息。休息好了请按按钮告诉我。", "discomfort": REVIEW_PROMPT,
                    "recovered": "欢迎回来，我们继续轻松练习。"}
        if kind == "mild_fatigue" and not event.get("adjustment", {}).get("allowed"):
            messages[kind] = "收到您的反馈，请按医护人员设定的安排练习。"
        elif kind == "mild_fatigue" and not saved:
            messages[kind] = "收到您的疲劳反馈，训练反馈已调整。请告知医护人员核对记录。"
        self.patient_feedback.question.setText(messages[kind])
        self._queue_prompt(messages[kind], "request_clinician" if kind == "discomfort" else "feedback_ack")
        self._sync_game_status(); self._sync_training_display()
        if saved or kind == "discomfort":
            self._coach_turn("patient_feedback", FEEDBACK_LABELS[kind], "discomfort" if kind == "discomfort" else "unspecified", event)

    def resume_by_clinician(self):
        if self.training_session and self.training_session.status in ("resting", "review"):
            self._interaction_revision += 1; self.training_session.set_status("running")
            self._journal("clinician_resume", {"source_seconds": self.training_session.source_seconds})
            self._save_state(); self._submit_coach({"command": "acknowledge_review"})
            self.patient_feedback.question.setText("医护已确认，按当前安排继续练习。")
            self._sync_game_status(); self._sync_journal()

    def confirm_training_duration(self):
        training = self.training_session
        if not training or not training.pending_duration_proposal:
            return
        try:
            training.confirm_duration(actor="clinician", reason="医护查看疲劳反馈后确认本次时长建议",
                                      expected_version=training.version,
                                      persist=lambda event, state: self._journal("clinician_duration_confirmation",
                                                                                {**event, "state": state}))
        except OSError:
            self.coach_panel.status.setText("确认未保存，训练时长保持当前值。请检查保存目录后重试。")
            return
        except (ValueError, PermissionError):
            self.coach_panel.status.setText("时长建议已失效，请重新查看训练状态。")
            return
        self._interaction_revision += 1
        self._sync_journal(); self._sync_game_status()
        self.coach_panel.status.setText("医护已确认时长变更，原目标与新版本均已保留。")

    def save_clinician_note(self):
        text = self.coach_panel.notes.toPlainText().strip()
        if not text: return
        if len(text) > 4000:
            self.coach_panel.status.setText("观察备注超过4000字，请分段保存；输入内容未清除。"); return
        try:
            scope = self._coach_scope()
        except ValueError:
            self.coach_panel.status.setText("患者编号无效，备注尚未保存，原文仍在编辑框。")
            return
        if self.journal is None or self.journal.patient != scope["patient"] or self.journal.session != scope["session"]:
            self.journal = self._open_journal(scope)
        if self.journal is None:
            return
        note = {"note_id": uuid.uuid4().hex, "text": text,
                "source_seconds": self.training_session.source_seconds if self.training_session and self._training_owner == scope else None}
        if not self._journal("clinician_note", note):
            self.coach_panel.status.setText("观察备注未保存，输入内容已保留。请检查保存目录后重试。")
            return
        self.coach_panel.notes.clear()
        queued = self._coach_turn("clinician_note", clinician_note=note)
        self.coach_panel.status.setText("观察原文已保存，已提交提取任务。" if queued else
                                       "观察原文已保存到本机日志，等待后台归档。")

    def _cycle_cue_with_training_state(self, pair, reference):
        if self.training_session:
            if self.training_session.status != "running" or self.training_session.pending_question: return
            reference = self.training_session.reference
        self._baseline_cycle_cue(pair, reference)

    def _sync_training_display(self):
        training = self.training_session
        if not training: return
        game = self.patient_window.game
        game.bridge.state["reference"] = training.reference
        if game.bridge.state.get("pair"):
            game.bridge.emit_event("cycle", {"cycle_id": game.bridge.state["cycles"], "cycles": game.bridge.state["cycles"],
                "pair": game.bridge.state["pair"], "reference": training.reference,
                "duration": training.observations[-1]["duration"] if training.observations else None})
        game.bridge.state["training_score"] = training.score_snapshot(game.score_tracker.snapshot())
        game.bridge.emit_event("training_score", game.bridge.state["training_score"])
        self._refresh_training_chart()

    def refresh_stance_feedback(self):
        super().refresh_stance_feedback()
        if self.training_session:
            self._refresh_training_chart()

    def _refresh_training_chart(self):
        training = self.training_session
        self.stance_chart.set_feedback(self.stance_chart.pair, training.reference, self.affected_side_box.currentData(),
                                       trial_mode=training.reference is None)
        self.support_reference_label.setText("训练参考尚未建立" if training.reference is None else
            f"训练参考 V{training.version} · {training.reference:.2f} s · 初始参考 {training.initial_reference:.2f} s")

    def _sync_game_status(self):
        if not self.training_session: return
        game = self.patient_window.game
        if self.training_session.status != "running": game.pause_session()
        elif not game.active:
            game.active = True; game.ended = False; game.bridge.state["status"] = "running"
            game.bridge.emit_event("snapshot", game.bridge.state.copy())

    def _coach_response(self, message):
        sent = message.get("request", {})
        try: scope = self._coach_scope()
        except ValueError: return
        if sent.get("patient") != scope["patient"] or sent.get("session") != scope["session"]: return
        if sent.get("command") == "validate_next_duration":
            if self._duration_preflight is None or sent.get("preflight") != self._duration_preflight:
                return
            self.clear_duration_preflight()
            if message.get("error"):
                self.coach_panel.status.setText("建议不可采用。请核对患者、版本及训练条件，也可取消勾选按手动时长开始。")
                return
            selected = self.coach_panel.next_duration_plan
            plan = message.get("result", {}).get("plan")
            try:
                config, profile = self.coach_panel.training_config(), self.coach_panel.profile()
            except ValueError:
                self.coach_panel.status.setText("训练配置已改变，请核对后重试。")
                return
            if (self.state != self.STATE_IDLE or not self.coach_panel.use_next_duration.isChecked() or
                    not selected or not plan or plan["memory_id"] != selected["id"] or
                    config["comparison_context"] != sent.get("conditions")):
                self.coach_panel.status.setText("训练选择已改变，请核对后重新开始。")
                return
            self._start_with_config(profile, config, plan)
            return
        if sent.get("command") in ("training_reviews", "approve_training_review", "approve_next_duration"):
            if message.get("error"):
                self.coach_panel.status.setText("摘要暂未更新，请重新打开配置窗口后重试。")
                self.coach_panel.show_training_reviews({})
            else:
                result = message.get("result", {})
                self.coach_panel.show_training_reviews(result)
                if sent.get("command") == "approve_next_duration" and result.get("decision") in ("approved", "already_approved"):
                    self.coach_panel.status.setText("建议已确认。下次开始前可以勾选采用。")
                elif result.get("decision") in ("approved", "already_approved"):
                    self.coach_panel.status.setText("训练摘要已纳入历史，可供后续会话参考。")
            return
        if message.get("error"):
            self.coach_panel.status.setText("模型暂不可用，当前本地反馈和历史记录继续运行。"); return
        result = message.get("result", {})
        if sent.get("command") != "turn": return
        base.legacy.parameter_get._debug("rehab_agent_result", **scope, result=result)
        status = result.get("failure_http_status")
        if sent.get("trigger") == "clinician_note":
            if status == 402:
                text = "医护原文与本地提取已保存；DeepSeek余额不足（402），模型提取暂不可用。"
            elif status == 401:
                text = "医护原文与本地提取已保存；模型认证失败（401），请检查连接设置。"
            elif result.get("note_extraction_status") == "model_quote_validated":
                text = "医护观察已保存，模型提取已通过原文引用校验。"
            else:
                text = "医护观察已保存，本地关键词提取与原文均保留。"
            self.coach_panel.status.setText(text); return
        if status == 402:
            message_text = "DeepSeek账户余额不足（402）；本地反馈继续，模型请求暂时退避。"
        elif status == 401:
            message_text = "模型凭据认证失败（401）；请检查连接设置，本地反馈继续。"
        else:
            message_text = "训练状态已更新。" if not result.get("failure") else "模型暂不可用，正在使用本地反馈。"
        self.coach_panel.status.setText(message_text)
        if sent.get("interaction_revision") != self._interaction_revision or sent.get("trigger") == "session_end": return
        if not self.training_session or self.training_session.status != "running": return
        if result.get("action") == "ask_fatigue":
            question = self.training_session.question()
            if question is None:
                return
            self._journal("fatigue_question", question)
            self._save_state()
            self._queue_prompt(question["text"], "ask_fatigue", sent.get("_sent_at"))
            return
        if result.get("action") not in ("observe", "adaptation_ack", "acknowledge_feedback"):
            self._queue_prompt(result.get("text", ""), result.get("action", "observe"), sent.get("_sent_at"))

    def _queue_prompt(self, text, action, sent_at=None):
        now = time.monotonic(); self._deferred_coach_prompt = (now, sent_at or now, {"action": action, "text": text})

    def _training_ui_tick(self):
        self.patient_feedback.update_training(self.training_session)
        proposal = self.training_session.pending_duration_proposal if self.training_session else None
        self.coach_panel.confirm_duration.setEnabled(bool(proposal and self.training_session.status in ("running", "resting", "review")))
        if proposal:
            self.coach_panel.confirm_duration.setText(f"医护确认训练时长：{self.training_session.target_duration:.0f} → {proposal['proposed_seconds']:.0f} 秒")
        self.coach_panel.resume.setEnabled(bool(self.training_session and self.training_session.status in ("review", "resting")))
        if not self._deferred_coach_prompt: return
        _, sent_at, result = self._deferred_coach_prompt
        now = time.monotonic()
        if self.state != self.STATE_ANALYZING or now - sent_at > 20:
            self._deferred_coach_prompt = None; return
        priority = result["action"] in ("request_clinician", "feedback_ack", "ask_fatigue")
        if not priority and now - self.patient_cue.last_spoken_at < 4: return
        text = result["text"]; self._deferred_coach_prompt = None
        if not self.patient_window.isVisible() or not text: return
        if text == self._last_coach_prompt[0] and now - self._last_coach_prompt[1] < 20: return
        self.patient_cue.setText(text); self.patient_cue.show(); self.patient_cue.timer.start(6000)
        self._journal("patient_prompt_requested", {"action": result["action"], "text": text,
            "source_seconds": self.training_session.source_seconds if self.training_session else None})
        if self.patient_cue.speech is not None:
            self.patient_cue.speech.stop(); self.patient_cue.speech.say(text)
        self.patient_cue.last_spoken, self.patient_cue.last_spoken_at = text, now
        self._last_coach_prompt = (text, now)

    def write_other_output_section(self, file_obj):
        if self.training_session:
            file_obj.write("\n自适应训练目标、疲劳反馈与评分版本:\n")
            file_obj.write(json.dumps({"patient_session": self._training_owner, "state": self.training_session.context(), "cycle_scores": self.training_session.scores},
                                      ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        super().write_other_output_section(file_obj)

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted() and hasattr(self, "coach_client"):
            self._coach_prompt_timer.stop(); self.coach_client.shutdown(); self.coach_panel.close()


def main():
    base.legacy.SAVE_DIR = ROOT / "save" / "patient3d_agent"
    base.legacy.GaitAnalysisApp = AgentGaitAnalysis
    base.legacy.main()


if __name__ == "__main__":
    main()
