"""命令行工具：不打开 GUI，直接对板子/模拟器发命令，适合排障和留证据。

示例::

    python -m clocklink.cli ports
    python -m clocklink.cli ping --port COM5
    python -m clocklink.cli monitor --port COM5 --seconds 10
    python -m clocklink.cli settime --port COM5 --now
    python -m clocklink.cli led --port COM5 on
    python -m clocklink.cli simulate --port 0
"""

from __future__ import annotations

import argparse
import datetime as dt
import queue
import sys
import time
from typing import List, Optional

from .link import LinkError, SerialLink
from .ports import list_ports_info
from .protocol import (
    AlarmMessage,
    ProtocolError,
    SampleMessage,
    cmd_alarm_get as proto_alarm_get,
    cmd_alarm_off as proto_alarm_off,
    cmd_alarm_on as proto_alarm_on,
    cmd_alarm_set as proto_alarm_set,
    cmd_alarm_stop as proto_alarm_stop,
    cmd_get as proto_get,
    cmd_info as proto_info,
    cmd_led as proto_led,
    cmd_ping as proto_ping,
    cmd_settime as proto_settime,
    cmd_stream as proto_stream,
    parse_line,
)

WAIT = 1.5


class Session:
    """极简同步会话：发一条命令，收集指定时间内的所有行。"""

    def __init__(self, port: str) -> None:
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.link = SerialLink(
            port,
            on_line=self.lines.put,
            on_error=lambda m: self.lines.put(f"__ERROR__{m}"),
        )
        self.link.open()

    def close(self) -> None:
        self.link.close()

    def send(self, command: str) -> None:
        print(f"TX  {command}")
        self.link.write_line(command)

    def collect(self, seconds: float = WAIT) -> List[str]:
        out: List[str] = []
        deadline = time.monotonic() + seconds
        while True:
            remain = deadline - time.monotonic()
            if remain <= 0:
                break
            try:
                line = self.lines.get(timeout=remain)
            except queue.Empty:
                break
            if line.startswith("__ERROR__"):
                out.append(line)
                break
            out.append(line)
            print(f"RX  {line}")
        return out

    def request(self, command: str, seconds: float = WAIT) -> List[str]:
        self.send(command)
        return self.collect(seconds)


def _print_ports() -> None:
    ports = list_ports_info()
    if not ports:
        print("未发现任何串口。")
        print("检查：数据线是否支持数据、板子是否上电、CH32 是否烧了带 CDC 的 DAPLink 固件。")
        return
    for p in ports:
        flag = "  <== 很可能是本板 CDC" if p.looks_like_clocklink else ""
        print(f"{p.detail}{flag}")


def cmd_ports(_args) -> int:
    _print_ports()
    return 0


def _open(port: str) -> Optional[Session]:
    try:
        return Session(port)
    except LinkError as exc:
        print(f"打开失败：{exc}")
        return None


def cmd_ping(args) -> int:
    session = _open(args.port)
    if not session:
        return 2
    try:
        lines = session.request(proto_ping(), 2.0)
        ok = any(line.startswith("OK,PONG") for line in lines)
        print("PING 通过：USB CDC -> CH32 -> USART2 -> STM32 链路正常。" if ok else "PING 无应答。")
        if not ok:
            print("下一步：确认 U1 烧的是增强版固件、波特率 115200、串口没被别的软件占用。")
        return 0 if ok else 1
    finally:
        session.close()


def cmd_info(args) -> int:
    session = _open(args.port)
    if not session:
        return 2
    try:
        session.request(proto_info())
        return 0
    finally:
        session.close()


def cmd_get(args) -> int:
    session = _open(args.port)
    if not session:
        return 2
    try:
        session.request(proto_get())
        return 0
    finally:
        session.close()


def cmd_stream(args) -> int:
    session = _open(args.port)
    if not session:
        return 2
    try:
        session.send(proto_stream(True))
        session.collect(1.0)
        print(f"连续接收 {args.seconds:g} 秒……")
        session.collect(args.seconds)
        session.send(proto_stream(False))
        session.collect(0.5)
        return 0
    finally:
        session.close()


def cmd_led(args) -> int:
    session = _open(args.port)
    if not session:
        return 2
    try:
        lines = session.request(proto_led(args.state == "on"))
        ok = any(line.startswith("OK,LED") for line in lines)
        print("LED 命令已执行；请目视确认实物灯。" if ok else "LED 命令无 OK 回复。")
        return 0 if ok else 1
    finally:
        session.close()


