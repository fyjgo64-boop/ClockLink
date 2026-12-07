"""无硬件也能跑通的“虚拟整机”：模拟 STM32 的 ClockLink 回复。

用途
----
1. GUI 的“模拟演示”按钮：答辩/调试界面时不需要接板子。
2. 单元测试：验证 PC 解析器、重连、校时校验。
3. 协议回归：改协议时先跑模拟器，再上硬件。

注意：模拟器只模拟协议行为，不代表真实 DS1302/DS18B20 精度。
GUI 会明确显示“模拟数据”，不能当作实物测试证据。
"""

from __future__ import annotations

import argparse
import datetime as dt
import math
import random
import select
import socket
import struct
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .font_catalog import DEFAULT_FONT, FONT_NAMES
from .alarm_tones import TONE_NAMES
from .course_flash import CHUNK, HEADER, SECTOR_SIZE, SLOT_ADDRESSES, active_slot, minute_key
from .weather import WEATHER_KIND_MAX
from .protocol import (
    DEFAULT_BAUD,
    ProtocolError,
    encode_data,
    encode_info,
    parse_settime,
)

HELP_LINE = "OK,CMDS=PING|GET|STATUS|INFO|KEYS|STREAM 0/1|LED 0/1|SETTIME YYYY-MM-DD HH:MM:SS|ALARM GET/ON/OFF/STOP/TEST|ALARM SET HH:MM|ALARM FLASH 0-3|DISPLAY 12/24|WEATHER T H"


