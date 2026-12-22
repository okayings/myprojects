"""Patient-only 3D view. The existing gait pipeline calls the same game API.

All models and browser libraries are local; only static assets are served on
127.0.0.1. Clinical data travels inside Qt WebChannel, never to a remote site.
"""
import json
import math
import threading
import uuid
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PyQt5.QtCore import QObject, QUrl, Qt, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QMainWindow, QVBoxLayout, QWidget
from PyQt5.QtWebChannel import QWebChannel
from PyQt5.QtWebEngineWidgets import QWebEnginePage, QWebEngineSettings, QWebEngineView

from patient_audio import GentlePromptVoice
from patient_training_score import WalkingScoreTracker, default_config, validate_config


ASSET_ROOT = Path(__file__).with_name("patient3d_assets")


class _AssetHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def list_directory(self, path):
        self.send_error(403)
        return None

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()


class PatientBridge(QObject):
    event = pyqtSignal(str)
    coin_pickup = pyqtSignal(str, int, int)
    audio_feedback = pyqtSignal(str, int, str, str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.sequence = 0
        self.state = {}
        self.reset()

    def reset(self, sound_enabled=True):
        self.state = dict(session=str(uuid.uuid4()), status="idle", preview=False, cycles=0,
                          steps=0, coins=0, goal=80, pair=None, reference=None,
                          cue="", pending_side=None, next_coin_step=2)
        self.state["training_score"] = None
        self.state["pickup_sound_enabled"] = sound_enabled
        self.emit_event("reset", self.state.copy())

    def emit_event(self, kind, data):
        self.sequence += 1
        envelope = dict(schema=2, seq=self.sequence, session=self.state["session"],
                        kind=kind, data=data)
        self.event.emit(json.dumps(envelope, ensure_ascii=False, allow_nan=False))

    @pyqtSlot()
    def ready(self):
        # Reopening/reloading shows a snapshot; received steps are not replayed.
        snapshot = self.state.copy()
        self.emit_event("snapshot", snapshot)

    @pyqtSlot(str, int, int)
    def coinCollected(self, session, coin_id, step_ordinal):
        self.coin_pickup.emit(session, coin_id, step_ordinal)

    sound_changed = pyqtSignal(bool)

    @pyqtSlot(bool)
    def setPickupSound(self, enabled):
        self.sound_changed.emit(enabled)

    @pyqtSlot(str, int, str, str, str)
    def audioResult(self, session, request_id, kind, status, detail):
        self.audio_feedback.emit(session, request_id, kind, status, detail)


class _GamePage(QWebEnginePage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.console_errors = []

    def javaScriptConsoleMessage(self, level, message, line, source):
        if level == QWebEnginePage.ErrorMessageLevel:
            self.console_errors.append(str(message))
            print(f"Patient3D: {message} ({Path(source).name}:{line})")


class PatientGame3D(QWidget):
    """Adapter for the unmodified UI3.0 measurement/cycle/step interface."""
    voice_result = pyqtSignal(int, str, str)

    def __init__(self, parameter_module, parent=None):
        super().__init__(parent)
        self.parameter_module = parameter_module
        self.bridge = PatientBridge(self)
        self.received_steps = set()
        self.received_cycles = set()
        self.pending_score_config = default_config()
        self.score_tracker = WalkingScoreTracker(self.pending_score_config, self.bridge.state["session"])
        self.bridge.state["training_score"] = self.score_tracker.snapshot()
        self.reward_steps = {}
        self.sounded_coins = set()
        self.pickup_sound_enabled = True
        self.audio_request_id = 0
        self.audio_requests = {}
        self.audio_status = "loading"
        self.bridge.coin_pickup.connect(self._coin_collected)
        self.bridge.sound_changed.connect(self.set_pickup_sound)
        self.bridge.audio_feedback.connect(self._audio_feedback)
        self.active = self.ended = False
        self._shutdown = False
        handler = partial(_AssetHandler, directory=str(ASSET_ROOT))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.web = QWebEngineView(self)
        self.page = _GamePage(self.web)
        self.web.setPage(self.page)
        self.channel = QWebChannel(self.page)
        self.channel.registerObject("strideBridge", self.bridge)
        self.page.setWebChannel(self.channel)
        # The local training app is started by the clinician, outside the HTML.
        # Its cached prompts must not depend on a second click in the patient view.
        self.web.settings().setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        self.web.settings().setAttribute(QWebEngineSettings.FullScreenSupportEnabled, True)
        self.page.fullScreenRequested.connect(self._fullscreen)
        self.web.setContextMenuPolicy(Qt.NoContextMenu)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.web)
        self.web.setUrl(QUrl(f"http://127.0.0.1:{self.server.server_port}/index.html"))

    def _fullscreen(self, request):
        request.accept()
        self.window().showFullScreen() if request.toggleOn() else self.window().showNormal()

    def showEvent(self, event):
        super().showEvent(event)
        # A hidden browser may throttle rendering. Resume at the real current
        # totals rather than playing back a queue of old steps after reopening.
        self.bridge.ready()

    @property
    def coins(self):
        return self.bridge.state["coins"]

    @property
    def completed_cycles(self):
        return self.bridge.state["cycles"]

    @property
    def progress(self):
        return min(1.0, self.bridge.state["steps"] / self.bridge.state["goal"])

    def reset_session(self):
        self.active = self.ended = False
        self.received_steps.clear()
        self.received_cycles.clear()
        self.reward_steps.clear()
        self.sounded_coins.clear()
        self.audio_requests.clear()
        self.bridge.reset(self.pickup_sound_enabled)
        self.score_tracker = WalkingScoreTracker(self.pending_score_config, self.bridge.state["session"])
        self.bridge.state["training_score"] = self.score_tracker.snapshot()
        self.bridge.emit_event("training_score", self.bridge.state["training_score"])

    def begin_session(self):
        self.reset_session()
        self.active = True
        self.bridge.state["status"] = "running"
        self.bridge.emit_event("begin", self.bridge.state.copy())
        self.parameter_module._debug("walking_score_configured", session=self.bridge.state["session"],
                                     config=self.score_tracker.config)

    def configure_scores(self, config):
        # A changed target must never retroactively change an ongoing session.
        self.pending_score_config = validate_config(config)
        if not self.active and self.score_tracker.engine.accepted == 0:
            self.score_tracker = WalkingScoreTracker(self.pending_score_config, self.bridge.state["session"])
            self.bridge.state["training_score"] = self.score_tracker.snapshot()
            self.bridge.emit_event("training_score", self.bridge.state["training_score"])

    def accept_score_records(self, records, epoch_origin):
        changed = False
        def order(item):
            value = item.get("ed")
            return value if isinstance(value, (int, float)) and math.isfinite(value) else math.inf
        for record in sorted(records or [], key=order):
            result, confirmations = self.score_tracker.process_final(record, epoch_origin)
            self.parameter_module._debug("walking_score_audit", session=self.bridge.state["session"],
                                         cycle_id=record.get("cycle_id"),
                                         detector_quality_score=record.get("score"),
                                         result=result, confirmations=confirmations)
            changed |= result["accepted"]
        if changed:
            self.bridge.state["training_score"] = self.score_tracker.snapshot()
            self.bridge.emit_event("training_score", self.bridge.state["training_score"])

    def write_score_summary(self, file_obj):
        file_obj.write("\n步行训练评分（独立于周期检测质量分）:\n")
        file_obj.write(json.dumps(dict(config=self.score_tracker.config,
                                       latest=self.score_tracker.snapshot()), ensure_ascii=False, indent=2))
        file_obj.write("\n")

    def set_pickup_sound(self, enabled):
        self.pickup_sound_enabled = bool(enabled)
        self.bridge.state["pickup_sound_enabled"] = self.pickup_sound_enabled
        self.bridge.emit_event("pickup_sound_setting", {"enabled": self.pickup_sound_enabled})
        if not enabled:
            self.bridge.emit_event("coin_audio_stop", {})

    def _coin_collected(self, session, coin_id, step_ordinal):
        if (session != self.bridge.state["session"] or self.reward_steps.get(coin_id) != step_ordinal
                or coin_id in self.sounded_coins):
            return
        self.sounded_coins.add(coin_id)
        queued = False
        if self.active and self.isVisible() and self.pickup_sound_enabled:
            queued = self._play_coin_sound(coin_id, step_ordinal)
        self.parameter_module._debug("game3d_coin_pickup_received", session=session, coin_id=coin_id,
                                     step_ordinal=step_ordinal, sound_requested=queued,
                                     game_active=self.active, window_visible=self.isVisible(),
                                     sound_enabled=self.pickup_sound_enabled)
        if not queued:
            self.parameter_module._debug("game3d_coin_pickup", session=session, coin_id=coin_id,
                                         step_ordinal=step_ordinal, sound_played=False,
                                         sound_requested=False, audio_status="skipped")

    def _audio_request(self, kind, **details):
        self.audio_request_id += 1
        request_id = self.audio_request_id
        self.audio_requests[request_id] = dict(kind=kind, **details)
        self.bridge.emit_event(kind + "_audio", dict(request_id=request_id, **details))
        return request_id

    def _play_coin_sound(self, coin_id, step_ordinal):
        self._audio_request("coin", coin_id=coin_id, step_ordinal=step_ordinal)
        return True

    def request_voice(self, files):
        return self._audio_request("voice", files=list(files))

    def stop_voice(self, request_id):
        self.bridge.emit_event("voice_audio_stop", dict(request_id=request_id))
        self.audio_requests.pop(request_id, None)

    def _audio_feedback(self, session, request_id, kind, status, detail):
        if session != self.bridge.state["session"]:
            return
        if kind == "engine" and request_id == 0:
            self.audio_status = status
            self.parameter_module._debug("patient_audio_backend", status=status, detail=detail,
                                         backend="web_audio")
            return
        request = self.audio_requests.get(request_id)
        if request is None or request["kind"] != kind:
            return
        if kind == "voice":
            self.voice_result.emit(request_id, status, detail)
        elif kind == "coin" and status in ("started", "error", "cancelled"):
            if not request.get("pickup_logged"):
                request["pickup_logged"] = True
                self.parameter_module._debug("game3d_coin_pickup", session=session,
                                             coin_id=request["coin_id"], step_ordinal=request["step_ordinal"],
                                             sound_played=status == "started", sound_requested=True,
                                             audio_status=status)
            self.parameter_module._debug("game3d_coin_sound", session=session,
                                         coin_id=request["coin_id"], step_ordinal=request["step_ordinal"],
                                         sound_played=status == "started", status=status, reason=detail)
        if status in ("ended", "error", "cancelled"):
            self.audio_requests.pop(request_id, None)

    def accept_cycle(self, record, reference):
        identity = str(record["cycle_id"])
        if identity in self.received_cycles:
            return
        phases = record["foot_phases"]
        pair = [float(phases[side]["stance_seconds"]) for side in ("left", "right")]
        if not all(math.isfinite(value) and value > 0 for value in pair):
            return
        self.received_cycles.add(identity)
        state = self.bridge.state
        state["cycles"] += 1
        state["pair"] = pair
        state["reference"] = float(reference) if reference is not None else None
        self.bridge.emit_event("cycle", dict(cycle_id=record["cycle_id"], cycles=state["cycles"],
                                             pair=pair, reference=state["reference"],
                                             duration=float(record["circle"])))

    def award_steps(self, steps):
        accepted = []
        for step in steps or []:
            if step.get("side") not in ("left", "right"):
                continue
            identity = str(step["step_id"])
            if identity in self.received_steps:
                continue
            self.received_steps.add(identity)
            state = self.bridge.state
            state["steps"] += 1
            side = step["side"]
            reward = None
            if state["pending_side"] is None:
                state["pending_side"] = side
            elif state["pending_side"] != side:
                state["coins"] += 1
                reward = state["coins"]
                self.reward_steps[reward] = state["steps"]
                self.parameter_module._debug("game3d_pair_completed", coin_id=reward,
                                             first_side=state["pending_side"], second_side=side,
                                             step_ordinal=state["steps"])
                state["pending_side"] = None
            # A new same-side event still advances one cell, but cannot
            # complete a bilateral reward. The next coin remains ahead.
            state["next_coin_step"] = state["steps"] + (1 if state["pending_side"] else 2)
            accepted.append(dict(step_id=identity, side=step["side"],
                                 ordinal=state["steps"], coin=reward,
                                 next_coin_step=state["next_coin_step"],
                                 pending_side=state["pending_side"],
                                 contact_time=float(step["contact_time"])))
            self.parameter_module._debug("game3d_step_received", step_id=identity,
                                         side=step["side"], steps=state["steps"], coins=self.coins)
        if accepted:
            self.bridge.emit_event("steps", dict(steps=accepted, coins=self.coins))

    def update_live_pose(self, legs, captured_at, feet=None, source_at=None):
        # Keep the doctor's existing API. The patient game now plays authored
        # whole-body steps from completed foot events, not per-frame retargeting.
        return

    def pause_session(self):
        self.active = False
        self.bridge.state["status"] = "paused"
        self.bridge.emit_event("pause", dict(coins=self.coins))

    def finish_session(self):
        self.pause_session()
        self.ended = True
        self.bridge.state["status"] = "finished"
        self.bridge.emit_event("finish", dict(coins=self.coins))

    def set_cue(self, text):
        self.bridge.state["cue"] = text
        self.bridge.emit_event("cue", dict(text=text))

    def shutdown(self):
        if not self._shutdown:
            self._shutdown = True
            self.page.setAudioMuted(True)
            self.web.stop()
            self.server.shutdown()
            self.server.server_close()


def make_patient_window(doctor, legacy):
    class WebPatientCue(legacy.PatientCue):
        def __init__(self, game):
            self.game = game
            super().__init__()
            self.timer.timeout.connect(lambda: game.set_cue(""))

        def _create_speech(self):
            return GentlePromptVoice(ASSET_ROOT / "audio" / "voice", None,
                                     self.game.parameter_module._debug, self, playback=self.game,
                                     fallback_factory=super()._create_speech)

        def show(self):
            # Preserve the original speech/repeat rules; the HTML draws text.
            self.game.set_cue(self.text())

        def clear_overlay(self):
            super().clear_overlay()
            self.game.set_cue("")

    class PatientWindow3D(QMainWindow):
        def __init__(self):
            super().__init__(doctor, Qt.Window)
            self.setWindowTitle("患者端 · 步行花园 · 三维体验副本")
            self.resize(1280, 900)
            self.setMinimumSize(720, 700)
            self.game = PatientGame3D(legacy.parameter_get, self)
            self.cue = WebPatientCue(self.game)
            self.setCentralWidget(self.game)

        def closeEvent(self, event):
            self.cue.reset()
            super().closeEvent(event)

    return PatientWindow3D()


def configure_score_dialog(game, parent=None):
    from PyQt5.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                                QFormLayout, QLabel, QLineEdit, QMessageBox)

    dialog = QDialog(parent)
    dialog.setWindowTitle("步行评分设置")
    dialog.setMinimumWidth(480)
    layout = QVBoxLayout(dialog)
    note = QLabel("设置在下一次开始测量时生效。近期分与阶段分分别计算。")
    note.setWordWrap(True)
    layout.addWidget(note)
    form = QFormLayout()
    config = game.pending_score_config
    window = QComboBox()
    for value in (5, 10):
        window.addItem(f"此前 {value} 个完整周期", value)
    window.setCurrentIndex(0 if config["window"] == 5 else 1)
    form.addRow("近期评分参照", window)
    stage_enabled = QCheckBox("使用明确设置的阶段目标")
    stage = config["stage"]
    stage_enabled.setChecked(stage is not None)
    form.addRow("阶段评分", stage_enabled)
    reference = QLineEdit(str(stage["reference_seconds"]) if stage else "")
    reference.setPlaceholderText("双侧平均支撑时间，单位秒")
    source = QLineEdit(stage["source"] if stage else "")
    source.setPlaceholderText("填写目标依据或来源")
    form.addRow("阶段目标（s）", reference)
    form.addRow("目标来源", source)
    for widget in (reference, source):
        widget.setEnabled(stage is not None)
        stage_enabled.toggled.connect(widget.setEnabled)
    layout.addLayout(form)
    current = game.score_tracker.snapshot()
    def text(value):
        return "—" if value is None else f"{value:.1f}"
    layout.addWidget(QLabel(f"本次最近评分：{text(current['recent']['score_100'])} / 100\n"
                           f"本次阶段评分：{text(current['stage']['score_100'])} / 100"))
    buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Save).setText("保存设置")
    buttons.button(QDialogButtonBox.Cancel).setText("取消")
    layout.addWidget(buttons)
    buttons.rejected.connect(dialog.reject)
    def apply():
        try:
            updated = {**default_config(), "window": window.currentData()}
            if stage_enabled.isChecked():
                updated["stage"] = dict(reference_seconds=float(reference.text()),
                                        source=source.text().strip(), version=str(uuid.uuid4()),
                                        kind="configured")
            game.configure_scores(updated)
        except (ValueError, TypeError) as exc:
            QMessageBox.warning(dialog, "请检查评分设置", str(exc))
            return
        dialog.accept()
    buttons.accepted.connect(apply)
    dialog.exec_()
