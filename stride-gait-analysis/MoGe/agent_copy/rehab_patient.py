"""Patient-button feedback UI for the copy; no changes to baseline game assets."""
import json
from pathlib import Path
from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QProgressBar


def clock_text(seconds):
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class PatientFeedbackPanel(QWidget):
    feedback = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setStyleSheet("PatientFeedbackPanel {background:#f4f8ee;} QLabel{color:#285346;font-size:21px;}"
                           "QPushButton{font-size:23px;min-height:48px;padding:8px;background:#e1edcf;color:#254e3e;"
                           "border:1px solid #aac39b;border-radius:10px;} QPushButton:disabled{color:#999;background:#eee;}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 10)
        header = QHBoxLayout()
        self.question = QLabel("走路时可以随时按按钮告诉我您的感受。")
        self.question.setWordWrap(True)
        self.time_label = QLabel("训练 00:00 / 05:00")
        header.addWidget(self.question, 3)
        header.addWidget(self.time_label, 2, Qt.AlignRight)
        layout.addLayout(header)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(13)
        layout.addWidget(self.progress)
        buttons = QHBoxLayout()
        self.buttons = {}
        for kind, label in (("not_tired", "不累"), ("mild_fatigue", "有点累"), ("rest", "想休息"),
                            ("discomfort", "不舒服"), ("recovered", "休息好了")):
            button = QPushButton(label)
            button.clicked.connect(lambda checked=False, value=kind: self.feedback.emit(value))
            self.buttons[kind] = button
            buttons.addWidget(button)
        self.buttons["recovered"].hide()
        layout.addLayout(buttons)

    def update_training(self, session):
        if session is None:
            for button in self.buttons.values():
                button.setEnabled(False)
            return
        state = session.context()
        status = state["status"]
        names = {"running": "训练", "resting": "休息中", "review": "等待医护", "completed": "本次完成", "finished": "已结束"}
        self.time_label.setText(f"{names[status]} {clock_text(state['active_elapsed_seconds'])} / {clock_text(state['target_duration_seconds'])}")
        if not state.get("clock_available") and status == "running":
            self.time_label.setText("等待有效时间戳 · 目标 " + clock_text(state["target_duration_seconds"]))
        self.progress.setValue(int(1000 * min(1, state["active_elapsed_seconds"] / max(1, state["target_duration_seconds"]))))
        self.buttons["recovered"].setVisible(status == "resting")
        for key, button in self.buttons.items():
            button.setEnabled(status in ("running", "resting") and (key == "recovered" or status == "running"))
        if status == "review":
            self.question.setText("请暂停训练，请医护人员查看。")
        elif status == "resting":
            self.question.setText("先休息，训练计时已暂停；准备好了请按“休息好了”。")
        elif status == "completed":
            self.question.setText("本次训练目标已完成，辛苦了。")
        elif session.pending_question:
            self.question.setText(session.pending_question["text"])


def install_patient_feedback(window):
    game = window.takeCentralWidget()
    wrapper = QWidget(window)
    layout = QVBoxLayout(wrapper)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.addWidget(game, 1)
    panel = PatientFeedbackPanel(wrapper)
    layout.addWidget(panel)
    window.setCentralWidget(wrapper)
    window.setMinimumHeight(820)
    script = Path(__file__).with_name("rehab_patient.js").read_text(encoding="utf-8")
    game.web.loadFinished.connect(lambda success: game.page.runJavaScript(script) if success else None)
    game.page.runJavaScript(script)
    return panel
