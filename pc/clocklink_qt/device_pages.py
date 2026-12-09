import datetime as dt
from pathlib import Path
import zipfile

from PySide6.QtWidgets import QComboBox, QFileDialog, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from .style import button, label


class DiagnosticsPage(QWidget):
    def __init__(self, backend, parent=None):
        super().__init__(parent)
        self.backend = backend
        self.session = {}
        self.capable = False
        self.pending = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        layout.addWidget(label("ClockLink1 · 115200 8N1", "muted"))
        toolbar = QHBoxLayout()
        self.send = button("发送查询", self.send_query, primary=True)
        self.send.setEnabled(False)
        self.query = QComboBox()
        self.query.setAccessibleName("串口诊断命令")
        self.query.addItems(("PING", "GET", "STATUS", "INFO", "KEYS", "FACE GET+", "ALARM GET"))
        toolbar.addWidget(self.query, 1)
        toolbar.addWidget(self.send)
        layout.addLayout(toolbar)
        capture = QHBoxLayout()
        self.start = button("开始 24 小时采集", self.toggle_recording, primary=True)
        self.mark = button("标记操作", self.mark_operation)
        self.export = button("导出日志", self.export_recording)
        capture.addWidget(self.start)
        capture.addWidget(self.mark)
        capture.addWidget(self.export)
        capture.addStretch()
        layout.addLayout(capture)
        self.progress = label("采集期间暂停自动校时，继续比较网络时源。", "muted")
        self.progress.setWordWrap(True)
        layout.addWidget(self.progress)
        self.log = QPlainTextEdit(self, readOnly=True)
        self.log.setAccessibleName("连接与串口查询记录")
        self.log.setMaximumBlockCount(200)
        self.log.setMinimumHeight(258)
        layout.addWidget(self.log, 1)
        self.set_recording(None)

    def append(self, text):
        self.log.appendPlainText(f"{dt.datetime.now():%H:%M:%S}  {text}")

    def send_query(self):
        command = self.query.currentText()
        self.append(f"> {command}")
        self.backend.call("control", lambda _ok, result: self.append(result), setting="query", value=command)

    def set_recording(self, session, capable=None):
        if capable is not None:
            self.capable = capable
        self.session = session or {}
        active = self.session.get("active", False)
        self.start.setText("停止采集" if active else "开始 24 小时采集")
        self.start.setEnabled(self.backend.available and not self.pending and (active or self.capable))
        self.mark.setEnabled(active and not self.pending)
        self.export.setEnabled(not active and bool(self.session.get("file") or self.latest_recording()))
        if session:
            samples = session.get("samples", 0)
            missed = session.get("dropped", 0)
            if active:
                text = f"采集中 · 已收 {samples:,} 条 · 缺 {missed:,} 条 · 预计结束 {session['ends_beijing']}（北京时间）"
            else:
                text = f"采集已停止 · 共 {samples:,} 条 · 缺 {missed:,} 条"
            self.progress.setText(text)
        else:
            self.progress.setText("采集期间暂停自动校时，继续比较网络时源。")

    def toggle_recording(self):
        action = "diagnostics_stop" if self.session.get("active") else "diagnostics_start"
        self.pending = True
        self.set_recording(self.session)
        self.backend.call(action, self.recording_done)

    def recording_done(self, ok, result):
        self.pending = False
        if ok:
            self.set_recording(result)
        else:
            self.append(str(result))
            self.set_recording(self.session)

    def mark_operation(self):
        self.backend.call("diagnostics_mark", self.marked, label="手动操作")

    def marked(self, ok, result):
        self.append("已在采集日志中标记操作。" if ok else str(result))

    def latest_recording(self):
        return next(iter(sorted((self.backend.data / "diagnostics").glob("ClockLink-timing-*.jsonl"), reverse=True)), None)

    def export_recording(self):
        source = self.session.get("file") or self.latest_recording()
        if not source:
            return
        source = Path(source)
        path, _ = QFileDialog.getSaveFileName(self, "导出时序采集", source.stem + ".zip", "ZIP (*.zip)")
        if not path:
            return
        try:
            with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bundle:
                bundle.write(source, source.name)
        except OSError as error:
            self.append(f"导出失败 · {error}")
        else:
            self.append("采集日志已导出。")
