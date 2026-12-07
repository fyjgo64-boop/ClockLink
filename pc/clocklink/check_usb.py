"""USB 链路自检：确认“板子插上电脑后到底有没有串口、PING 通不通”。

用法::

    python -m clocklink.check_usb
    python -m clocklink.check_usb --port COM5
    python -m clocklink.check_usb --all
    python -m clocklink.check_usb --json > usb_check.json

退出码：0 = 至少一个端口 PING 通过；1 = 有串口但没通过；2 = 没找到可用串口/参数错误。
"""

from __future__ import annotations

import argparse
import json
import platform
import queue
import sys
import time
from typing import Dict, List, Optional

from . import __version__
from .link import LinkError, SerialLink
from .ports import KNOWN_VID_PID, PortInfo, find_likely_port, list_ports_info
from .protocol import DEFAULT_BAUD, OkMessage, parse_line

NO_PORT_HELP = """\
没有发现“本板 CDC”串口（VID:PID=1A86:7021 / X-Link / USB 串行设备）。按顺序检查：
  1. Type-C 线是否支持数据传输（很多线只有供电）。
  2. 板上电源开关是否打开，OLED 是否亮。
  3. 设备管理器 -> “端口 (COM 和 LPT)” 是否有新增项；
     同时看“通用串行总线设备”里有没有 CMSIS-DAP / X-Link 复合设备。
  4. 若只有 CMSIS-DAP 没有 COM：U2(CH32V203) 里可能不是带 CDC 的 DAPLink 固件，
     需要按 docs/04 的说明确认/重烧（先备份，别把 STM32 的 hex 烧进 CH32）。
  5. 换一个 USB 口/线；Windows 10/11 的 CDC 一般免驱。
"""

NO_PONG_HELP = """\
端口能打开，说明电脑已经识别到 CDC 虚拟串口；但 STM32 没有回 PING。按顺序检查：
  1. U1(STM32F103) 是否烧的是“增强版”固件（含 app_comm.c / CommTask / USART2 中断）。
  2. 波特率必须是 115200 8N1；本工具已按 115200 打开。
  3. U1 PA2(TX) -> U2 PA3(RX)，U1 PA3(RX) <- U2 PA2(TX) 是否连通（万用表通断）。
  4. 串口是否被串口助手/另一个上位机占用（占用通常表现为打不开，而不是没回复）。
  5. 用串口助手手动发 `PING` + 换行，排除本工具因素。
  6. 若 STM32 刚烧录完没复位，按一下复位键再试。
"""


def _test_port(port: str, baud: int, timeout: float = 2.5) -> Dict[str, object]:
    lines: "queue.Queue[str]" = queue.Queue()
    result: Dict[str, object] = {
        "port": port,
        "baud": baud,
        "opened": False,
        "pong": False,
        "lines": [],
        "error": None,
    }
    link = SerialLink(
        port,
        baudrate=baud,
        on_line=lines.put,
        on_error=lambda m: lines.put(f"__ERROR__{m}"),
    )
    try:
        link.open()
        result["opened"] = True
        link.write_line("PING")
        deadline = time.monotonic() + timeout
        collected: List[str] = []
        while time.monotonic() < deadline:
            remain = deadline - time.monotonic()
            try:
                line = lines.get(timeout=min(0.25, max(0.01, remain)))
            except queue.Empty:
                continue
            if line.startswith("__ERROR__"):
                result["error"] = line[len("__ERROR__"):]
                break
            collected.append(line)
            try:
                msg = parse_line(line)
            except Exception:
                continue
            if isinstance(msg, OkMessage) and msg.kind == "PONG":
                result["pong"] = True
                break
        result["lines"] = collected
    except LinkError as exc:
        result["error"] = str(exc)
    except Exception as exc:  # 驱动层异常
        result["error"] = f"{exc.__class__.__name__}: {exc}"
    finally:
        try:
            link.close()
        except Exception:
            pass
    return result


def _print_environment() -> None:
    import serial

    print(f"ClockLink USB 自检 v{__version__}")
    print(f"系统：{platform.platform()}   Python：{platform.python_version()}   pyserial：{serial.VERSION}")
    print(f"期望的板载 CDC：VID:PID = {KNOWN_VID_PID[0]:04X}:{KNOWN_VID_PID[1]:04X}，产品字符串 X-Link CMSIS-DAP")
    print()


def _print_ports(ports: List[PortInfo]) -> None:
    print("=== 系统串口 ===")
    if not ports:
        print("（无）")
        print()
        return
    for p in ports:
        mark = "  ← 很可能是本板 CDC" if p.looks_like_clocklink else ""
        print(f"  {p.detail}{mark}")
    print()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ClockLink USB 链路自检")
    parser.add_argument("--port", help="只测试指定端口，例如 COM5")
    parser.add_argument("--all", action="store_true", help="测试所有串口（默认只测疑似本板）")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    parser.add_argument("--json", action="store_true", help="输出 JSON 便于留档")
    args = parser.parse_args(argv)

    if args.json:
        # 重定向到文件时用 UTF-8，避免 Windows 默认 GBK 让 JSON 难处理
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    ports = list_ports_info()
    if not args.json:
        _print_environment()
        _print_ports(ports)

    if args.port:
        candidates = [args.port]
    else:
        likely = find_likely_port(ports)
        if likely:
            candidates = [likely.device]
        elif args.all:
            candidates = [p.device for p in ports]
        else:
            candidates = []

    if not candidates:
        if args.json:
            print(json.dumps({"ports": [p.__dict__ for p in ports], "results": [], "verdict": "no_port"},
                             ensure_ascii=False, indent=2))
        else:
            if ports:
                print(f"当前系统有 {len(ports)} 个串口，但没有一个是本板的 CDC（多为蓝牙串口），已跳过。")
                print()
            print(NO_PORT_HELP)
        return 2

    if not args.json:
        print("=== PING 测试 ===")
    results: List[Dict[str, object]] = []
    for device in candidates:
        if not args.json:
            print(f"[{device}] 打开并发送 PING ...")
        result = _test_port(device, args.baud)
        results.append(result)
        if args.json:
            continue
        if result["opened"] and result["pong"]:
            print("  ← OK,PONG,ClockLink1")
            print("  判定：通过，USB CDC 链路正常。")
        elif result["opened"]:
            print(f"  打开成功，但 {args.baud} 8N1 下没有收到 PONG。")
            if result["lines"]:
                print("  收到的其它内容：")
                for line in result["lines"][:6]:
                    print(f"    {line}")
            if result["error"]:
                print(f"  读错误：{result['error']}")
        else:
            print(f"  打开失败：{result['error']}")
        print()

    if args.json:
        verdict = "ok" if any(r["pong"] for r in results) else (
            "no_pong" if any(r["opened"] for r in results) else "no_port"
        )
        print(
            json.dumps(
                {
                    "ports": [p.__dict__ for p in ports],
                    "results": results,
                    "verdict": verdict,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if verdict == "ok" else (1 if verdict == "no_pong" else 2)

    if any(r["pong"] for r in results):
        print("结论：链路正常，可以运行 GUI：python run_gui.py")
        return 0
    if any(r["opened"] for r in results):
        print(NO_PONG_HELP)
        return 1
    print(NO_PORT_HELP)
    return 2


if __name__ == "__main__":
    sys.exit(main())
