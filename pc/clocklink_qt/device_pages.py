import datetime as dt

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QPlainTextEdit, QVBoxLayout, QWidget

from .style import button, label


class DiagnosticsPage(QWidget):
    def __init__(self, backend, on_upgrade, parent=None):
        super().__init__(parent)
        self.backend = backend
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)
        layout.addWidget(label("ClockLink1 · 115200 8N1", "muted"))
        toolbar = QHBoxLayout()
        self.send = button("发送查询", self.send_query, primary=True)
        self.send.setEnabled(False)
        self.upgrade = button("选择固件包…", on_upgrade)
        self.upgrade.setEnabled(False)
        self.query = QComboBox()
        self.query.setAccessibleName("串口诊断命令")
        self.query.addItems(("PING", "GET", "STATUS", "INFO", "KEYS", "FACE GET+", "ALARM GET"))
        toolbar.addWidget(self.query, 1)
        toolbar.addWidget(self.send)
        toolbar.addWidget(self.upgrade)
        layout.addLayout(toolbar)
        self.log = QPlainTextEdit(self, readOnly=True)
        self.log.setAccessibleName("连接与串口查询记录")
        self.log.setMaximumBlockCount(200)
        self.log.setMinimumHeight(258)
        layout.addWidget(self.log, 1)

    def append(self, text):
        self.log.appendPlainText(f"{dt.datetime.now():%H:%M:%S}  {text}")

    def send_query(self):
        command = self.query.currentText()
        self.append(f"> {command}")
        self.backend.call("control", lambda _ok, result: self.append(result), setting="query", value=command)