@dataclass
class DeviceModel:
    """一个可推进的虚拟时钟设备。"""

    base_time: Optional[dt.datetime] = None
    temperature_c: float = 22.0
    temp_valid: bool = True
    rtc_ok: bool = True
    led: bool = False
    alarm_enabled: bool = False
    alarm_hour: int = 7
    alarm_minute: int = 0
    weather_temp: int = 0
    weather_humidity: int = 0
    weather_kind: int = 0
    weather_aqi: Optional[int] = None
    weather_valid: bool = False
    days: list = field(default_factory=lambda: [None] * 7)
    days_saved: int = 0
    stream_period: float = 1.0
    flash: int = 2
    display_format: int = 12
    font: int = DEFAULT_FONT
    tone: int = 0
    face: int = 0
    dial: int = 0
    auto_seconds: int = 0
    alarms: Optional[list] = None   # 5 组闹钟，见 _alarms()
    rng: random.Random = field(default_factory=lambda: random.Random(20261120))

    def __post_init__(self) -> None:
        if self.base_time is None:
            self.base_time = dt.datetime.now().replace(microsecond=0)
        self._t0 = time.monotonic()
        self._last_temp_at = self._t0
        self._face_at = self._t0
        self._last_stream_at = 0.0
        self._streaming = False
        self.rx_dropped = 0
        self.commands = 0
        self._ring = 0
        self._ring_at = 0.0
        self._last_alarm_date = None
        self._course_flash = bytearray(b"\xff" * (2 * SECTOR_SIZE))
        self._course_keys = set()
        self._course_last = None

    # -- 时间 -------------------------------------------------------------
    def now(self) -> dt.datetime:
        elapsed = int(time.monotonic() - self._t0)
        return self.base_time + dt.timedelta(seconds=elapsed)

    def set_time(self, when) -> None:
        self.base_time = when.replace(microsecond=0)
        self._t0 = time.monotonic()

    # -- 环境量 -----------------------------------------------------------
    def tick(self) -> Optional[str]:
        """推进温度模型；若到点且正在上报，返回一帧 DATA。"""
        mono = time.monotonic()
        self._tick_alarm(mono)
        if mono - self._last_temp_at >= 1.0:
            self._last_temp_at = mono
            if self.temp_valid:
                drift = self.rng.uniform(-0.15, 0.15)
                # 向 23℃ 缓慢回归 + 小噪声，曲线更像真实房间
                self.temperature_c += (23.0 - self.temperature_c) * 0.02 + drift
                self.temperature_c = max(-10.0, min(45.0, self.temperature_c))
        if self.stream_due(mono):
            self._last_stream_at = mono
            return self.data_line()
        return None

    def stream_due(self, mono: Optional[float] = None) -> bool:
        if not getattr(self, "_streaming", False):
            return False
        mono = time.monotonic() if mono is None else mono
        return mono - self._last_stream_at >= self.stream_period

    # -- 帧 ---------------------------------------------------------------
    def temp_x10(self) -> int:
        return int(round(self.temperature_c * 10))

    def data_line(self) -> str:
        return encode_data(
            self.now(), self.temp_x10(), self.temp_valid, self.rtc_ok, self.led, ending=""
        )

    def info_line(self) -> str:
        return (encode_info(fw="1.4", rxdropped=self.rx_dropped, ending="") +
                f",TXFAIL=0,CTL=1,FACE=1,WX=1,WXK={WEATHER_KIND_MAX},FONTS={len(FONT_NAMES)},TONES={len(TONE_NAMES)},DIALS=3,SCHED=1")

    def _tick_alarm(self, mono: float) -> None:
        duration = 8 if self._ring == 2 else 60
        if self._ring and mono - self._ring_at >= duration:
            self._ring = 0
        now = self.now()
        if (not self._ring and self.alarm_enabled and self.rtc_ok
            and (now.hour, now.minute) == (self.alarm_hour, self.alarm_minute)
            and now.date() != self._last_alarm_date):
            self._ring, self._ring_at = 1, mono
            self._last_alarm_date = now.date()
        if self._course_keys and self.rtc_ok:
            key = minute_key(now)
            if key != self._course_last and self._ring != 2 and key in self._course_keys:
                self._course_last = key
                if not self._ring or self._ring_at == mono:
                    self._ring, self._ring_at = 3, mono

    def _alarms(self) -> list:
        """5 组闹钟；懒初始化，让旧的单闹钟字段继续服务于响铃判断。"""
        if self.alarms is None:
            self.alarms = [{"enabled": False, "hour": 7, "minute": 0} for _ in range(5)]
        return self.alarms

    def _sync_alarm(self) -> None:
        first = next((a for a in self._alarms() if a["enabled"]), None)
        self.alarm_enabled = first is not None
        if first is not None:
            self.alarm_hour, self.alarm_minute = first["hour"], first["minute"]

    def _reset_alarm_trigger(self) -> None:
        now = self.now()
        match = self.alarm_enabled and (now.hour, now.minute) == (self.alarm_hour, self.alarm_minute)
        self._last_alarm_date = now.date() if match else None
        if self._ring != 3:
            self._ring = 0

    def _status_line(self, mono: float) -> str:
        elapsed = mono - self._ring_at
        remaining = max(0, math.ceil((8 if self._ring == 2 else 60) - elapsed)) if self._ring else 0
        phase = int(elapsed * 1000)
        modes = (False, phase % 1000 < 500, phase % 400 < 200,
                 phase % 1000 < 120 or 240 <= phase % 1000 < 360)
        output = modes[self.flash] if self._ring else self.led
        return (f"STATUS,{self._ring},{remaining:02d},{self.flash},{self.display_format},"
                f"{int(self.led)},{int(output)},1")

    # -- 命令 -------------------------------------------------------------
    def _read_course(self, address, size):
        offset = address - SLOT_ADDRESSES[0]
        return self._course_flash[offset:offset + size]

    def _course_command(self, command):
        parts = command.split()
        try:
            op, address = parts[1], int(parts[2], 16)
            offset = address - SLOT_ADDRESSES[0]
            if op == "E" and len(parts) == 3 and address in SLOT_ADDRESSES:
                self._course_flash[offset:offset + SECTOR_SIZE] = b"\xff" * SECTOR_SIZE
                return ["OK,EXT,E"]
            if len(parts) != 4:
                return ["ERR,EXT_RANGE"]
            data = bytes.fromhex(parts[3]) if op == "W" else None
            size = len(data) if data is not None else int(parts[3], 16)
            if not 1 <= size <= CHUNK or not 0 <= offset <= len(self._course_flash) - size:
                return ["ERR,EXT_RANGE"]
            if op == "R":
                return ["OK,EXT,R," + self._read_course(address, size).hex().upper()]
            if op == "W":
                old = self._course_flash[offset:offset + size]
                self._course_flash[offset:offset + size] = bytes(a & b for a, b in zip(old, data))
                if address in SLOT_ADDRESSES:
                    active = active_slot(self._read_course)
                    if active:
                        base, count, _ = active
                        self._course_keys = set(struct.unpack(f"<{count}I",
                                                self._read_course(base + HEADER.size, count * 4)))
                return ["OK,EXT,W"]
        except (IndexError, ValueError):
            pass
        return ["ERR,EXT_RANGE"]

    def handle(self, command: str) -> List[str]:
        """处理一条命令，返回若干条不带换行的回复。"""
        self.commands += 1
        text = command.strip()
        upper = text.upper()
        mono = time.monotonic()
        self._tick_alarm(mono)
        if upper.startswith("SCH "):
            return self._course_command(upper)
        if self._ring:
            self._face_at = mono
        elif self.auto_seconds and mono - self._face_at >= self.auto_seconds:
            self.face = (self.face + 1) % 3
            self._face_at = mono
        if upper == "FACE GET":
            return [f"OK,FACE_STATE,{self.face},{self.auto_seconds},0"]
        if upper == "DIAL GET":
            return [f"OK,DIAL,{self.dial},0"]
        if upper.startswith("DIAL SET "):
            if upper[9:] not in ("0", "1", "2"):
                return ["ERR,BAD_DIAL"]
            self.dial = int(upper[9:])
            if not self._ring:
                self.face = 0
                self._face_at = mono
            return [f"OK,DIAL,{self.dial},0"]
        if upper == "FONT GET":
            return [f"OK,FONT,{self.font}"]
        if upper.startswith("FONT SET "):
            arg = upper[9:]
            if arg not in {str(i) for i in range(len(FONT_NAMES))}:
                return ["ERR,BAD_FONT"]
            self.font = int(arg)
            return [f"OK,FONT,{self.font}"]
        if upper == "TONE GET":
            return [f"OK,TONE,{self.tone}"]
        if upper.startswith("TONE SET "):
            arg = upper[9:]
            if arg not in {str(i) for i in range(len(TONE_NAMES))}:
                return ["ERR,BAD_TONE"]
            self.tone = int(arg)
            return [f"OK,TONE,{self.tone}"]
        if upper.startswith(("FACE SET ", "FACE AUTO ")):
            _, mode, arg = upper.split(" ", 2)
            values = ("0", "1", "2", "3") if mode == "SET" else ("0", "5", "10", "20")
            if arg not in values:
                return ["ERR,BAD_FACE"]
            if mode == "SET":
                self.face = int(arg)
            else:
                self.auto_seconds = int(arg)
            self._face_at = mono
            return [f"OK,FACE_{mode},{arg}"]
        if upper == "TIME LIVE":
            return ["OK,TIME_LIVE"] if self.rtc_ok else ["ERR,RTC_UNAVAILABLE"]
        if upper == "PING":
            return ["OK,PONG,ClockLink1"]
        if upper == "INFO":
            return [self.info_line()]
        if upper == "GET":
            return [self.data_line()]
        if upper == "STATUS":
            return [self._status_line(mono)]
        if upper == "KEYS":
            return ["OK,KEYS,00"]
        if upper == "HELP":
            return [HELP_LINE]
        if upper in ("STREAM 1", "STREAM 0"):
            self._streaming = upper.endswith("1")
            # 与固件一致：STREAM 1 立即回一帧，之后约每秒一帧
            self._last_stream_at = time.monotonic()
            out = [f"OK,STREAM,{1 if self._streaming else 0}"]
            if self._streaming:
                out.append(self.data_line())
            return out
        if upper in ("LED 1", "LED 0"):
            self.led = upper.endswith("1")
            return [f"OK,LED,{1 if self.led else 0}"]
        if upper.startswith("ALARM GET"):
            rest = upper[9:].strip()
            alarms = self._alarms()
            if rest.isdigit():
                index = int(rest) - 1
                if not 0 <= index < len(alarms):
                    return ["ERR,BAD_ALARM"]
                a = alarms[index]
                return [f"ALARM,{index + 1},{1 if a['enabled'] else 0},{a['hour']:02d},{a['minute']:02d}"]
            body = "".join(f",{1 if a['enabled'] else 0},{a['hour']:02d},{a['minute']:02d}" for a in alarms)
            return [f"ALARM,{len(alarms)}{body}"]
        if upper.startswith("ALARM SET "):
            payload = text[10:].strip()
            index = 0
            head, _, tail = payload.partition(" ")
            if tail and head.isdigit():
                index = int(head) - 1
                payload = tail.strip()
            alarms = self._alarms()
            if not 0 <= index < len(alarms):
                return ["ERR,BAD_ALARM"]
            try:
                hh, mm = payload.split(":")
                h, m = int(hh), int(mm)
                if not (0 <= h <= 23 and 0 <= m <= 59) or len(payload) != 5:
                    raise ValueError
            except Exception:
                return ["ERR,BAD_ALARM"]
            alarms[index] = {"enabled": True, "hour": h, "minute": m}
            self._sync_alarm()
            self._reset_alarm_trigger()
            return [f"OK,ALARM,{index + 1},{h:02d}:{m:02d}"]
        if upper in ("ALARM ON", "ALARM OFF") or upper.startswith(("ALARM ON ", "ALARM OFF ")):
            on = upper.startswith("ALARM ON")
            rest = upper[9 if on else 10:].strip() if upper.startswith(("ALARM ON ", "ALARM OFF ")) else ""
            index = int(rest) - 1 if rest.isdigit() else 0
            alarms = self._alarms()
            if not 0 <= index < len(alarms):
                return ["ERR,BAD_ALARM"]
            alarms[index]["enabled"] = on
            self._sync_alarm()
            self._reset_alarm_trigger()
            return [f"OK,ALARM,{index + 1},{1 if on else 0}"]
        if upper == "ALARM STOP":
            self._ring = 0
            return ["OK,ALARM_STOP"]
        if upper == "ALARM TEST":
            if self._ring:
                return ["ERR,BUSY"]
            self._ring, self._ring_at = 2, mono
            return ["OK,ALARM_TEST,8"]
        if upper.startswith("ALARM FLASH "):
            arg = upper[12:]
            if arg not in ("0", "1", "2", "3"):
                return ["ERR,BAD_FLASH"]
            self.flash = int(arg)
            return [f"OK,FLASH,{arg}"]
        if upper.startswith("DISPLAY "):
            arg = upper[8:]
            if arg not in ("12", "24"):
                return ["ERR,BAD_DISPLAY"]
            self.display_format = int(arg)
            return [f"OK,DISPLAY,{arg}"]
        if upper.startswith("WXD "):
            try:
                day, low, high, kind, hum = (int(x) for x in upper[4:].split()[:5])
                if not (1 <= day <= 7 and -40 <= low <= 60 and -40 <= high <= 60
                        and 0 <= kind <= WEATHER_KIND_MAX and 0 <= hum <= 100):
                    raise ValueError
            except (ValueError, IndexError):
                return ["ERR,BAD_WXD"]
            self.days[day - 1] = {"low": low, "high": high, "kind": kind, "humidity": hum}
            return [f"OK,WXD,{day}"]
        if upper == "WXCOMMIT":
            self.days_saved = sum(1 for d in self.days if d)
            return ["OK,WXCOMMIT"]
        if upper.startswith("WEATHER "):
            try:
                parts = upper[8:].split()
                t, h = int(parts[0]), int(parts[1])
                if len(parts) not in (2, 3, 4, 5) or not (-40 <= t <= 60 and 0 <= h <= 100):
                    raise ValueError
                kind = int(parts[2]) if len(parts) > 2 else 0
                age = int(parts[3]) if len(parts) > 3 else 0
                aqi = int(parts[4]) if len(parts) > 4 else None
                if not 0 <= kind <= WEATHER_KIND_MAX or not 0 <= age <= 1800:
                    raise ValueError
                if aqi is not None and not 0 <= aqi <= 500:
                    raise ValueError
            except Exception:
                return ["ERR,BAD_WEATHER"]
            self.weather_temp, self.weather_humidity = t, h
            self.weather_kind = kind
            self.weather_aqi = aqi
            self.weather_valid = age < 1800
            return [f"OK,WEATHER,{t},{h}"]
        if upper.startswith("SETTIME "):
            try:
                when = parse_settime(text)
            except ProtocolError:
                return ["ERR,BAD_TIME"]
            self.set_time(when)
            return ["OK,TIME_QUEUED"]
        if not text:
            return []
        return ["ERR,UNKNOWN_COMMAND"]

    # -- 故障注入（测试/演示） -------------------------------------------
    def set_temp_valid(self, valid: bool) -> None:
        self.temp_valid = bool(valid)

    def set_rtc_ok(self, ok: bool) -> None:
        self.rtc_ok = bool(ok)


