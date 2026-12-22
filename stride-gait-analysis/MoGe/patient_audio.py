"""Nonblocking local prompt requests; audio is decoded by the patient browser."""
import json
import re
from pathlib import Path

from PyQt5.QtCore import QObject


class GentlePromptVoice(QObject):
    def __init__(self, directory, fallback, debug, parent=None, *, playback=None, fallback_factory=None):
        super().__init__(parent)
        self.directory = Path(directory)
        self.fallback = fallback
        self.fallback_factory = fallback_factory
        self.playback = playback
        self.debug = debug
        self.phrases = {}
        self.current_text = ""
        self.fallback_used = False
        self.last_files = []
        self.request_id = None
        self.playing = False
        if playback is not None:
            playback.voice_result.connect(self._on_result)
        try:
            manifest = json.loads((self.directory / "voice_manifest.json").read_text(encoding="utf-8"))
            self.voice_name = manifest["voice"]
            self.phrases = manifest["phrases"]
        except (OSError, ValueError, KeyError):
            self.voice_name = "system_fallback"

    def stop(self):
        self.current_text = ""
        self.playing = False
        if self.playback is not None and self.request_id is not None:
            self.playback.stop_voice(self.request_id)
        self.request_id = None
        if self.fallback_used and self.fallback is not None:
            self.fallback.stop()

    def say(self, text):
        if text == self.current_text and self.playing:
            return
        self.stop()
        self.current_text = text
        self.fallback_used = False
        parts = [part.strip() for part in re.split(r"[。\n]+", text) if part.strip()]
        paths = [self.directory / self.phrases[part]["file"] for part in parts if part in self.phrases]
        if len(paths) != len(parts) or not paths or not all(path.is_file() for path in paths):
            self._use_fallback("missing_cached_prompt")
            return
        self.last_files = [path.name for path in paths]
        if self.playback is None:
            self._use_fallback("missing_browser_audio")
            return
        self.playing = True
        self.request_id = self.playback.request_voice(self.last_files)
        self.debug("patient_voice_requested", text=text, voice=self.voice_name, files=self.last_files,
                   request_id=self.request_id)

    def _on_result(self, request_id, status, detail):
        if request_id != self.request_id:
            return
        if status == "started":
            self.debug("patient_voice_played", text=self.current_text, voice=self.voice_name,
                       files=self.last_files, request_id=request_id, backend="web_audio")
        elif status in ("ended", "cancelled"):
            self.playing = False
        elif status == "error" and self.current_text:
            self._use_fallback(detail)

    def _use_fallback(self, reason):
        if self.fallback_used:
            return
        self.fallback_used = True
        self.playing = False
        if self.playback is not None and self.request_id is not None:
            self.playback.stop_voice(self.request_id)
        self.debug("patient_voice_fallback", text=self.current_text, reason=reason)
        if self.fallback is None and self.fallback_factory is not None:
            self.fallback = self.fallback_factory()
        if self.fallback is not None:
            self.fallback.say(self.current_text)
