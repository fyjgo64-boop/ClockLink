import json
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, Signal


class Backend(QObject):
    ready = Signal()
    event = Signal(str, object)
    log = Signal(str)
    stopped = Signal()

    def __init__(self, parent: QObject, executable: Path, data: Path):
        super().__init__(parent)
        self.executable = executable
        self.data = data
        self.process = QProcess(self)
        self.process.setWorkingDirectory(str(data.parent))
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self._read_error)
        self.process.errorOccurred.connect(self._process_error)
        self.process.finished.connect(self._finished)
        self._sequence = 0
        self._callbacks: dict[int, Callable] = {}
        self._pending = bytearray()
        self._closing = False
        self.available = False

    def start(self):
        self.process.start(str(self.executable), [str(self.data)])

    def call(self, action: str, callback=None, **args):
        if not self.available:
            if callback:
                callback(False, "Rust 核心尚未启动。")
            return
        self._sequence += 1
        request = {"id": self._sequence, "action": action, "args": args}
        payload = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
        if self.process.write(payload) == -1:
            if callback:
                callback(False, "无法向 Rust 核心发送请求。")
            return
        if callback:
            self._callbacks[self._sequence] = callback

    def _read(self):
        self._pending.extend(bytes(self.process.readAllStandardOutput()))
        while True:
            position = self._pending.find(b"\n")
            if position == -1:
                break
            line = bytes(self._pending[:position])
            del self._pending[:position + 1]
            try:
                value = json.loads(line)
            except (ValueError, UnicodeError):
                self.log.emit("Rust 核心返回了无法读取的消息。")
                continue
            event = value.get("event")
            if event == "ready":
                self.available = True
                self.ready.emit()
            elif event == "log":
                self.log.emit(value["data"])
            elif event:
                self.event.emit(event, value["data"])
            else:
                callback = self._callbacks.pop(value.get("id"), None)
                if callback:
                    ok = value["ok"]
                    callback(ok, value.get("result" if ok else "error"))

    def _read_error(self):
        message = bytes(self.process.readAllStandardError()).decode("utf-8", "replace").strip()
        if message:
            self.log.emit(message)

    def _process_error(self, _error):
        if not self._closing:
            self.log.emit(f"Rust 核心错误 · {self.process.errorString()}")
            if self.process.state() == QProcess.ProcessState.NotRunning:
                self._finished()

    def _finished(self, *_):
        self.available = False
        callbacks, self._callbacks = self._callbacks, {}
        for callback in callbacks.values():
            callback(False, "Rust 核心已停止。")
        if not self._closing:
            self.stopped.emit()

    def close(self):
        self._closing = True
        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(1500):
                self.process.terminate()
                if not self.process.waitForFinished(500):
                    self.process.kill()
                    self.process.waitForFinished(500)
