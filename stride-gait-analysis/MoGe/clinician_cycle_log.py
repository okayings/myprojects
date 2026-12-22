"""Presentation of finalized cycles; no detection or quality decisions here."""
import math
from datetime import datetime, timedelta, timezone

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QFont, QTextBlockFormat, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import (QCheckBox, QGroupBox, QHBoxLayout, QLabel,
                            QPlainTextEdit, QSizePolicy, QVBoxLayout)


WHITE = "#ffffff"
SLOW = "#fff0b8"
FAST = "#f8d1ce"
BEIJING = timezone(timedelta(hours=8))


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def support_pace(value, reference, tolerance=0.10):
    if not finite(value) or value <= 0:
        return "missing", "暂无完整支撑时间", WHITE
    if not finite(reference) or reference <= 0:
        return "pending", "参考线建立中", WHITE
    if value > reference * (1 + tolerance) + 1e-9:
        return "slow", "偏慢", SLOW
    if value < reference * (1 - tolerance) - 1e-9:
        return "fast", "偏快", FAST
    return "within", "范围内", WHITE


def seconds(value):
    return f"{value:.3f} s" if finite(value) and value > 0 else "—"


def beijing_time(value):
    if not finite(value):
        return "—"
    try:
        return datetime.fromtimestamp(value, BEIJING).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    except (ValueError, OSError, OverflowError):
        return "—"


