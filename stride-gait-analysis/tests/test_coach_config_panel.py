"""Exercise the real clinician configuration dialog with synthetic local data."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "MoGe" / "agent_copy"))
import UIAgent
from PyQt5.QtCore import Qt, QSaveFile
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QGroupBox, QPushButton, QScrollArea, QToolButton, QWidget


class Owner(QWidget):
    STATE_IDLE = "idle"
    STATE_ANALYZING = "analyzing"

    def __init__(self):
        super().__init__()
        self.state = self.STATE_IDLE
        self.training_session = None
        self._duration_preflight = None
        self._coach_patient = None
        self._interaction_revision = 0
        self.journal = None
        self.patient_window = SimpleNamespace(game=SimpleNamespace(bridge=SimpleNamespace(state={"session": "current-session"})))
        self.requests = []
        self.actions = []
        self.coach_panel = UIAgent.CoachPanel(self)

    _profile_path = UIAgent.AgentGaitAnalysis._profile_path
    load_coach_config = UIAgent.AgentGaitAnalysis.load_coach_config
    save_coach_config = UIAgent.AgentGaitAnalysis.save_coach_config
    clear_duration_preflight = UIAgent.AgentGaitAnalysis.clear_duration_preflight
    approve_training_review = UIAgent.AgentGaitAnalysis.approve_training_review
    approve_next_duration = UIAgent.AgentGaitAnalysis.approve_next_duration
    _coach_response = UIAgent.AgentGaitAnalysis._coach_response
    _coach_scope = UIAgent.AgentGaitAnalysis._coach_scope
    _open_journal = UIAgent.AgentGaitAnalysis._open_journal
    _journal = UIAgent.AgentGaitAnalysis._journal
    _sync_journal = UIAgent.AgentGaitAnalysis._sync_journal
    save_clinician_note = UIAgent.AgentGaitAnalysis.save_clinician_note
    confirm_training_duration = UIAgent.AgentGaitAnalysis.confirm_training_duration

    def _submit_coach(self, request):
        self.requests.append(request)
        return True

    def _chosen_reference_cycles(self):
        return 5

    def resume_by_clinician(self):
        self.actions.append("resume")

    def refresh_training_reviews(self):
        self.actions.append("refresh_reviews")

    def _coach_turn(self, trigger, *, clinician_note):
        self.actions.append((trigger, clinician_note["text"]))
        return False

    def _sync_game_status(self):
        self.actions.append("sync_game")

    def _start_with_config(self, profile, config, plan):
        self.actions.append((profile, config, plan))


class CoachPanelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        data_scope = patch.object(UIAgent, "DATA_DIR", self.directory)
        data_scope.start()
        self.addCleanup(data_scope.stop)
        self.owner = Owner()
        self.addCleanup(self.owner.close)
        self.panel = self.owner.coach_panel
        self.addCleanup(self.panel.close)
        if self.app.platformName() == "windows":
            self.panel.setAttribute(Qt.WA_DontShowOnScreen)
        self.panel.resize(520, 420)
        self.panel.show()
        self.app.processEvents()

    def button(self, text):
        return next(button for button in self.panel.findChildren(QPushButton) if button.text() == text)

    def test_basic_groups_and_pinned_footer(self):
        titles = {group.title() for group in self.panel.findChildren(QGroupBox) if group.isVisible()}
        self.assertTrue({"患者资料", "本次训练", "智能教练", "医护观察与训练处理"} <= titles)
        scroll = self.panel.findChild(QScrollArea)
        footer_widgets = (self.panel.status, self.button("保存配置"))
        self.assertTrue(all(not scroll.isAncestorOf(widget) for widget in footer_widgets))
        self.panel.status.setText("请核对患者训练版本以及当前配置。" * 8)
        self.app.processEvents()
        self.assertTrue(self.panel.status.wordWrap())
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        positions = []
        for step in (0, scroll.verticalScrollBar().maximum()):
            scroll.verticalScrollBar().setValue(step)
            self.app.processEvents()
            self.assertTrue(all(widget.isVisible() for widget in footer_widgets))
            self.assertTrue(all(self.panel.rect().contains(widget.mapTo(self.panel, widget.rect().bottomRight()))
                                for widget in footer_widgets))
            positions.append(tuple(widget.mapToGlobal(widget.rect().topLeft()) for widget in footer_widgets))
        self.assertEqual(positions[0], positions[1])

    def test_advanced_focus_and_training_lock(self):
        toggle = self.panel.findChild(QToolButton, "advanced_parameters_toggle")
        self.assertIsNotNone(toggle)
        advanced = (self.panel.slowdown, self.panel.reduction, self.panel.reference_cap)
        self.assertFalse(toggle.isChecked())
        self.assertTrue(all(not field.isVisible() for field in advanced))
        toggle.setFocus()
        QTest.keyClick(toggle, Qt.Key_Tab)
        self.assertIs(self.panel.focusWidget(), self.panel.notes)
        QTest.keyClick(self.panel.notes, Qt.Key_Tab)
        self.assertIs(self.panel.focusWidget(), self.button("保存观察备注"))
        toggle.click()
        self.app.processEvents()
        self.assertTrue(all(field.isVisible() and field.isEnabled() for field in advanced))
        toggle.setFocus()
        QTest.keyClick(toggle, Qt.Key_Tab)
        self.assertIs(self.panel.focusWidget(), self.panel.slowdown)
        self.panel.lock(True)
        toggle.click()
        toggle.click()
        self.assertTrue(all(field.isVisible() and not field.isEnabled() for field in advanced))
        self.assertFalse(self.panel.patient.isEnabled())
        self.panel.lock(False)
        self.assertTrue(all(field.isEnabled() for field in advanced))

    def test_default_and_boundary_configuration(self):
        panel = self.panel
        default = {"duration_seconds": 300, "reference_seconds": None, "reference_cycles": 5,
                   "slowdown_percent": 15, "duration_reduction_percent": 20, "max_reference_increase_percent": 20,
                   "auto_adapt": True, "question_cooldown_seconds": 30, "comparison_context": None}
        self.assertEqual(panel.training_config(), default)
        self.assertEqual(panel.profile(), {"patient_id": "research-demo", "nickname": "", "age": None})
        self.assertEqual(panel.mode.currentData(), "demo")
        for field, expected in ((panel.duration, (.1, 120, 2, " 分钟")), (panel.target, (0, 10, 2, " s")),
                                (panel.slowdown, (1, 60, 2, " %")), (panel.reduction, (0, 50, 2, " %")),
                                (panel.reference_cap, (0, 50, 2, " %"))):
            self.assertEqual((field.minimum(), field.maximum(), field.decimals(), field.suffix()), expected)
        panel.patient.setText("fixture-alpha")
        panel.nickname.setText(" 示例 ")
        panel.age.setValue(120)
        panel.duration.setValue(120)
        panel.target.setValue(10)
        panel.adaptive.setChecked(False)
        panel.slowdown.setValue(1)
        panel.reduction.setValue(0)
        panel.reference_cap.setValue(50)
        panel.comparison_context = {"workload": "fixture-load"}
        panel.mode.setCurrentIndex(panel.mode.findData("deepseek"))
        panel.enabled.setChecked(False)
        self.button("保存配置").click()
        saved = json.loads(self.owner._profile_path().read_text(encoding="utf-8"))
        self.assertEqual(saved, {"profile": {"patient_id": "fixture-alpha", "nickname": "示例", "age": 120},
            "config": {**default, "duration_seconds": 7200, "reference_seconds": 10, "slowdown_percent": 1,
                       "duration_reduction_percent": 0, "max_reference_increase_percent": 50, "auto_adapt": False,
                       "comparison_context": {"workload": "fixture-load", "question_policy": "cadence3-v1-threshold1-cooldown30"}},
            "mode": "deepseek"})

    def test_patient_switch_legacy_config_and_draft_isolation(self):
        panel = self.panel
        panel.patient.setText("alpha")
        path = self.owner._profile_path()
        path.parent.mkdir()
        path.write_text('{"profile":{"nickname":"甲"},"config":{"duration_seconds":420}}', encoding="utf-8")
        self.owner.load_coach_config()
        self.assertEqual((panel.nickname.text(), panel.duration.value()), ("甲", 7))
        panel.notes.setPlainText("甲的草稿")
        for patient, broken in (("beta", None), ("damaged", "{"), ("mismatch", '{"profile":{"patient_id":"alpha"}}')):
            with self.subTest(patient=patient):
                panel.patient.setText(patient)
                if broken:
                    self.owner._profile_path().write_text(broken, encoding="utf-8")
                self.owner.load_coach_config()
                self.assertEqual((panel.nickname.text(), panel.notes.toPlainText(), panel.duration.value()), ("", "", 5))
        panel.patient.setText("alpha")
        self.owner.load_coach_config()
        self.assertEqual((panel.nickname.text(), panel.notes.toPlainText(), panel.duration.value()), ("甲", "甲的草稿", 7))

    def test_note_buttons_save_to_original_patient(self):
        panel = self.panel
        save_note = self.button("保存观察备注")
        panel.patient.setText("alpha")
        panel.notes.setPlainText("甲的草稿")
        panel.patient.setText("beta")
        panel.notes.setPlainText("乙的观察")
        save_note.click()
        panel.patient.setText("alpha")
        self.owner.load_coach_config()
        save_note.click()
        panel.patient.setText("invalid / id")
        panel.notes.setPlainText("无效编号下保留输入")
        save_note.click()
        self.assertEqual(panel.notes.toPlainText(), "无效编号下保留输入")
        self.assertIn("未保存", panel.status.text())
        records = [json.loads(line) for path in (self.directory / "journal").glob("*.jsonl")
                   for line in path.read_text(encoding="utf-8").splitlines()]
        self.assertCountEqual([(row["patient"], row["data"]["text"]) for row in records],
                              [("alpha", "甲的草稿"), ("beta", "乙的观察")])
        self.assertEqual(self.owner.actions, [("clinician_note", "乙的观察"), ("clinician_note", "甲的草稿")])

    def test_save_open_write_and_commit_failure(self):
        class OpenFailure(QSaveFile):
            def open(self, mode):
                return False

        class ShortWrite(QSaveFile):
            def write(self, data):
                return super().write(data[:10])

        class CommitFailure(QSaveFile):
            def commit(self):
                self.cancelWriting()
                return super().commit()

        self.panel.nickname.setText("保存的值")
        button = self.button("保存配置")
        button.click()
        path = self.owner._profile_path()
        original = path.read_bytes()
        self.panel.nickname.setText("未保存的值")
        for target in (OpenFailure, ShortWrite, CommitFailure):
            with self.subTest(target=target.__name__), patch.object(UIAgent, "QSaveFile", target):
                button.click()
                self.assertIn("保存失败", self.panel.status.text())
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(self.panel.nickname.text(), "未保存的值")
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_review_actions_reject_stale_response_and_require_approval(self):
        panel = self.panel
        self.assertTrue(panel.review_group.isHidden() and panel.next_duration_group.isHidden())
        plan = {"id": "duration", "patient": "research-demo", "proposed_seconds": 255,
                "source_session": "previous-session", "confirmation_event_id": "event", "source_training_version": 2,
                "status": "pending"}
        review = {"id": "review", "patient": "research-demo", "session": "previous-session",
                  "payload": {"finished_at": 1700000000, "source_event_id": "event",
                              "measured_window": {"total_observations": 3, "observations": {"evidence_cycle_ids": ["cycle-1"]}},
                              "fatigue": {"first_seconds": 75}}}
        request = {"command": "training_reviews", "patient": "research-demo", "session": "current-session"}
        result = {"pending": [review], "next_duration": plan}
        for change in ({"patient": "another"}, {"session": "stale"}):
            self.owner._coach_response({"request": {**request, **change}, "result": result})
            self.assertTrue(panel.review_group.isHidden() and panel.next_duration_group.isHidden())
        self.owner._coach_response({"request": request, "result": result})
        self.assertTrue(panel.review_group.isVisible() and panel.next_duration_group.isVisible())
        self.assertTrue(panel.use_next_duration.isHidden())
        panel.approve_summary.click()
        panel.approve_next_duration.click()
        self.assertEqual(self.owner.requests, [
            {"command": "approve_training_review", "memory_id": "review", "source_session": "previous-session", "source_event_id": "event"},
            {"command": "approve_next_duration", "memory_id": "duration"}])
        panel.show_next_duration({**plan, "status": "approved"})
        self.assertTrue(panel.approve_next_duration.isHidden())
        self.assertTrue(panel.use_next_duration.isVisible())
        self.assertFalse(panel.use_next_duration.isChecked())
        self.assertFalse(panel.resume.isEnabled())
        self.assertFalse(panel.confirm_duration.isEnabled())
        panel.resume.setEnabled(True)
        panel.resume.click()
        self.assertEqual(self.owner.actions, ["resume"])

    def test_confirm_duration_persists_exactly_once(self):
        training = UIAgent.TrainingSession({"reference_seconds": 0.8})
        training.tick(75)
        for index in range(3):
            training.observe({"cycle_id": f"fixture-{index}", "circle": 1.4,
                              "foot_phases": {side: {"stance_seconds": .95, "swing_seconds": .45}
                                              for side in ("left", "right")}})
        training.feedback("mild_fatigue", "fixture-feedback")
        self.assertIsNotNone(training.pending_duration_proposal)
        self.assertEqual(training.target_duration, 300)
        self.owner.training_session = training
        self.owner.journal = self.owner._open_journal(self.owner._coach_scope())
        self.panel.confirm_duration.setEnabled(True)
        self.panel.confirm_duration.click()
        self.panel.confirm_duration.click()
        self.assertEqual(training.target_duration, 255)
        events = self.owner.journal.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(events), 1)
        self.assertEqual(json.loads(events[0])["data"]["target_duration_seconds"], 255)
        self.assertEqual(self.owner.actions, ["sync_game"])

    def test_next_duration_preflight_requires_current_selection(self):
        panel = self.panel
        panel.show_next_duration({"id": "confirmed", "patient": "research-demo", "proposed_seconds": 255,
                                  "source_session": "previous-session", "confirmation_event_id": "event",
                                  "source_training_version": 2, "status": "approved"})
        request = {"command": "validate_next_duration", **self.owner._coach_scope(),
                   "preflight": "current-preflight", "conditions": None}
        result = {"plan": {"memory_id": "confirmed"}}
        self.owner._duration_preflight = "current-preflight"
        self.owner._coach_response({"request": {**request, "preflight": "stale"}, "result": result})
        self.assertEqual(self.owner._duration_preflight, "current-preflight")
        self.owner._coach_response({"request": request, "result": result})
        self.assertEqual(self.owner.actions, [])
        self.assertIsNone(self.owner._duration_preflight)
        panel.use_next_duration.setChecked(True)
        self.owner._duration_preflight = "current-preflight"
        self.owner._coach_response({"request": request, "result": result})
        self.assertEqual(len(self.owner.actions), 1)
        profile, config, plan = self.owner.actions[0]
        self.assertEqual((profile["patient_id"], config["duration_seconds"], plan["memory_id"]),
                         ("research-demo", 300, "confirmed"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