class SimulatorServer:
    """把 DeviceModel 暴露成一个 TCP 服务；同一时刻只服务一个客户端。"""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        model: Optional[DeviceModel] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.model = model or DeviceModel()
        self.on_log = on_log
        self._server: Optional[socket.socket] = None
        self._client: Optional[socket.socket] = None
        self._client_lock = threading.Lock()
        self._stop = threading.Event()
        self._accept_thread: Optional[threading.Thread] = None
        self._handler_thread: Optional[threading.Thread] = None

    # -- 生命周期 ---------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._server is not None and not self._stop.is_set()

    def start(self) -> int:
        if self.running:
            return self.port
        self._stop.clear()
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((self.host, self.port))
        server.listen(1)
        server.settimeout(0.2)
        self.port = server.getsockname()[1]
        self._server = server
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="sim-accept", daemon=True
        )
        self._accept_thread.start()
        self._log(f"模拟器已启动：{self.host}:{self.port}")
        return self.port

    def stop(self) -> None:
        self._stop.set()
        self._close_client()
        server, self._server = self._server, None
        if server is not None:
            try:
                server.close()
            except Exception:
                pass
        for thread in (self._handler_thread, self._accept_thread):
            if thread and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=1.0)
        self._handler_thread = None
        self._accept_thread = None
        self._log("模拟器已停止")

    # -- 内部 -------------------------------------------------------------
    def _log(self, message: str) -> None:
        if self.on_log:
            try:
                self.on_log(message)
            except Exception:
                pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            server = self._server
            if server is None:
                return
            try:
                client, addr = server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self._log(f"模拟器：客户端接入 {addr[0]}:{addr[1]}")
            self._close_client()
            with self._client_lock:
                self._client = client
            self._handler_thread = threading.Thread(
                target=self._serve_client, args=(client,), name="sim-client", daemon=True
            )
            self._handler_thread.start()

    def _close_client(self) -> None:
        with self._client_lock:
            client, self._client = self._client, None
        if client is not None:
            try:
                client.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                client.close()
            except Exception:
                pass

    def _send(self, client: socket.socket, lines: List[str]) -> bool:
        if not lines:
            return True
        payload = ("\r\n".join(lines) + "\r\n").encode("ascii", "replace")
        try:
            client.sendall(payload)
            return True
        except Exception:
            return False

    def _serve_client(self, client: socket.socket) -> None:
        from .protocol import LineAssembler

        assembler = LineAssembler()
        client.settimeout(0.0)
        try:
            while not self._stop.is_set():
                try:
                    ready, _, _ = select.select([client], [], [], 0.15)
                except Exception:
                    break
                if ready:
                    try:
                        chunk = client.recv(512)
                    except Exception:
                        break
                    if not chunk:
                        break
                    for line in assembler.feed(chunk):
                        replies = self.model.handle(line)
                        self._log(f"← {line}")
                        if replies:
                            self._log(f"→ {' | '.join(replies)}")
                        if not self._send(client, replies):
                            raise ConnectionError("send failed")
                # 推进温度模型 + 到点上报（tick 内部按 stream_period 节流）
                line = self.model.tick()
                if line and not self._send(client, [line]):
                    break
        except Exception as exc:
            self._log(f"模拟器客户端异常：{exc}")
        finally:
            self._log("模拟器：客户端断开")
            with self._client_lock:
                if self._client is client:
                    self._client = None
            try:
                client.close()
            except Exception:
                pass


def build_model(scenario: str) -> DeviceModel:
    model = DeviceModel()
    if scenario == "rtc_fault":
        model.rtc_ok = False
    elif scenario == "temp_fault":
        model.temp_valid = False
    elif scenario == "cold":
        model.temperature_c = -5.0
    elif scenario == "hot":
        model.temperature_c = 38.0
    return model


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ClockLink 虚拟设备（TCP 模拟器）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0, help="0 = 自动选择空闲端口")
    parser.add_argument(
        "--scenario",
        default="normal",
        choices=["normal", "rtc_fault", "temp_fault", "cold", "hot"],
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    log = (lambda m: None) if args.quiet else (lambda m: print(m, flush=True))
    server = SimulatorServer(args.host, args.port, build_model(args.scenario), on_log=log)
    port = server.start()
    print(f"SIMULATOR_READY {args.host}:{port}", flush=True)
    print("Ctrl+C 退出；GUI 里选 TCP 模式并填这个端口即可连接。", flush=True)
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