class ClinicianCycleLog(QGroupBox):
    def __init__(self, parent=None, tolerance=0.10):
        super().__init__("步态周期实时日志", parent)
        self.tolerance = tolerance
        self.reference = None
        self.entries = []
        self.seen = set()
        self._writing = False
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.setMinimumHeight(190)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 9)
        layout.setSpacing(5)
        top = QHBoxLayout()
        self.count_label = QLabel("已记录 0 个周期")
        top.addWidget(self.count_label)
        top.addStretch(1)
        self.follow = QCheckBox("跟随最新")
        self.follow.setChecked(True)
        self.follow.toggled.connect(self._follow_changed)
        top.addWidget(self.follow)
        layout.addLayout(top)
        self.reference_label = QLabel("参考线建立中 · 左右足：白色范围内  黄偏慢  红偏快")
        self.reference_label.setWordWrap(True)
        self.reference_label.setStyleSheet("font-size: 15px; color: #526a60;")
        layout.addWidget(self.reference_label)
        self.editor = QPlainTextEdit()
        self.editor.setReadOnly(True)
        self.editor.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.editor.setPlaceholderText("等待确认周期，新的记录会自动显示在这里。")
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(18)
        self.editor.setFont(font)
        self.editor.setMinimumHeight(90)
        self.editor.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Ignored)
        self.editor.setStyleSheet("QPlainTextEdit { background:white; color:#253b35; border:1px solid #dce6de; padding:5px; }")
        self.editor.verticalScrollBar().valueChanged.connect(self._scrolled)
        self.editor.verticalScrollBar().rangeChanged.connect(self._range_changed)
        layout.addWidget(self.editor, 1)

    def _range_changed(self, minimum, maximum):
        if self.follow.isChecked():
            writing = self._writing
            self._writing = True
            self.editor.verticalScrollBar().setValue(maximum)
            self._writing = writing

    def _follow_changed(self, checked):
        if checked:
            bar = self.editor.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _scrolled(self, value):
        if not self._writing and value < self.editor.verticalScrollBar().maximum() - 2:
            self.follow.setChecked(False)

    def reset(self):
        self.entries.clear()
        self.seen.clear()
        self.reference = None
        self.editor.clear()
        self.count_label.setText("已记录 0 个周期")
        self.follow.setChecked(True)
        self._update_reference_label()

    def _update_reference_label(self):
        target = f"当前滚动参考 {self.reference:.3f} s（±{self.tolerance:.0%}）" if self.reference else "参考线建立中"
        self.reference_label.setText(target + " · 左右足：白色范围内  黄偏慢  红偏快")

    def set_reference(self, reference):
        reference = float(reference) if finite(reference) and reference > 0 else None
        if reference == self.reference:
            return
        self.reference = reference
        self._update_reference_label()
        # Each entry retains its own comparison window; a later reference must
        # not reinterpret an earlier cycle or repaint the entire log.

    @staticmethod
    def _matching_reference(record, observations):
        matches = []
        for observed in observations:
            if observed.get("cycle_side") != record.get("cycle_side"):
                continue
            start, end = record.get("st"), record.get("ed")
            other_start, other_end = observed.get("st"), observed.get("ed")
            if not all(finite(t) for t in (start, end, other_start, other_end)):
                continue
            overlap = max(0., min(end, other_end) - max(start, other_start))
            ratio = overlap / max(end - start, other_end - other_start, 1e-9)
            distance = max(abs(start - other_start), abs(end - other_end))
            context = observed.get("support_reference")
            if context is not None and (ratio > .7 or distance <= .12):
                matches.append((ratio, -distance, context))
        if matches:
            return max(matches, key=lambda match: match[:2])[2]
        # Live feedback and the final audit may use opposite anchor feet.
        # In that case retain the last published reference at the final cycle's
        # end, rather than attaching a future window or inventing an identity.
        end = record.get("ed")
        preceding = [observed for observed in observations
                     if finite(end) and finite(observed.get("ed"))
                     and observed["ed"] <= end + 1e-6
                     and observed.get("support_reference") is not None]
        if preceding:
            observed = max(preceding, key=lambda row: row["ed"])
            return {**observed["support_reference"], "association": "latest_reference_before_cycle_end",
                    "reference_observation_id": observed.get("cycle_id")}
        return None

    def update_cycle_references(self, observations):
        """Resolve final records that arrived just before their live observation."""
        self._writing = True
        bar = self.editor.verticalScrollBar()
        saved = bar.value()
        try:
            for entry in self.entries:
                if entry["record"].get("support_reference") is not None:
                    continue
                context = self._matching_reference(entry["record"], observations)
                if context is None:
                    continue
                entry["record"]["support_reference"] = dict(context)
                for block_number, (line, color) in zip(entry["blocks"], self.lines(entry)):
                    block = self.editor.document().findBlockByNumber(block_number)
                    cursor = QTextCursor(block)
                    cursor.setPosition(block.position() + max(0, block.length() - 1), QTextCursor.KeepAnchor)
                    cursor.removeSelectedText()
                    self._write_line(cursor, line, color)
            bar.setValue(bar.maximum() if self.follow.isChecked() else saved)
        finally:
            self._writing = False

    @staticmethod
    def _relative(value, origin):
        return value - origin if finite(value) and finite(origin) else None

    @staticmethod
    def _time(value):
        return f"{value:.3f} s" if finite(value) else "—"

    def lines(self, entry):
        record, origin = entry["record"], entry["origin"]
        phases = record.get("foot_phases") or {}
        reference = (record.get("support_reference") or {}).get("baseline_seconds")
        states = {side: support_pace((phases.get(side) or {}).get("stance_seconds"), reference, self.tolerance)
                  for side in ("left", "right")}
        if reference is None:
            label = "尝试期" if record.get("support_reference") else "当时参考未取得"
            states = {side: (kind, label if kind == "pending" else text, color)
                      for side, (kind, text, color) in states.items()}
        kinds = {state[0] for state in states.values()}
        common = SLOW if kinds == {"slow"} else FAST if kinds == {"fast"} else WHITE
        start = record.get("st", record.get("start"))
        end = record.get("ed", record.get("end"))
        begin = record.get("media_start", self._relative(start, origin))
        finish = record.get("media_end", self._relative(end, origin))
        yield (f"周期 {entry['number']}（记录 {record.get('cycle_id')}）  周期时长 {seconds(record.get('circle', record.get('duration')))}"
               f"  · 视频 {self._time(begin)} → {self._time(finish)}", common)
        yield (f"北京时间  开始 {beijing_time(start)}  · 结束 {beijing_time(end)}", common)
        for side, name in (("left", "左"), ("right", "右")):
            phase = phases.get(side) or {}
            _, label, color = states[side]
            yield (f"{name}足  支撑相 {seconds(phase.get('stance_seconds'))}  · 摆动相 {seconds(phase.get('swing_seconds'))}  · {label}", color)
        source = record.get("cycle_source", record.get("source", "—"))
        source = {"sagittal_foot_events": "侧面足部事件", "event_candidates": "足部事件"}.get(source, source)
        side = {"left": "左足", "right": "右足"}.get(record.get("cycle_side"), "—")
        yield (f"周期来源  {str(source).replace(chr(10), ' ')}  · 参考侧 {side}  · 当时参考 {seconds(reference)}", common)
        yield ("", WHITE)

    @staticmethod
    def _write_line(cursor, line, color):
        block = QTextBlockFormat()
        block.setBackground(QColor(color))
        block.setTopMargin(2)
        block.setBottomMargin(2)
        cursor.setBlockFormat(block)
        text = QTextCharFormat()
        text.setForeground(QColor("#253b35"))
        cursor.insertText(line, text)

    def append_records(self, records, origin, reference_records=None):
        if not records:
            return 0
        added = 0
        self._writing = True
        bar = self.editor.verticalScrollBar()
        saved = bar.value()
        try:
            for record in records or []:
                if (record.get("cycle_confidence", record.get("confidence")) != "VALID"
                        or record.get("audit_exclusion") or record.get("final") is False
                        or record.get("cycle_observation") or record.get("observation")):
                    continue
                identity = record.get("cycle_id")
                if identity is None or str(identity) in self.seen:
                    continue
                self.seen.add(str(identity))
                record = dict(record)
                if "support_reference" not in record:
                    record["support_reference"] = (self._matching_reference(record, reference_records)
                        if reference_records is not None else {"baseline_seconds": self.reference})
                entry = dict(record=record, origin=origin, number=len(self.entries) + 1, blocks=[])
                cursor = QTextCursor(self.editor.document())
                cursor.movePosition(QTextCursor.End)
                for line, color in self.lines(entry):
                    entry["blocks"].append(cursor.blockNumber())
                    self._write_line(cursor, line, color)
                    cursor.insertBlock()
                self.entries.append(entry)
                added += 1
            if added:
                self.count_label.setText(f"已记录 {len(self.entries)} 个周期")
            bar.setValue(bar.maximum() if self.follow.isChecked() else saved)
        finally:
            self._writing = False
        return added

    def write_section(self, file_obj):
        file_obj.write("\n步态周期实时日志（与医护端界面一致）:\n")
        file_obj.write(self.reference_label.text() + "\n")
        if not self.entries:
            file_obj.write("暂无已确认周期\n")
        for entry in self.entries:
            for line, _ in self.lines(entry):
                file_obj.write(line + "\n")
