"""串口枚举与小工具：识别“很可能就是这块板子”的 CDC 串口。

板载 CH32V203 烧的是带 CDC 的 DAPLink（源码/固件随资料提供），USB 描述符为：
  VID:PID = 1A86:7021，产品字符串 "X-Link CMSIS-DAP"
  Interface 0: 厂商自定义（CMSIS-DAP / WinUSB）
  Interface 1+2: CDC ACM，Windows 自动装 usbser.sys，显示为“USB 串行设备 (COMx)”

因此优先按 1A86:7021 识别；其次按描述关键字。识别只是“建议”，最终以 PING 为准。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional

try:
    from serial.tools import list_ports as _list_ports
except ImportError:  # 没装 pyserial 时也能给 GUI 一个空列表
    _list_ports = None

KNOWN_VID_PID = (0x1A86, 0x7021)
CH32_KEYWORDS = (
    "x-link",
    "cmsis-dap",
    "ch32",
    "usb 串行设备",
    "usb serial device",
    "usb serial",
    "cdc",
    "wch",
)


@dataclass(frozen=True)
class PortInfo:
    device: str
    description: str = ""
    hwid: str = ""
    vid: Optional[int] = None
    pid: Optional[int] = None
    manufacturer: Optional[str] = None
    product: Optional[str] = None
    serial_number: Optional[str] = None

    @property
    def vid_pid(self) -> str:
        if self.vid is None or self.pid is None:
            return ""
        return f"{self.vid:04X}:{self.pid:04X}"

    @property
    def is_known_clocklink(self) -> bool:
        return (self.vid, self.pid) == KNOWN_VID_PID

    @property
    def looks_like_clocklink(self) -> bool:
        if self.is_known_clocklink:
            return True
        haystack = " ".join(
            filter(None, (self.description, self.product, self.manufacturer, self.hwid))
        ).lower()
        return any(word in haystack for word in CH32_KEYWORDS)

    @property
    def label(self) -> str:
        desc = (self.description or "").strip()
        if desc:
            return f"{self.device} · {desc}"
        return self.device

    @property
    def detail(self) -> str:
        bits = [self.device]
        if self.description:
            bits.append(self.description)
        if self.vid_pid:
            bits.append(f"VID:PID={self.vid_pid}")
        if self.manufacturer:
            bits.append(self.manufacturer)
        if self.serial_number:
            bits.append(f"S/N={self.serial_number}")
        return " | ".join(bits)


def _com_sort_key(device: str):
    match = re.search(r"(\d+)$", device)
    return (int(match.group(1)) if match else 10**6, device)


def list_ports_info() -> List[PortInfo]:
    """返回系统串口列表；可能的板载 CDC 排在前面，其余按 COM 号自然排序。"""
    if _list_ports is None:
        return []
    result: List[PortInfo] = []
    for p in _list_ports.comports():
        result.append(
            PortInfo(
                device=p.device,
                description=p.description or "",
                hwid=p.hwid or "",
                vid=getattr(p, "vid", None),
                pid=getattr(p, "pid", None),
                manufacturer=getattr(p, "manufacturer", None),
                product=getattr(p, "product", None),
                serial_number=getattr(p, "serial_number", None),
            )
        )
    result.sort(key=lambda p: (0 if p.looks_like_clocklink else 1, _com_sort_key(p.device)))
    return result


def find_likely_port(ports: Optional[List[PortInfo]] = None) -> Optional[PortInfo]:
    ports = list_ports_info() if ports is None else ports
    for port in ports:
        if port.is_known_clocklink:
            return port
    for port in ports:
        if port.looks_like_clocklink:
            return port
    return None