def cmd_settime(args) -> int:
    if args.at:
        try:
            when = dt.datetime.strptime(args.at, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            print("--at 格式应为 'YYYY-MM-DD HH:MM:SS'")
            return 2
    else:
        when = dt.datetime.now().replace(microsecond=0)
    session = _open(args.port)
    if not session:
        return 2
    try:
        print(f"目标时间：{when:%Y-%m-%d %H:%M:%S}")
        lines = session.request(proto_settime(when))
        if any(line.startswith("ERR") for line in lines):
            return 1
        time.sleep(0.6)
        session.send(proto_get())
        lines = session.collect(1.5)
        samples = []
        for line in lines:
            try:
                msg = parse_line(line)
            except ProtocolError:
                continue
            if isinstance(msg, SampleMessage):
                samples.append(msg.sample)
        if not samples:
            print("校时后未收到 DATA，无法确认是否写入。")
            return 1
        got = samples[-1]
        delta = abs((got.device_time - when).total_seconds())
        print(f"设备回读：{got.device_time:%Y-%m-%d %H:%M:%S}（偏差 {delta:.0f} 秒）")
        if delta <= 2:
            print("校时成功。")
            return 0
        print("校时偏差较大：检查 DS1302 是否在走、是否被写保护、RTC 任务是否正常。")
        return 1
    finally:
        session.close()


def cmd_alarm(args) -> int:
    session = _open(args.port)
    if not session:
        return 2
    try:
        if args.action == "set":
            if not args.at:
                print("--at 格式应为 HH:MM，例如 07:30")
                return 2
            try:
                hh, mm = args.at.split(":")
                hour, minute = int(hh), int(mm)
                if not (0 <= hour <= 23 and 0 <= minute <= 59) or len(args.at) != 5:
                    raise ValueError
            except Exception:
                print("--at 格式应为 HH:MM，例如 07:30")
                return 2
            lines = session.request(proto_alarm_set(hour, minute))
        elif args.action == "get":
            lines = session.request(proto_alarm_get())
        elif args.action == "on":
            lines = session.request(proto_alarm_on())
        elif args.action == "off":
            lines = session.request(proto_alarm_off())
        else:
            lines = session.request(proto_alarm_stop())

        if any(line.startswith("ERR") for line in lines):
            return 1
        if args.action in ("set", "on", "off"):
            time.sleep(0.2)
            lines = session.request(proto_alarm_get())
            for line in lines:
                if line.startswith("ALARM,"):
                    print("当前闹钟：" + line)
        return 0
    finally:
        session.close()


def cmd_weather(args) -> int:
    w = fetch_or_cache()
    if w is None:
        print("天气获取失败，且没有缓存。")
        return 1
    print(f"秦皇岛天气：{w.temp_c}°C，湿度 {w.humidity}%，{w.desc}（{w.age_text}）")
    session = _open(args.port)
    if not session:
        return 2
    try:
        session.request(proto_weather(w.temp_c, w.humidity))
        return 0
    finally:
        session.close()


def cmd_simulate(args) -> int:
    from .simulator import build_model, main as sim_main

    _ = build_model  # 保持导入关系清晰
    return sim_main(
        [
            "--host",
            args.host,
            "--port",
            str(args.port),
            "--scenario",
            args.scenario,
        ]
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="ClockLink 串口命令行工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ports", help="列出串口并标出可能的板载 CDC")
    p.set_defaults(func=cmd_ports)

    for name, func, help_text in (
        ("ping", cmd_ping, "发送 PING，验证链路"),
        ("info", cmd_info, "读取固件信息"),
        ("get", cmd_get, "读取一帧数据"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--port", required=True)
        p.set_defaults(func=func)

    p = sub.add_parser("monitor", help="连续接收数据（默认 10 秒）")
    p.add_argument("--port", required=True)
    p.add_argument("--seconds", type=float, default=10.0)
    p.set_defaults(func=cmd_stream)

    p = sub.add_parser("stream", help="同 monitor")
    p.add_argument("--port", required=True)
    p.add_argument("--seconds", type=float, default=10.0)
    p.set_defaults(func=cmd_stream)

    p = sub.add_parser("led", help="控制 LED2")
    p.add_argument("--port", required=True)
    p.add_argument("state", choices=["on", "off"])
    p.set_defaults(func=cmd_led)

    p = sub.add_parser("settime", help="校时并回读验证")
    p.add_argument("--port", required=True)
    g = p.add_mutually_exclusive_group()
    g.add_argument("--now", action="store_true", help="使用电脑当前时间（默认）")
    g.add_argument("--at", help="指定时间 'YYYY-MM-DD HH:MM:SS'")
    p.set_defaults(func=cmd_settime)

    p = sub.add_parser("alarm", help="闹钟查询/设置/开关/停止响铃")
    p.add_argument("--port", required=True)
    p.add_argument("action", choices=["get", "set", "on", "off", "stop"])
    p.add_argument("--at", help="HH:MM，例如 07:30（仅 set 用）")
    p.set_defaults(func=cmd_alarm)

    p = sub.add_parser("weather", help="取秦皇岛天气并推送到 OLED")
    p.add_argument("--port", required=True)
    p.set_defaults(func=cmd_weather)

    p = sub.add_parser("simulate", help="启动 TCP 虚拟设备")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=0)
    p.add_argument(
        "--scenario",
        default="normal",
        choices=["normal", "rtc_fault", "temp_fault", "cold", "hot"],
    )
    p.set_defaults(func=cmd_simulate)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except LinkError as exc:
        print(f"链路错误：{exc}")
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
