"""ClockLink 1.0 文本协议：编解码与严格校验。

设计目标
--------
1. 与现有 STM32 固件（app_comm.c）100% 兼容：ASCII、以 LF 结尾、回复 CRLF。
2. 解析足够严格：字段错、日期假、温度越界、标志位不是 0/1 都拒绝，
   避免把串口噪声或半截数据画进曲线。
3. 纯标准库、无副作用，GUI / CLI / 模拟器 / 单元测试共用同一份实现。

协议速查
--------
PC -> MCU（以 \\n 结尾）::

    PING
    INFO
    GET
    STREAM 1 / STREAM 0
    LED 1 / LED 0
    SETTIME YYYY-MM-DD HH:MM:SS
    HELP

MCU -> PC（以 \\r\\n 结尾）::

    OK,PONG,ClockLink1
    INFO,FW=1.0,MCU=STM32F103C8,BRIDGE=CH32V203,BAUD=115200,RXDROP=0
    DATA,2026-11-20,22:31:05,213,1,1,0
    OK,STREAM,1
    OK,TIME_QUEUED
    ERR,BAD_TIME

DATA 字段含义：日期、时间、温度 x10、温度有效、RTC 正常、LED2 手动状态。
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Union

PROTOCOL_NAME = "ClockLink1"
DEFAULT_BAUD = 115200
MIN_YEAR = 2000
MAX_YEAR = 2099
LINE_LIMIT = 512          # PC 侧单行保护上限，远大于固件的 63 字符命令上限
COMMAND_LIMIT = 63        # 与固件 LINE_MAX 一致

#: 固件可能返回的错误码 -> 中文解释（用于界面提示）
ERROR_TEXT: Dict[str, str] = {
    "BAD_TIME": "时间格式或日期非法（年份 2000-2099，且需通过闰年/大小月校验）",
    "BUSY": "设备忙，请结束响铃或退出本地编辑后重试",
    "BAD_FLASH": "闪灯模式应为 0–3",
    "BAD_FACE": "表盘或间隔无效",
    "RTC_UNAVAILABLE": "RTC 时间无效，请先同步电脑时间",
    "BAD_DISPLAY": "OLED 时制应为 12 或 24",
    "BAD_FONT": "OLED 字体编号无效",
    "BAD_TONE": "闹钟铃声编号无效",
    "LINE_TOO_LONG": "命令超过 63 字符",
    "UNKNOWN_COMMAND": "设备不认识该命令",
    "BAD_ALARM": "闹钟时间非法（HH:MM，小时 0-23，分钟 0-59）",
}


class ProtocolError(ValueError):
    """收到的数据不符合协议。"""


# ---------------------------------------------------------------------------
# 数据模型
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Sample:
    """一帧有效的 DATA。"""

    device_time: dt.datetime
    temp_x10: int
    temp_valid: bool
    rtc_ok: bool
    led: bool
    raw: str = ""

    @property
    def temp_c(self) -> Optional[float]:
        """温度（℃）。无效时为 None，界面必须显示 --.-，不能沿用旧值。"""
        return self.temp_x10 / 10.0 if self.temp_valid else None

    @property
    def weekday_cn(self) -> str:
        return "一二三四五六日"[self.device_time.weekday()]

    @property
    def date_text(self) -> str:
        return self.device_time.strftime("%Y-%m-%d")

    @property
    def time_text(self) -> str:
        return self.device_time.strftime("%H:%M:%S")


@dataclass(frozen=True)
class SampleMessage:
    sample: Sample


@dataclass(frozen=True)
class InfoMessage:
    fields: Dict[str, str]
    extras: Tuple[str, ...] = ()
    raw: str = ""


@dataclass(frozen=True)
class OkMessage:
    parts: Tuple[str, ...]
    raw: str = ""

    @property
    def kind(self) -> str:
        return self.parts[0] if self.parts else ""


@dataclass(frozen=True)
class ErrorMessage:
    code: str
    raw: str = ""

    @property
    def text(self) -> str:
        return ERROR_TEXT.get(self.code, "未定义的错误码")


@dataclass(frozen=True)
class AlarmMessage:
    enabled: bool
    hour: int
    minute: int
    index: int = 0
    raw: str = ""

    @property
    def time_text(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"


@dataclass(frozen=True)
class AlarmListMessage:
    """ALARM,<count>,<e>,<hh>,<mm>,... —— 一次回传全部闹钟。"""

    alarms: tuple[AlarmMessage, ...]
    raw: str = ""

    @property
    def count(self) -> int:
        return len(self.alarms)


@dataclass(frozen=True)
class ControlStatus:
    ring: int
    remaining: int
    flash: int
    format: int
    led_manual: bool
    led_output: bool
    storage: int


@dataclass(frozen=True)
class UnknownMessage:
    text: str


Message = Union[SampleMessage, InfoMessage, OkMessage, ErrorMessage, AlarmMessage, AlarmListMessage, ControlStatus, UnknownMessage]


# ---------------------------------------------------------------------------
# 解析
# ---------------------------------------------------------------------------


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_INT_RE = re.compile(r"^-?\d{1,5}$")


def _parse_data(text: str) -> Sample:
    parts = text.split(",")
    if len(parts) != 7:
        raise ProtocolError(f"DATA 应有 7 个字段，实际 {len(parts)} 个：{text[:80]}")
    if parts[0] != "DATA":
        raise ProtocolError("不是 DATA 帧")

    date_s, time_s = parts[1], parts[2]
    if not _DATE_RE.match(date_s) or not _TIME_RE.match(time_s):
        raise ProtocolError(f"日期/时间格式错误：{date_s} {time_s}")
    try:
        stamp = dt.datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise ProtocolError(f"日期/时间非法：{date_s} {time_s}（{exc}）") from exc
    if not (MIN_YEAR <= stamp.year <= MAX_YEAR):
        raise ProtocolError(f"年份超出 {MIN_YEAR}-{MAX_YEAR}：{stamp.year}")

    if not _INT_RE.match(parts[3]):
        raise ProtocolError(f"温度字段不是整数：{parts[3]!r}")
    temp10 = int(parts[3])
    if not -550 <= temp10 <= 1250:
        raise ProtocolError(f"温度越界（合理范围 -55.0~125.0℃）：{temp10 / 10:.1f}℃")

    for name, value in zip(("温度有效", "RTC", "LED"), parts[4:7]):
        if value not in ("0", "1"):
            raise ProtocolError(f"{name} 标志只能是 0/1，实际 {value!r}")

    return Sample(
        device_time=stamp,
        temp_x10=temp10,
        temp_valid=parts[4] == "1",
        rtc_ok=parts[5] == "1",
        led=parts[6] == "1",
        raw=text,
    )


def _alarm_fields(values: list[str], index: int, text: str) -> "AlarmMessage":
    if values[0] not in ("0", "1"):
        raise ProtocolError(f"ALARM enabled 只能是 0/1：{values[0]!r}")
    try:
        hour = int(values[1])
        minute = int(values[2])
    except ValueError as exc:
        raise ProtocolError(f"ALARM 时间不是整数：{text[:80]}") from exc
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ProtocolError(f"ALARM 时间越界：{hour:02d}:{minute:02d}")
    return AlarmMessage(enabled=values[0] == "1", hour=hour, minute=minute, index=index, raw=text)


def _parse_alarm(text: str):
    """兼容三种 ALARM 回包：
       ALARM,e,hh,mm            —— 旧固件的单闹钟
       ALARM,n,e,hh,mm          —— 指定第 n 组（1 起）
       ALARM,count,e,hh,mm,...  —— 全部闹钟（新固件）
    """
    parts = [p.strip() for p in text.split(",")]
    if len(parts) == 4:
        return _alarm_fields(parts[1:], 0, text)
    if len(parts) == 5:
        try:
            index = int(parts[1]) - 1
        except ValueError as exc:
            raise ProtocolError(f"ALARM 序号不是整数：{text[:80]}") from exc
        return _alarm_fields(parts[2:], max(index, 0), text)
    if len(parts) >= 8 and (len(parts) - 2) % 3 == 0:
        alarms = []
        for i in range(2, len(parts), 3):
            alarms.append(_alarm_fields(parts[i:i + 3], (i - 2) // 3, text))
        return AlarmListMessage(alarms=tuple(alarms), raw=text)
    raise ProtocolError(f"ALARM 字段数不对，实际 {len(parts)} 个：{text[:80]}")



def _parse_status(text: str) -> ControlStatus:
    parts = text.split(",")[1:]
    if len(parts) != 7:
        raise ProtocolError("STATUS 字段数错误")
    ring, remaining, flash, format_, manual, output, storage = parts
    if (ring not in ("0", "1", "2", "3") or flash not in ("0", "1", "2", "3")
        or format_ not in ("12", "24") or manual not in ("0", "1")
        or output not in ("0", "1") or storage not in ("0", "1", "2")
        or not re.fullmatch(r"[0-9]{2}", remaining)
        or int(remaining) > (0, 60, 8, 60)[int(ring)]):
        raise ProtocolError("STATUS 字段值错误")
    return ControlStatus(int(ring), int(remaining), int(flash), int(format_),
                         manual == "1", output == "1", int(storage))


def _parse_info(text: str) -> InfoMessage:
    fields: Dict[str, str] = {}
    extras: List[str] = []
    for item in text.split(",")[1:]:
        item = item.strip()
        if not item:
            continue
        if "=" in item:
            key, value = item.split("=", 1)
            fields[key.strip()] = value.strip()
        else:
            extras.append(item)
    if not fields:
        raise ProtocolError(f"INFO 帧没有 key=value 字段：{text[:80]}")
    return InfoMessage(fields=fields, extras=tuple(extras), raw=text)


def parse_line(raw: str) -> Message:
    """把一行文本解析成消息对象。

    未知命令/日志行返回 UnknownMessage，而不是抛异常；格式像 DATA/INFO
    但内容非法的行才抛 ProtocolError，便于界面把“坏帧”单独计数。
    """
    text = raw.strip("\r\n \t\0")
    if not text:
        raise ProtocolError("空行")
    if len(text) > LINE_LIMIT:
        raise ProtocolError(f"单行超过 {LINE_LIMIT} 字节")

    head = text.split(",", 1)[0]
    if head == "DATA":
        return SampleMessage(_parse_data(text))
    if head == "INFO":
        return _parse_info(text)
    if head == "ALARM":
        return _parse_alarm(text)
    if head == "STATUS":
        return _parse_status(text)
    if head == "OK":
        return OkMessage(parts=tuple(text.split(",")[1:]), raw=text)
    if head == "ERR":
        pieces = text.split(",")
        return ErrorMessage(code=pieces[1].strip() if len(pieces) > 1 else "UNKNOWN", raw=text)
    return UnknownMessage(text=text)


# ---------------------------------------------------------------------------
# 字节流 -> 行
# ---------------------------------------------------------------------------


class LineAssembler:
    """把串口/TCP 的字节流切成完整行。

    - 同时接受 LF 与 CRLF（CR 单独出现也当行尾，CRLF 不会产生重复行）。
    - 单行超长时整行丢弃并计数，不会把残行交给解析器。
    - 只按 ASCII 解码，非 ASCII 字节替换为 '?'，保证界面不崩。
    """

    def __init__(self, max_line: int = LINE_LIMIT) -> None:
        self.max_line = max_line
        self.dropped_lines = 0
        self._buf = bytearray()
        self._overflow = False

    def reset(self) -> None:
        self._buf.clear()
        self._overflow = False

    def feed(self, chunk: bytes) -> List[str]:
        lines: List[str] = []
        for byte in chunk:
            if byte in (0x0A, 0x0D):          # LF / CR
                if self._overflow:
                    self.dropped_lines += 1
                else:
                    text = bytes(self._buf).decode("ascii", "replace").replace("\ufffd", "?")
                    text = text.strip("\r\n \t\0")
                    if text:
                        lines.append(text)
                self._buf.clear()
                self._overflow = False
            else:
                if len(self._buf) < self.max_line:
                    self._buf.append(byte)
                else:
                    self._overflow = True
        return lines

    @property
    def pending(self) -> int:
        return len(self._buf)


# ---------------------------------------------------------------------------
# 命令编码
# ---------------------------------------------------------------------------


def normalize_command(text: str) -> str:
    """校验并规范化一条待发送命令（不含换行）。"""
    if "\n" in text or "\r" in text:
        raise ValueError("命令不能包含换行符")
    text = text.strip()
    if not text:
        raise ValueError("命令为空")
    if len(text) > COMMAND_LIMIT:
        raise ValueError(f"命令超过 {COMMAND_LIMIT} 字符（固件会返回 ERR,LINE_TOO_LONG）")
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in text):
        raise ValueError("命令只能是可打印 ASCII 字符")
    return text


def cmd_ping() -> str:
    return "PING"


def cmd_info() -> str:
    return "INFO"


def cmd_get() -> str:
    return "GET"


def cmd_stream(on: bool) -> str:
    return f"STREAM {1 if on else 0}"


def cmd_led(on: bool) -> str:
    return f"LED {1 if on else 0}"


def cmd_help() -> str:
    return "HELP"


def cmd_alarm_get(index: int | None = None) -> str:
    """不带 index 取全部闹钟，带 index 只取一组（index 从 0 起）。"""
    return "ALARM GET" if index is None else f"ALARM GET {index + 1}"


def cmd_alarm_set(hour: int, minute: int, index: int = 0) -> str:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("闹钟时间越界")
    if not 0 <= index < 5:
        raise ValueError("闹钟序号越界")
    return f"ALARM SET {index + 1} {hour:02d}:{minute:02d}"


def cmd_alarm_on(index: int = 0) -> str:
    return "ALARM ON" if index == 0 else f"ALARM ON {index + 1}"


def cmd_alarm_off(index: int = 0) -> str:
    return "ALARM OFF" if index == 0 else f"ALARM OFF {index + 1}"


def cmd_alarm_stop() -> str:
    return "ALARM STOP"


def cmd_weather(temp_c: int, humidity: int) -> str:
    if not (-40 <= temp_c <= 60):
        raise ValueError("温度越界")
    if not (0 <= humidity <= 100):
        raise ValueError("湿度越界")
    return f"WEATHER {temp_c} {humidity}"


def cmd_settime(when: dt.datetime) -> str:
    if not (MIN_YEAR <= when.year <= MAX_YEAR):
        raise ValueError(f"年份必须在 {MIN_YEAR}-{MAX_YEAR}")
    return "SETTIME " + when.strftime("%Y-%m-%d %H:%M:%S")


def parse_settime(text: str) -> dt.datetime:
    """解析 `SETTIME YYYY-MM-DD HH:MM:SS`，规则与固件一致（含闰年/大小月）。

    模拟器和 PC 端自检共用，保证“上位机认为合法的校时命令，固件也认为合法”。
    """
    text = text.strip()
    if not text.startswith("SETTIME "):
        raise ProtocolError("不是 SETTIME 命令")
    payload = text[8:]
    if len(payload) != 19 or payload[4] != "-" or payload[7] != "-" or payload[10] != " " \
            or payload[13] != ":" or payload[16] != ":":
        raise ProtocolError("校时格式必须是 YYYY-MM-DD HH:MM:SS")
    try:
        stamp = dt.datetime.strptime(payload, "%Y-%m-%d %H:%M:%S")
    except ValueError as exc:
        raise ProtocolError(f"校时日期非法：{payload}（{exc}）") from exc
    if not (MIN_YEAR <= stamp.year <= MAX_YEAR):
        raise ProtocolError(f"年份必须在 {MIN_YEAR}-{MAX_YEAR}")
    return stamp


# ---------------------------------------------------------------------------
# 模拟器 / 测试用的编码辅助
# ---------------------------------------------------------------------------


def encode_data(
    when: dt.datetime,
    temp_x10: int,
    temp_valid: bool,
    rtc_ok: bool,
    led: bool,
    ending: str = "\r\n",
) -> str:
    """生成一帧 DATA 文本（供模拟器使用）。"""
    return (
        f"DATA,{when.strftime('%Y-%m-%d')},{when.strftime('%H:%M:%S')},"
        f"{int(temp_x10)},{int(bool(temp_valid))},{int(bool(rtc_ok))},{int(bool(led))}{ending}"
    )


def encode_info(
    fw: str = "1.0",
    mcu: str = "STM32F103C8",
    bridge: str = "CH32V203",
    baud: int = DEFAULT_BAUD,
    rxdropped: int = 0,
    ending: str = "\r\n",
) -> str:
    return (
        f"INFO,FW={fw},MCU={mcu},BRIDGE={bridge},BAUD={baud},"
        f"RXDROP={int(rxdropped)}{ending}"
    )


def describe(message: Message) -> str:
    """把消息转成一行适合日志显示的文字。"""
    if isinstance(message, SampleMessage):
        s = message.sample
        temp = f"{s.temp_c:.1f}℃" if s.temp_c is not None else "--.-℃"
        return (
            f"DATA {s.date_text} {s.time_text} 温度={temp} "
            f"温度有效={int(s.temp_valid)} RTC={'OK' if s.rtc_ok else '异常'} "
            f"LED={'ON' if s.led else 'OFF'}"
        )
    if isinstance(message, InfoMessage):
        return "INFO " + " ".join(f"{k}={v}" for k, v in message.fields.items())
    if isinstance(message, AlarmListMessage):
        return "ALARM " + "  ".join(
            f"{i + 1}:{'开' if a.enabled else '关'}{a.time_text}" for i, a in enumerate(message.alarms))
    if isinstance(message, AlarmMessage):
        return f"ALARM {'开' if message.enabled else '关'} {message.time_text}"
    if isinstance(message, OkMessage):
        return "OK " + ",".join(message.parts)
    if isinstance(message, ErrorMessage):
        return f"ERR {message.code}（{message.text}）"
    return "RAW " + message.text
