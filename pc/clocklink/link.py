"""串口 / TCP 连接层：后台读线程 + 行组装 + 统计。

线程模型
--------
- 读线程只做“收字节 -> 切行 -> 回调 on_line”，不碰 Tk 控件。
- GUI 必须把回调内容塞进 queue，由主线程 `after()` 取出后再更新界面。
- 写操作可在任意线程调用，内部加锁；写入的是 `命令 + "\\n"`。
"""

from __future__ import annotations

import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .protocol import DEFAULT_BAUD, LineAssembler, normalize_command

try:
    import serial
except ImportError:  # pragma: no cover - 运行环境缺 pyserial 时给出清晰错误
    serial = None


class LinkError(RuntimeError):
    """打开、读写或连接失败。"""


@dataclass
class LinkStats:
    rx_bytes: int = 0
    rx_lines: int = 0
    tx_bytes: int = 0
    tx_lines: int = 0
    read_errors: int = 0
    dropped_lines: int = 0
    started_at: float = field(default_factory=time.monotonic)

    @property
    def uptime(self) -> float:
        return max(0.0, time.monotonic() - self.started_at)

    def reset(self) -> None:
        self.rx_bytes = self.rx_lines = 0
        self.tx_bytes = self.tx_lines = 0
        self.read_errors = self.dropped_lines = 0
        self.started_at = time.monotonic()


class BaseLink:
    """串口与 TCP 的公共骨架。子类实现 _open_impl / _read_once / _write_impl / _close_impl。"""

    def __init__(
        self,
        on_line: Callable[[str], None],
        on_error: Optional[Callable[[str], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        self._on_line = on_line
        self._on_error = on_error
        self._on_close = on_close
        self.stats = LinkStats()
        self._assembler = LineAssembler()
        self._open = False
        self._closing = False
        self._write_lock = threading.Lock()
        self._reader: Optional[threading.Thread] = None
        self.last_error: Optional[str] = None
        self._close_notified = False

    # -- 子类接口 ---------------------------------------------------------
    def _open_impl(self) -> None:  # pragma: no cover - 抽象
        raise NotImplementedError

    def _read_once(self) -> bytes:  # pragma: no cover - 抽象
        raise NotImplementedError

    def _write_impl(self, payload: bytes) -> None:  # pragma: no cover - 抽象
        raise NotImplementedError

    def _close_impl(self) -> None:  # pragma: no cover - 抽象
        raise NotImplementedError

    @property
    def name(self) -> str:  # pragma: no cover - 抽象
        raise NotImplementedError

    # -- 生命周期 ---------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self._open

    def open(self) -> None:
        if self._open:
            return
        self._open_impl()
        self._open = True
        self._closing = False
        self._close_notified = False
        self._assembler.reset()
        self._reader = threading.Thread(
            target=self._reader_loop, name=f"reader-{self.name}", daemon=True
        )
        self._reader.start()

    def close(self) -> None:
        if not self._open and not self._closing:
            return
        self._closing = True
        self._open = False
        try:
            self._close_impl()
        except Exception:
            pass
        reader = self._reader
        if reader and reader.is_alive() and reader is not threading.current_thread():
            reader.join(timeout=1.0)
        self._reader = None
        self._notify_close()

    def _notify_close(self) -> None:
        if self._close_notified:
            return
        self._close_notified = True
        if self._on_close:
            try:
                self._on_close()
            except Exception:
                pass

    def _fail(self, message: str) -> None:
        if self._closing:
            return
        self.last_error = message
        self.stats.read_errors += 1
        self._open = False
        try:
            self._close_impl()
        except Exception:
            pass
        if self._on_error:
            try:
                self._on_error(message)
            except Exception:
                pass
        self._notify_close()

    # -- 读写 -------------------------------------------------------------
    def _reader_loop(self) -> None:
        while self._open:
            try:
                chunk = self._read_once()
            except Exception as exc:  # 串口拔出 / TCP 断开
                self._fail(str(exc) or exc.__class__.__name__)
                return
            if not chunk:
                continue
            self.stats.rx_bytes += len(chunk)
            lines = self._assembler.feed(chunk)
            self.stats.dropped_lines = self._assembler.dropped_lines
            for line in lines:
                self.stats.rx_lines += 1
                try:
                    self._on_line(line)
                except Exception:
                    # 单个回调异常不能杀死读线程
                    self.stats.read_errors += 1

    def write_line(self, command: str) -> None:
        if not self._open:
            raise LinkError("连接未打开")
        text = normalize_command(command)
        payload = (text + "\n").encode("ascii")
        with self._write_lock:
            try:
                self._write_impl(payload)
            except Exception as exc:
                raise LinkError(f"写入失败：{exc}") from exc
            self.stats.tx_bytes += len(payload)
            self.stats.tx_lines += 1

    # 便于测试/日志
    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self.__class__.__name__} {self.name} open={self._open}>"


class SerialLink(BaseLink):
    """Windows 下的 COMx（CH32V203 CDC 虚拟串口）。"""

    def __init__(
        self,
        port: str,
        baudrate: int = DEFAULT_BAUD,
        on_line: Callable[[str], None] = lambda _line: None,
        on_error: Optional[Callable[[str], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(on_line, on_error, on_close)
        self.port = port
        self.baudrate = int(baudrate)
        self._ser = None

    @property
    def name(self) -> str:
        return self.port

    def _open_impl(self) -> None:
        if serial is None:
            raise LinkError("未安装 pyserial：请运行 python -m pip install pyserial")
        try:
            self._ser = serial.Serial(
                self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.1,
                write_timeout=1.0,
            )
        except Exception as exc:
            raise LinkError(f"打开 {self.port} 失败：{exc}") from exc
        # CDC 设备通常需要主机置位 DTR；CH32 固件不依赖，但置位更通用。
        try:
            self._ser.dtr = True
            self._ser.rts = True
        except Exception:
            pass
        try:
            self._ser.reset_input_buffer()
        except Exception:
            pass

    def _read_once(self) -> bytes:
        assert self._ser is not None
        return self._ser.read(256) or b""

    def _write_impl(self, payload: bytes) -> None:
        assert self._ser is not None
        self._ser.write(payload)

    def _close_impl(self) -> None:
        ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass


class TcpLink(BaseLink):
    """TCP 连接，用于连接本机模拟器，便于无硬件演示/联调。"""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        on_line: Callable[[str], None] = lambda _line: None,
        on_error: Optional[Callable[[str], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
        connect_timeout: float = 2.0,
    ) -> None:
        super().__init__(on_line, on_error, on_close)
        self.host = host
        self.port = int(port)
        self.connect_timeout = connect_timeout
        self._sock: Optional[socket.socket] = None

    @property
    def name(self) -> str:
        return f"tcp://{self.host}:{self.port}"

    def _open_impl(self) -> None:
        try:
            sock = socket.create_connection(
                (self.host, self.port), timeout=self.connect_timeout
            )
        except Exception as exc:
            raise LinkError(f"连接模拟器 {self.host}:{self.port} 失败：{exc}") from exc
        sock.settimeout(0.1)
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        self._sock = sock

    def _read_once(self) -> bytes:
        assert self._sock is not None
        try:
            data = self._sock.recv(256)
        except socket.timeout:
            return b""
        if not data:
            raise ConnectionError("模拟器关闭了连接")
        return data

    def _write_impl(self, payload: bytes) -> None:
        assert self._sock is not None
        self._sock.sendall(payload)

    def _close_impl(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
