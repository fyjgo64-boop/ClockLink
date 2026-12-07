"""ClockLink 上位机（Tkinter）：浅色桌面工具风格。

启动::

    python run_gui.py
    python run_gui.py --demo      # 直接连内置模拟器（不接硬件）

设计取舍：
- 读线程只把行塞进 queue，所有 Tk 操作都在主线程；
- 每个 DATA 都严格校验，坏帧计数并写日志，不污染曲线；
- 校时后主动 GET 回读，确认 RTC 真的写进去了，而不是只显示“已发送”；
- 模拟模式有明确标识，不能冒充实物测试。
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import queue
import sys
import threading
import time
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from . import __version__
from .link import BaseLink, LinkError, SerialLink, TcpLink
from .ports import PortInfo, find_likely_port, list_ports_info
from .protocol import (
    AlarmMessage,
    ErrorMessage,
    InfoMessage,
    OkMessage,
    ProtocolError,
    Sample,
    SampleMessage,
    UnknownMessage,
    cmd_alarm_get,
    cmd_alarm_off,
    cmd_alarm_set,
    cmd_alarm_stop,
    cmd_get,
    cmd_info,
    cmd_led,
    cmd_ping,
    cmd_settime,
    cmd_stream,
    cmd_weather,
    normalize_command,
    parse_line,
)
from .simulator import DeviceModel, SimulatorServer
from .weather import Weather, fetch_or_cache

# ---------------------------------------------------------------------------
# 配色 / 字体：浅色、低饱和，只保留一个主色
# ---------------------------------------------------------------------------
BG = "#F4F5F7"
CARD = "#FFFFFF"
SURFACE = "#FAFBFC"
BORDER = "#E4E7EC"
TEXT = "#1D2433"
MUTED = "#6B7280"
FAINT = "#9CA3AF"
BLUE = "#2563EB"
BLUE_DARK = "#1D4ED8"
BLUE_SOFT = "#EFF4FF"
GREEN = "#0F8A5F"
RED = "#C2413B"
AMBER = "#9A6700"
AMBER_BG = "#FFF8E6"
AMBER_BORDER = "#F1D9A8"

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"
SAMPLE_MAX = 120


def _font(size: int = 10, bold: bool = False, mono: bool = False):
    return (FONT_MONO if mono else FONT_UI, size, "bold" if bold else "normal")


class ClockLinkApp:
    def __init__(self, root: tk.Tk, demo: bool = False) -> None:
        self.root = root
        self.inbox: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.link: BaseLink | None = None
        self.sim: SimulatorServer | None = None
        self.connected = False
        self.handshaken = False
        self.simulated = False
        self.stream_on = False
        self.bad_frames = 0
        self.last_rx = 0.0
        self.last_sample: Sample | None = None
        self.alarm: AlarmMessage | None = None
        self.weather: Weather | None = None
        self.weather_busy = False
        self.weather_timer: str | None = None
        self.weather_queue: queue.Queue = queue.Queue()
        self.alarm_window: tk.Toplevel | None = None
        self.info: dict[str, str] = {}
        self.samples: deque[Sample] = deque(maxlen=SAMPLE_MAX)
        self.records: list[dict[str, object]] = []
        self.port_map: dict[str, PortInfo] = {}
        self.last_port: str | None = None
        self.sync_target: dt.datetime | None = None
        self.sync_deadline = 0.0
        self.sync_checked = False
        self.expect_close = False
        self.reconnect_job: str | None = None
        self.auto_reconnect = tk.BooleanVar(value=True)
        self._closing = False
        self.console_visible = False
        self._last_data_log = 0.0
        self._last_flags: tuple[bool, bool, bool] | None = None
        self.demo_mode = demo

        self._build_ui()
        self.refresh_ports()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(60, self._drain)
        self.root.after(500, self._tick)
        if demo:
            self.root.after(350, self.start_demo)

    # ------------------------------------------------------------------
    # 基础控件
    # ------------------------------------------------------------------
    def _label(self, parent, text, size=10, fg=MUTED, bold=False, mono=False, bg=None, **kw):
        return tk.Label(
            parent,
            text=text,
            bg=bg or parent.cget("bg"),
            fg=fg,
            font=_font(size, bold, mono),
            **kw,
        )

    def _card(self, parent, padx=20, pady=16):
        return tk.Frame(
            parent,
            bg=CARD,
            padx=padx,
            pady=pady,
            highlightbackground=BORDER,
            highlightthickness=1,
        )

    def _button(self, parent, text, command, primary=False, width=None):
        if primary:
            return tk.Button(
                parent,
                text=text,
                command=command,
                font=_font(9, True),
                fg="#FFFFFF",
                bg=BLUE,
                activebackground=BLUE_DARK,
                activeforeground="#FFFFFF",
                bd=0,
                relief="flat",
                padx=14,
                pady=7,
                width=width,
                cursor="hand2",
                highlightthickness=0,
            )
        return tk.Button(
            parent,
            text=text,
            command=command,
            font=_font(9),
            fg=TEXT,
            bg=SURFACE,
            activebackground="#F1F3F6",
            activeforeground=TEXT,
            bd=0,
            relief="flat",
            padx=13,
            pady=6,
            width=width,
            cursor="hand2",
            highlightbackground=BORDER,
            highlightcolor=BORDER,
            highlightthickness=1,
        )

    def _link(self, parent, text, command, bg=None):
        label = tk.Label(
            parent,
            text=text,
            bg=bg or parent.cget("bg"),
            fg=BLUE,
            font=_font(9),
            cursor="hand2",
        )
        label.bind("<Button-1>", lambda _e: command())
        label.bind("<Enter>", lambda _e: label.configure(fg=BLUE_DARK))
        label.bind("<Leave>", lambda _e: label.configure(fg=BLUE))
        return label

    def _hsep(self, parent, pady=8):
        line = tk.Frame(parent, bg=BORDER, height=1)
        line.pack(fill="x", pady=pady)
        return line

    # ------------------------------------------------------------------
    # 整体布局
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        r = self.root
        r.title("智能电子钟 · USB 上位机")
        r.geometry("1130x760")
        r.minsize(960, 630)
        r.configure(bg=BG)
        r.columnconfigure(0, weight=1)
        r.rowconfigure(2, weight=1)
        r.rowconfigure(3, weight=0)

        self._build_header()
        self._build_banner()
        self._build_content()
        self._build_log()
        self._build_statusbar()

    # -- 顶栏 -----------------------------------------------------------
    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=CARD, padx=22, pady=8)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)

        title = tk.Frame(header, bg=CARD)
        title.grid(row=0, column=0, sticky="w")
        self._label(title, "智能电子钟", 15, TEXT, True, bg=CARD).pack(anchor="w")
        self._label(title, "USB 连接 · 时间、温度与校时", 9, MUTED, bg=CARD).pack(
            anchor="w", pady=(1, 0)
        )

        tools = tk.Frame(header, bg=CARD)
        tools.grid(row=0, column=1, sticky="e")

        self._label(tools, "串口", 9, MUTED, bg=CARD).pack(side="left", padx=(0, 8))
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Port.TCombobox",
            fieldbackground=CARD,
            background=CARD,
            foreground=TEXT,
            arrowcolor=MUTED,
            bordercolor=BORDER,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=5,
        )
        style.map(
            "Port.TCombobox",
            fieldbackground=[("readonly", CARD)],
            foreground=[("readonly", TEXT)],
            selectbackground=[("readonly", CARD)],
            selectforeground=[("readonly", TEXT)],
        )
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(
            tools,
            textvariable=self.port_var,
            state="readonly",
            width=30,
            style="Port.TCombobox",
            font=_font(9),
        )
        self.port_box.pack(side="left", padx=(0, 6))

        self._link(tools, "刷新", self.refresh_ports).pack(side="left", padx=(2, 10))
        self.connect_btn = self._button(tools, "连接", self.connect, primary=True, width=5)
        self.connect_btn.pack(side="left", padx=(0, 6))
        self.disconnect_btn = self._button(tools, "断开", self.disconnect, width=5)
        self.disconnect_btn.pack(side="left", padx=(0, 14))

        self.status_text = self._label(tools, "● 未连接", 9, RED, True, bg=CARD)
        self.status_text.pack(side="left")

    # -- 模拟提示条 -----------------------------------------------------
    def _build_banner(self) -> None:
        self.banner = tk.Frame(
            self.root,
            bg=AMBER_BG,
            padx=22,
            pady=6,
            highlightbackground=AMBER_BORDER,
            highlightthickness=1,
        )
        self.banner_label = self._label(
            self.banner,
            "模拟演示中 · 数据由本机生成，不是实物测量",
            9,
            AMBER,
            bg=AMBER_BG,
        )
        self.banner_label.pack(side="left")
        self._link(self.banner, "退出模拟", self.disconnect, bg=AMBER_BG).pack(side="right")

    # -- 主内容 ---------------------------------------------------------
    def _build_content(self) -> None:
        content = tk.Frame(self.root, bg=BG, padx=22, pady=12)
        content.grid(row=2, column=0, sticky="nsew")
        content.columnconfigure(0, weight=3)
        content.columnconfigure(1, weight=2, minsize=340)
        content.rowconfigure(0, weight=1)

        left = tk.Frame(content, bg=BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)

        right = tk.Frame(content, bg=BG)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)

        self._build_clock(left)
        self._build_chart(left)
        self._build_temperature(right)
        self._build_control(right)

    def _build_clock(self, parent) -> None:
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        top = tk.Frame(card, bg=CARD)
        top.pack(fill="x")
        self._label(top, "设备时间", 10, TEXT, True, bg=CARD).pack(side="left")
        self.rtc_chip = self._label(top, "等待设备", 9, FAINT, bg=CARD)
        self.rtc_chip.pack(side="right")
        self.alarm_chip = self._label(top, "闹钟 未读", 9, FAINT, bg=CARD)
        self.alarm_chip.pack(side="right", padx=(0, 16))
        self.alarm_chip.configure(cursor="hand2")
        self.alarm_chip.bind("<Button-1>", lambda _e: self.open_alarm_dialog())
        self._link(top, "设置", self.open_alarm_dialog, bg=CARD).pack(side="right", padx=(0, 8))

        self.big_time = self._label(card, "--:--:--", 38, TEXT, True, mono=True, bg=CARD)
        self.big_time.pack(anchor="w", pady=(6, 0))
        date_row = tk.Frame(card, bg=CARD)
        date_row.pack(anchor="w", pady=(2, 0))
        self.big_date = self._label(date_row, "等待连接", 11, MUTED, bg=CARD)
        self.big_date.pack(side="left")
        self.big_week = self._label(date_row, "", 11, MUTED, bg=CARD)
        self.big_week.pack(side="left", padx=(10, 0))

    def _build_chart(self, parent) -> None:
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="nsew")
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)
        top = tk.Frame(card, bg=CARD)
        top.grid(row=0, column=0, sticky="ew")
        self._label(top, "温度趋势", 10, TEXT, True, bg=CARD).pack(side="left")
        self.chart_stats = self._label(top, "暂无数据", 9, FAINT, bg=CARD)
        self.chart_stats.pack(side="right")
        self.canvas = tk.Canvas(card, bg=CARD, highlightthickness=0, height=150, bd=0)
        self.canvas.grid(row=1, column=0, sticky="nsew", pady=(8, 0))
        self.canvas.bind("<Configure>", lambda _e: self.draw_chart())

    def _build_temperature(self, parent) -> None:
        card = self._card(parent)
        card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self._label(card, "环境温度", 10, TEXT, True, bg=CARD).pack(anchor="w")
        self.temp_label = self._label(card, "--.- ℃", 28, TEXT, True, mono=True, bg=CARD)
        self.temp_label.pack(anchor="w", pady=(6, 0))
        self.temp_chip = self._label(card, "DS18B20 等待数据", 9, FAINT, bg=CARD)
        self.temp_chip.pack(anchor="w", pady=(2, 0))
        self.temp_stats = self._label(card, "", 9, MUTED, bg=CARD)
        self.temp_stats.pack(anchor="w", pady=(6, 0))
        self.weather_label = self._label(card, "室外 天气未读取", 9, FAINT, bg=CARD)
        self.weather_label.pack(anchor="w", pady=(4, 0))
        self.weather_label.configure(cursor="hand2")
        self.weather_label.bind("<Button-1>", lambda _e: self._refresh_weather(force=True))

    def _build_control(self, parent) -> None:
        card = self._card(parent)
        card.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        card.columnconfigure(1, weight=1)
        self._label(card, "设备控制", 10, TEXT, True, bg=CARD).grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        rows = tk.Frame(card, bg=CARD)
        rows.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        rows.columnconfigure(1, weight=1)

        # LED
        self._label(rows, "板载 LED", 9, MUTED, bg=CARD).grid(row=0, column=0, sticky="w")
        self.led_text = self._label(rows, "未知", 10, TEXT, bg=CARD)
        self.led_text.grid(row=0, column=1, sticky="w", padx=(16, 0))
        self.led_btn = self._button(rows, "点亮", self.toggle_led, width=5)
        self.led_btn.grid(row=0, column=2, sticky="e")

        # 连续上报
        self._label(rows, "连续上报", 9, MUTED, bg=CARD).grid(
            row=1, column=0, sticky="w", pady=(8, 0)
        )
        self.stream_text = self._label(rows, "关", 10, TEXT, bg=CARD)
        self.stream_text.grid(row=1, column=1, sticky="w", padx=(16, 0), pady=(8, 0))
        self.stream_btn = self._button(rows, "开始", self.toggle_stream, width=5)
        self.stream_btn.grid(row=1, column=2, sticky="e", pady=(8, 0))

        # 校时
        self._label(rows, "时钟校时", 9, MUTED, bg=CARD).grid(
            row=2, column=0, sticky="w", pady=(10, 0)
        )
        self.sync_chip = self._label(rows, "未校时", 9, FAINT, bg=CARD)
        self.sync_chip.grid(row=2, column=1, sticky="w", padx=(16, 0), pady=(10, 0))
        sync_btn = self._button(rows, "同步电脑时间", self.sync_time, primary=True, width=12)
        sync_btn.grid(row=2, column=2, sticky="e", pady=(10, 0))



    # -- 日志 -----------------------------------------------------------
    def _build_log(self) -> None:
        card = self._card(self.root, padx=20, pady=10)
        card.grid(row=3, column=0, sticky="ew", padx=22, pady=(8, 10))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(1, weight=1)

        head = tk.Frame(card, bg=CARD)
        head.grid(row=0, column=0, sticky="ew")
        self._label(head, "运行日志", 10, TEXT, True, bg=CARD).pack(side="left")
        self._link(head, "清空", self.clear_log, bg=CARD).pack(side="right")
        self._link(head, "导出 CSV", self.export_csv, bg=CARD).pack(side="right", padx=(0, 14))
        self._link(head, "命令", self.toggle_console, bg=CARD).pack(side="right", padx=(0, 14))
        self.link_summary = self._label(head, "", 9, FAINT, bg=CARD)
        self.link_summary.pack(side="right", padx=(0, 16))

        body = tk.Frame(card, bg=CARD)
        body.grid(row=1, column=0, sticky="nsew", pady=(6, 0))
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        self.log_text = tk.Text(
            body,
            height=4,
            bg=SURFACE,
            fg=MUTED,
            bd=0,
            relief="flat",
            font=_font(9, mono=True),
            wrap="none",
            insertbackground=TEXT,
            highlightthickness=1,
            highlightbackground=BORDER,
            state="disabled",
        )
        self.log_text.grid(row=0, column=0, sticky="nsew")
        scroll = tk.Scrollbar(body, command=self.log_text.yview, width=12)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.tag_configure("tx", foreground=BLUE)
        self.log_text.tag_configure("rx", foreground=MUTED)
        self.log_text.tag_configure("err", foreground=RED)
        self.log_text.tag_configure("ok", foreground=GREEN)
        self.log_text.tag_configure("info", foreground=AMBER)

        console = tk.Frame(card, bg=CARD)
        self.console_row = console
        self._label(console, "命令", 9, MUTED, bg=CARD).pack(side="left", padx=(0, 8))
        self.cmd_var = tk.StringVar()
        self.cmd_entry = tk.Entry(
            console,
            textvariable=self.cmd_var,
            bg=CARD,
            fg=TEXT,
            insertbackground=TEXT,
            bd=0,
            relief="flat",
            font=_font(9, mono=True),
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.cmd_entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.cmd_entry.bind("<Return>", lambda _e: self.send_manual())
        self._button(console, "发送", self.send_manual).pack(side="left", padx=(8, 0))

    def toggle_console(self) -> None:
        if self.console_visible:
            self.console_row.grid_remove()
            self.console_visible = False
        else:
            self.console_row.grid(row=2, column=0, sticky="ew", pady=(6, 0))
            self.console_visible = True
            self.cmd_entry.focus_set()

    def _build_statusbar(self) -> None:
        bar = tk.Frame(self.root, bg=BG, padx=24, pady=4)
        bar.grid(row=4, column=0, sticky="ew")
        self.hint = self._label(
            bar, "选择串口后点击连接。没有硬件时可以用模拟数据。", 9, FAINT, bg=BG
        )
        self.hint.pack(side="left")
        self.pc_time = self._label(bar, "", 9, FAINT, mono=True, bg=BG)
        self.pc_time.pack(side="right")
        self._link(bar, "模拟演示", self.start_demo, bg=BG).pack(side="right", padx=(0, 16))
        self._label(bar, f"v{__version__}", 9, FAINT, bg=BG).pack(side="right", padx=(0, 16))

    # ------------------------------------------------------------------
    # 串口列表 / 连接
    # ------------------------------------------------------------------
    def refresh_ports(self) -> None:
        ports = list_ports_info()
        self.port_map.clear()
        labels: list[str] = []
        for p in ports:
            desc = (p.description or "").strip()
            label = f"{p.device}  {desc}" if desc else p.device
            if len(label) > 46:
                label = label[:44] + "…"
            while label in self.port_map:
                label += " "
            self.port_map[label] = p
            labels.append(label)
        self.port_box["values"] = labels
        current = self.port_var.get()
        if labels and current not in self.port_map:
            likely = find_likely_port(ports)
            target = next(
                (lab for lab, p in self.port_map.items() if likely and p.device == likely.device),
                labels[0],
            )
            self.port_var.set(target)
        elif not labels:
            self.port_var.set("")
        if not self.connected and not self.simulated:
            if ports:
                likely = find_likely_port(ports)
                self._set_hint(
                    f"发现 {len(ports)} 个串口"
                    + (f"，已选中 {likely.device}" if likely else "，请手动选择")
                )
            else:
                self._set_hint("没有发现串口：检查 USB 数据线、电源和 CH32 固件。")

    def _selected_port(self) -> str | None:
        label = self.port_var.get().strip()
        if not label:
            return None
        info = self.port_map.get(label)
        if info:
            return info.device
        return label.split()[0] if label else None

    def connect(self) -> None:
        if self.connected:
            return
        port = self._selected_port()
        if not port:
            messagebox.showinfo("选择串口", "没有可用串口。请插好 USB 数据线并点“刷新”。")
            return
        self.start_serial(port)

    def start_serial(self, port: str, quiet: bool = False) -> None:
        self._cancel_reconnect()
        if self.simulated:
            self.stop_simulator()
        self.last_port = port
        link = SerialLink(
            port,
            on_line=lambda line: self.inbox.put(("line", line)),
            on_error=lambda msg: self.inbox.put(("error", msg)),
            on_close=lambda: self.inbox.put(("closed", None)),
        )
        try:
            link.open()
        except LinkError as exc:
            self._set_status("● 打开失败", RED)
            self.log(f"打开 {port} 失败：{exc}", "err")
            if not quiet:
                messagebox.showerror("连接失败", str(exc))
            return
        self.link = link
        self.connected = True
        self.handshaken = False
        self.stream_on = False
        self.bad_frames = 0
        self.last_rx = time.monotonic()
        self.expect_close = False
        self.link.stats.reset()
        self._set_status(f"● 已连接 {port}", AMBER)
        self._set_hint(f"已打开 {port}，正在握手……")
        self.log(f"打开 {port} · 115200 8N1", "info")
        self._send(cmd_ping())
        self._send(cmd_info())
        self._send(cmd_stream(True))
        self._send(cmd_alarm_get())
        self._refresh_weather()
        self.stream_on = True
        self._update_stream_ui()
        self.root.after(2500, self._check_handshake)

    def _check_handshake(self) -> None:
        if self.connected and not self.handshaken:
            self._set_status("● 已连接 · 无应答", RED)
            self.log("2.5 秒内没收到应答。检查 U1 固件、波特率和 PA2/PA3 连线。", "err")
            self._set_hint("端口能打开但没有协议应答：先看 docs/05 排障。")

    def disconnect(self) -> None:
        self._cancel_reconnect()
        self.expect_close = True
        link, self.link = self.link, None
        if link is not None:
            try:
                if self.stream_on and link.is_open:
                    link.write_line(cmd_stream(False))
            except Exception:
                pass
            link.close()
        self.connected = False
        self.stream_on = False
        self.handshaken = False
        self._update_stream_ui()
        if self.simulated:
            self.stop_simulator()
        self._set_status("● 未连接", RED)
        self.log("已断开。", "info")
        self._set_hint("选择串口后可重新连接。")

    def start_demo(self) -> None:
        if self.connected:
            self.disconnect()
        self.stop_simulator()
        self.sim = SimulatorServer(port=0, model=DeviceModel(), on_log=self._sim_log)
        try:
            port = self.sim.start()
        except Exception as exc:
            messagebox.showerror("模拟器启动失败", str(exc))
            self.sim = None
            return
        self.simulated = True
        self.banner.grid(row=1, column=0, sticky="ew", padx=22, pady=(8, 0))
        self.port_box.configure(state="disabled")
        self.port_var.set("内置模拟器")
        self.connect_btn.config(state="disabled", bg="#A9C1F5", activebackground="#A9C1F5")
        self._set_hint("模拟数据仅用于预览界面和演练，不能作为实物测试证据。")
        self.log("启动内置模拟器……", "info")
        self.root.after(150, lambda: self._connect_sim(port))

    def _connect_sim(self, port: int) -> None:
        link = TcpLink(
            "127.0.0.1",
            port,
            on_line=lambda line: self.inbox.put(("line", line)),
            on_error=lambda msg: self.inbox.put(("error", msg)),
            on_close=lambda: self.inbox.put(("closed", None)),
        )
        try:
            link.open()
        except LinkError as exc:
            messagebox.showerror("模拟器连接失败", str(exc))
            self.stop_simulator()
            return
        self.link = link
        self.connected = True
        self.handshaken = False
        self.stream_on = False
        self.last_rx = time.monotonic()
        self.expect_close = False
        self.link.stats.reset()
        self._set_status("● 模拟在线", GREEN)
        self.log("已连接内置模拟器。", "info")
        self._send(cmd_ping())
        self._send(cmd_info())
        self._send(cmd_stream(True))
        self._send(cmd_alarm_get())
        self._refresh_weather()
        self.stream_on = True
        self._update_stream_ui()

    def _sim_log(self, message: str) -> None:
        # 只保留模拟器生命周期信息，不把每条虚拟收发都刷进日志
        if message.startswith("模拟器"):
            self.inbox.put(("sim", message))

    def stop_simulator(self) -> None:
        sim, self.sim = self.sim, None
        if sim is not None:
            sim.stop()
        self.simulated = False
        self.banner.grid_remove()
        if not self._closing:
            self.port_box.configure(state="readonly")
            self.connect_btn.config(state="normal", bg=BLUE, activebackground=BLUE_DARK)
            self.refresh_ports()

    # ------------------------------------------------------------------
    # 发送 / 接收
    # ------------------------------------------------------------------
    def _send(self, command: str) -> bool:
        link = self.link
        if link is None or not link.is_open:
            self.log("未连接，命令未发送。", "err")
            return False
        try:
            link.write_line(command)
        except (LinkError, ValueError) as exc:
            self.log(f"发送失败：{exc}", "err")
            return False
        self.log(f"TX  {command}", "tx")
        return True

    def send_manual(self) -> None:
        text = self.cmd_var.get()
        if not text.strip():
            return
        try:
            text = normalize_command(text)
        except ValueError as exc:
            self.log(f"命令非法：{exc}", "err")
            return
        if self._send(text):
            self.cmd_var.set("")

    def _drain(self) -> None:
        try:
            for _ in range(200):
                try:
                    kind, payload = self.inbox.get_nowait()
                except queue.Empty:
                    break
                try:
                    if kind == "line":
                        self._handle_line(str(payload))
                    elif kind == "error":
                        self.log(f"链路错误：{payload}", "err")
                    elif kind == "closed":
                        self._handle_closed()
                    elif kind == "sim":
                        self.log(f"SIM {payload}", "info")
                except Exception as exc:
                    self.log(f"界面处理异常：{exc.__class__.__name__}: {exc}", "err")
            while True:
                try:
                    weather = self.weather_queue.get_nowait()
                except queue.Empty:
                    break
                self._weather_done(weather)
        finally:
            if not self._closing:
                self.root.after(60, self._drain)

    def _handle_line(self, line: str) -> None:
        self.last_rx = time.monotonic()
        try:
            message = parse_line(line)
        except ProtocolError as exc:
            self.bad_frames += 1
            self.log(f"RX  {line[:120]}", "rx")
            self.log(f"坏帧：{exc}", "err")
            return
        if isinstance(message, SampleMessage):
            self._on_sample(message.sample)
            return
        self.log(f"RX  {line}", "rx")
        if isinstance(message, InfoMessage):
            self.info = message.fields
            self._update_info()
        elif isinstance(message, AlarmMessage):
            self._on_alarm(message)
        elif isinstance(message, OkMessage):
            self._on_ok(message)
        elif isinstance(message, ErrorMessage):
            self.log(f"设备返回错误：{message.code}", "err")
            self._set_hint(f"设备错误：{message.text}")
            if message.code in ("BAD_TIME", "BUSY"):
                messagebox.showwarning("设备返回错误", f"{message.code}\n{message.text}")
        elif isinstance(message, UnknownMessage):
            self.log(f"未识别行：{message.text[:120]}", "info")

    def _on_ok(self, message: OkMessage) -> None:
        kind = message.kind
        if kind == "PONG":
            if not self.handshaken:
                self.handshaken = True
                self._set_status("● 在线", GREEN)
                self.log("握手成功，链路正常。", "ok")
                self._set_hint("可以校时、读取温度或控制 LED 了。")
        elif kind == "TIME_QUEUED":
            self.log("校时命令已入队，等待回读确认。", "info")
        elif kind == "STREAM":
            self.stream_on = len(message.parts) > 1 and message.parts[1] == "1"
            self._update_stream_ui()

    def _refresh_weather(self, force: bool = False) -> None:
        if self._closing or (self.weather_busy and not force):
            return
        if self.weather_timer is not None:
            try:
                self.root.after_cancel(self.weather_timer)
            except Exception:
                pass
            self.weather_timer = None
        self.weather_busy = True

        def work() -> None:
            self.weather_queue.put(fetch_or_cache())

        threading.Thread(target=work, daemon=True).start()

    def _weather_done(self, weather: Weather | None) -> None:
        self.weather_busy = False
        if self._closing:
            return
        if weather is None:
            self.weather_label.config(text="室外 天气不可用（点此重试）", fg=FAINT)
        else:
            self.weather = weather
            self.weather_label.config(
                text=f"室外 {weather.line} · {weather.age_text}", fg=MUTED
            )
            if self.connected:
                self._send(cmd_weather(weather.temp_c, weather.humidity))
        self.weather_timer = self.root.after(600000, self._refresh_weather)

    def _on_alarm(self, message: AlarmMessage) -> None:
        self.alarm = message
        if message.enabled:
            self.alarm_chip.config(text=f"闹钟 {message.time_text}", fg=AMBER)
        else:
            self.alarm_chip.config(text="闹钟 关", fg=FAINT)
        if self.alarm_window is not None and self.alarm_window.winfo_exists():
            state = "开启" if message.enabled else "关闭"
            try:
                self.alarm_dialog_status.config(text=f"当前：{state} {message.time_text}")
            except Exception:
                pass
        self.log(f"闹钟：{'开启' if message.enabled else '关闭'} {message.time_text}", "info")

    def open_alarm_dialog(self) -> None:
        if self.alarm_window is not None and self.alarm_window.winfo_exists():
            self.alarm_window.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("闹钟设置")
        win.configure(bg=CARD)
        win.geometry("+180+180")
        win.resizable(False, False)
        win.transient(self.root)
        self.alarm_window = win

        frame = tk.Frame(win, bg=CARD, padx=22, pady=18)
        frame.pack(fill="both", expand=True)
        self._label(frame, "闹钟", 13, TEXT, True).pack(anchor="w")
        self.alarm_dialog_status = self._label(frame, "读取中…", 9, MUTED)
        self.alarm_dialog_status.pack(anchor="w", pady=(4, 10))

        self._label(frame, "时间（HH:MM，24 小时制）", 9, MUTED).pack(anchor="w")
        self.alarm_var = tk.StringVar(
            value=self.alarm.time_text if self.alarm else "07:00"
        )
        entry = tk.Entry(
            frame, textvariable=self.alarm_var, width=10, font=_font(16, mono=True),
            bg=SURFACE, fg=TEXT, insertbackground=TEXT, bd=0,
            highlightthickness=1, highlightbackground=BORDER,
        )
        entry.pack(anchor="w", pady=(5, 14), ipady=5)
        entry.select_range(0, "end")
        entry.focus_set()

        row = tk.Frame(frame, bg=CARD)
        row.pack(fill="x")
        self._button(row, "保存并开启", self._alarm_save, primary=True, width=10).pack(side="left")
        self._button(row, "关闭闹钟", self._alarm_off, width=8).pack(side="left", padx=(8, 0))

        row2 = tk.Frame(frame, bg=CARD)
        row2.pack(fill="x", pady=(10, 0))
        self._button(row2, "停止响铃", self._alarm_stop, width=8).pack(side="left")
        self._button(row2, "取消", self._close_alarm_dialog, width=5).pack(side="right")

        entry.bind("<Return>", lambda _e: self._alarm_save())

    def _alarm_save(self) -> None:
        text = self.alarm_var.get().strip()
        try:
            hh, mm = text.split(":")
            hour, minute = int(hh), int(mm)
            if not (0 <= hour <= 23 and 0 <= minute <= 59) or len(text) != 5:
                raise ValueError
        except Exception:
            messagebox.showwarning("时间格式", "请输入 HH:MM，例如 07:30（24 小时制）")
            return
        if self._send(cmd_alarm_set(hour, minute)):
            self.root.after(250, lambda: self._send(cmd_alarm_get()) if self.connected else None)

    def _alarm_off(self) -> None:
        if self._send(cmd_alarm_off()):
            self.root.after(250, lambda: self._send(cmd_alarm_get()) if self.connected else None)

    def _alarm_stop(self) -> None:
        self._send(cmd_alarm_stop())

    def _close_alarm_dialog(self) -> None:
        if self.alarm_window is not None:
            try:
                self.alarm_window.destroy()
            except Exception:
                pass
            self.alarm_window = None

    def _on_sample(self, sample: Sample) -> None:
        self.last_sample = sample
        self.samples.append(sample)
        if not self.handshaken:
            self.handshaken = True
            self._set_status("● 在线", GREEN)
            self.log("收到数据，链路正常。", "ok")
        self.records.append(
            {
                "received_at": dt.datetime.now().isoformat(timespec="seconds"),
                "device_date": sample.date_text,
                "device_time": sample.time_text,
                "temperature_c": "" if sample.temp_c is None else f"{sample.temp_c:.1f}",
                "temp_valid": int(sample.temp_valid),
                "rtc_ok": int(sample.rtc_ok),
                "led": int(sample.led),
                "raw": sample.raw,
            }
        )
        flags = (sample.temp_valid, sample.rtc_ok, sample.led)
        now = time.monotonic()
        if self._last_flags != flags or now - self._last_data_log >= 10:
            temp = f"{sample.temp_c:.1f} ℃" if sample.temp_c is not None else "温度无效"
            self.log(
                f"数据 {sample.time_text} · {temp} · RTC {'正常' if sample.rtc_ok else '异常'}",
                "rx",
            )
            self._last_data_log = now
            self._last_flags = flags
        self._render_sample(sample)
        self._check_sync(sample)

    def _render_sample(self, s: Sample) -> None:
        self.big_time.config(text=s.time_text)
        self.big_date.config(text=f"{s.device_time.year}年{s.device_time.month}月{s.device_time.day}日")
        self.big_week.config(text=f"星期{s.weekday_cn}")
        if s.rtc_ok:
            self.rtc_chip.config(text="RTC 正常", fg=GREEN)
        else:
            self.rtc_chip.config(text="RTC 需要校时", fg=RED)
        if s.temp_c is None:
            self.temp_label.config(text="--.- ℃", fg=FAINT)
            self.temp_chip.config(text="DS18B20 无有效读数", fg=RED)
        else:
            self.temp_label.config(text=f"{s.temp_c:.1f} ℃", fg=TEXT)
            self.temp_chip.config(text="DS18B20 正常", fg=MUTED)
        self.led_text.config(text="已点亮" if s.led else "已熄灭")
        self.led_btn.config(text="熄灭" if s.led else "点亮")
        self.draw_chart()
        self._update_temp_stats()

    def _update_temp_stats(self) -> None:
        vals = [s.temp_c for s in self.samples if s.temp_c is not None]
        if not vals:
            self.temp_stats.config(text="")
            self.chart_stats.config(text="暂无有效温度")
            return
        self.temp_stats.config(
            text=f"最低 {min(vals):.1f} · 最高 {max(vals):.1f} · 平均 {sum(vals) / len(vals):.1f} ℃"
        )
        self.chart_stats.config(text=f"最近 {len(vals)} 个有效读数")

    def _check_sync(self, s: Sample) -> None:
        if not self.sync_target or self.sync_checked:
            return
        delta = abs((s.device_time - self.sync_target).total_seconds())
        if delta <= 2:
            self.sync_checked = True
            self.sync_chip.config(text="校时成功", fg=GREEN)
            self.log(f"校时回读成功，偏差 {delta:.0f} 秒。", "ok")
            self.sync_target = None
        elif time.monotonic() > self.sync_deadline:
            self.sync_checked = True
            self.sync_chip.config(text="校时未确认", fg=RED)
            self.log("校时后回读时间不一致，检查 DS1302 与 RTC 任务。", "err")
            self.sync_target = None

    def _handle_closed(self) -> None:
        was_connected = self.connected
        self.connected = False
        self.handshaken = False
        self.stream_on = False
        self._update_stream_ui()
        self.link = None
        if self._closing:
            return
        if self.expect_close:
            self._set_status("● 未连接", RED)
            return
        if not was_connected:
            return
        if self.simulated:
            self._set_status("● 模拟断开", RED)
            self.stop_simulator()
            self.log("模拟器连接断开。", "err")
            return
        if self.auto_reconnect.get() and self.last_port:
            self._set_status("● 重连中", AMBER)
            self.log("连接意外断开，2 秒后自动重连。", "err")
            self._schedule_reconnect()
        else:
            self._set_status("● 已断开", RED)

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------
    def get_once(self) -> None:
        self._send(cmd_get())

    def sync_time(self) -> None:
        if not self.connected:
            self.log("未连接，无法校时。", "err")
            return
        target = dt.datetime.now().replace(microsecond=0)
        self.sync_target = target
        self.sync_checked = False
        self.sync_deadline = time.monotonic() + 3.0
        self.sync_chip.config(text="正在校时…", fg=AMBER)
        if self._send(cmd_settime(target)):
            self.root.after(500, lambda: self._send(cmd_get()) if self.connected else None)

    def toggle_stream(self) -> None:
        if not self.connected:
            self.log("未连接。", "err")
            return
        new_state = not self.stream_on
        if self._send(cmd_stream(new_state)):
            self.stream_on = new_state
            self._update_stream_ui()

    def toggle_led(self) -> None:
        if not self.connected:
            self.log("未连接。", "err")
            return
        current = bool(self.last_sample.led) if self.last_sample else False
        self._send(cmd_led(not current))

    def _update_stream_ui(self) -> None:
        self.stream_btn.config(text="停止" if self.stream_on else "开始")
        self.stream_text.config(text="开" if self.stream_on else "关")

    def _update_info(self) -> None:
        fw = self.info.get("FW", "—")
        mcu = self.info.get("MCU", "—")
        bridge = self.info.get("BRIDGE", "—")
        self.log(f"固件 {fw} · {mcu} / {bridge}", "info")

    def export_csv(self) -> None:
        if not self.records:
            messagebox.showinfo("没有数据", "至少收到一帧数据后再导出。")
            return
        default = "clocklink_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S") + ".csv"
        filename = filedialog.asksaveasfilename(
            title="保存采集数据",
            defaultextension=".csv",
            initialfile=default,
            filetypes=[("CSV 文件", "*.csv")],
        )
        if not filename:
            return
        try:
            with open(filename, "w", newline="", encoding="utf-8-sig") as fp:
                writer = csv.DictWriter(fp, fieldnames=list(self.records[0].keys()))
                writer.writeheader()
                writer.writerows(self.records)
        except OSError as exc:
            messagebox.showerror("保存失败", str(exc))
            return
        self.log(f"已导出 {len(self.records)} 条记录", "ok")
        self._set_hint(f"CSV 已保存：{filename}")

    # ------------------------------------------------------------------
    # 绘图
    # ------------------------------------------------------------------
    def draw_chart(self) -> None:
        c = self.canvas
        c.delete("all")
        w = max(c.winfo_width(), 420)
        h = max(c.winfo_height(), 150)
        left, right, top, bottom = 48, w - 12, 10, h - 24
        for frac in (0.0, 0.5, 1.0):
            y = top + frac * (bottom - top)
            c.create_line(left, y, right, y, fill="#EDF0F4")
        values = [s.temp_c for s in self.samples]
        valid = [v for v in values if v is not None]
        if not valid:
            c.create_text(w / 2, h / 2, text="等待温度数据", fill=FAINT, font=_font(10))
            return
        lo, hi = min(valid), max(valid)
        if hi - lo < 1.0:
            mid = (hi + lo) / 2
            lo, hi = mid - 0.5, mid + 0.5
        else:
            pad = (hi - lo) * 0.2
            lo, hi = lo - pad, hi + pad
        for frac in (0.0, 0.5, 1.0):
            value = hi - frac * (hi - lo)
            y = top + frac * (bottom - top)
            c.create_text(left - 8, y, text=f"{value:.1f}", anchor="e", fill=FAINT, font=_font(8, mono=True))
        n = len(values)
        denom = max(1, n - 1)
        coords: list[float] = []
        for i, value in enumerate(values):
            if value is None:
                if len(coords) >= 4:
                    self._area(c, coords, bottom)
                coords = []
                continue
            x = left + i * (right - left) / denom
            y = bottom - (value - lo) * (bottom - top) / (hi - lo)
            coords.extend((x, y))
        if len(coords) >= 4:
            self._area(c, coords, bottom)
        # 折线
        c.create_line(*coords, fill=BLUE, width=2, smooth=False) if len(coords) >= 4 else None
        if len(coords) == 2:
            c.create_oval(coords[0] - 2, coords[1] - 2, coords[0] + 2, coords[1] + 2, fill=BLUE, outline="")
        for i in range(n - 1, -1, -1):
            if values[i] is not None:
                x = left + i * (right - left) / denom
                y = bottom - (values[i] - lo) * (bottom - top) / (hi - lo)
                c.create_oval(x - 3, y - 3, x + 3, y + 3, fill=BLUE, outline=CARD, width=1)
                break
        c.create_text(right, h - 8, text="现在", anchor="e", fill=FAINT, font=_font(8))
        c.create_text(left, h - 8, text="较早", anchor="w", fill=FAINT, font=_font(8))

    def _area(self, c: tk.Canvas, coords: list[float], bottom: float) -> None:
        points = coords + [coords[-2], bottom, coords[0], bottom]
        c.create_polygon(*points, fill="#EDF3FF", outline="")

    # ------------------------------------------------------------------
    # 状态 / 日志
    # ------------------------------------------------------------------
    def _set_status(self, text: str, color: str) -> None:
        self.status_text.config(text=text, fg=color)

    def _set_hint(self, text: str) -> None:
        self.hint.config(text=text)

    def log(self, message: str, tag: str = "info") -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        self.log_text.config(state="normal")
        self.log_text.insert("end", f"{stamp}   {message}\n", tag)
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 500:
            self.log_text.delete("1.0", "80.0")
        self.log_text.see("end")
        self.log_text.config(state="disabled")

    def clear_log(self) -> None:
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

    # ------------------------------------------------------------------
    # 周期任务
    # ------------------------------------------------------------------
    def _tick(self) -> None:
        if self._closing:
            return
        try:
            now = dt.datetime.now()
            self.pc_time.config(text=now.strftime("%H:%M:%S"))
            if self.connected:
                age = time.monotonic() - self.last_rx
                if self.stream_on and age > 3.5:
                    if self.handshaken:
                        self._set_status("● 在线 · 无数据", AMBER)
                        self._set_hint("超过 3.5 秒没有新数据，可以点“立即读取”检查。")
                    else:
                        self._set_status("● 已连接 · 无应答", RED)
                elif self.handshaken:
                    self._set_status("● 模拟在线" if self.simulated else "● 在线", GREEN)
                stats = self.link.stats if self.link else None
                if stats:
                    up = int(stats.uptime)
                    name = "模拟器" if self.simulated else self.link.name
                    self.link_summary.config(
                        text=f"{name} · 收 {stats.rx_lines} 帧 · 坏帧 {self.bad_frames} · "
                        f"{up // 60:02d}:{up % 60:02d}"
                    )
            else:
                self.link_summary.config(text="")
        finally:
            if not self._closing:
                self.root.after(500, self._tick)

    def _schedule_reconnect(self) -> None:
        self._cancel_reconnect()
        self.reconnect_job = self.root.after(2000, self._attempt_reconnect)

    def _attempt_reconnect(self) -> None:
        self.reconnect_job = None
        if self._closing or self.connected or not self.last_port:
            return
        if not self.auto_reconnect.get():
            return
        self.start_serial(self.last_port, quiet=True)
        if not self.connected:
            self._schedule_reconnect()

    def _cancel_reconnect(self) -> None:
        if self.reconnect_job:
            try:
                self.root.after_cancel(self.reconnect_job)
            except Exception:
                pass
            self.reconnect_job = None

    # ------------------------------------------------------------------
    def on_close(self) -> None:
        self._closing = True
        self._cancel_reconnect()
        if self.weather_timer is not None:
            try:
                self.root.after_cancel(self.weather_timer)
            except Exception:
                pass
            self.weather_timer = None
        try:
            if self.link and self.stream_on and self.link.is_open:
                self.link.write_line(cmd_stream(False))
        except Exception:
            pass
        if self.link:
            try:
                self.link.close()
            except Exception:
                pass
        self.stop_simulator()
        self.root.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="智能电子钟 USB 上位机")
    parser.add_argument("--demo", action="store_true", help="启动即连接内置模拟器（非实物）")
    args = parser.parse_args(argv)

    try:
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    root = tk.Tk()
    ClockLinkApp(root, demo=args.demo)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
