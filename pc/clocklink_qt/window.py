from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPointF, QPropertyAnimation, QTemporaryDir, QTimer, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QMessageBox, QProgressDialog,
    QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from .artwork import Glass, Motion, RiseEffect, Sky
from .backend import Backend
from .brand import BrandMark
from .chrome import WINDOWS, ChromeWindow, WindowControl
from .courses_page import CoursesPage
from .dashboard_parts import AlarmCard, ClockCard, FaceCard, box, frame, picker, rule, select_value
from .device_pages import DiagnosticsPage
from .dialog import WorkbenchDialog
from .firmware_page import FirmwarePage
from .help_page import HelpPage
from .style import WorkbenchCombo, button, label
from .temperature import TemperatureCard
from .timetable import TodayCard, day_in_beijing
from .weather_settings import WeatherSettings


class MainWindow(ChromeWindow):
    def __init__(self, executable, data, *, demo=False, port="", guide=False):
        super().__init__()
        self.setWindowTitle("ClockLink · 桌面上位机" + (" · 模拟板卡" if demo else ""))
        self.resize(1240, 740)
        self.setMinimumSize(930, 640)
        self.demo = demo
        self.auto_port = port
        self.board = None
        self.weather = None
        self.connecting = False
        self.manual_disconnect = False
        self.day_writing = False
        self.firmware_dialog = None
        self.motion = Motion(self)
        self.backend = Backend(self, executable, data)
        self.backend.ready.connect(self.core_ready)
        self.backend.event.connect(self.core_event)
        self.backend.log.connect(self.report)
        self.backend.stopped.connect(self.core_stopped)
        self.courses = CoursesPage(self.backend, self.report, guide=guide, animate=self.motion.enabled)
        self.course_popup = WorkbenchDialog("管理课表", self.courses, self, self.motion, 595,
                                          lambda: not self.courses.writing)
        self.diagnostics = DiagnosticsPage(self.backend)
        self.diagnostics_popup = WorkbenchDialog("联调记录", self.diagnostics, self, self.motion, 650)

        sky = Sky(self.motion)
        self.setCentralWidget(sky)
        outer = QVBoxLayout(sky)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.pages = QStackedWidget(objectName="workspaceTabs")
        outer.addWidget(self.top_bar())
        dock = QWidget()
        self.workbench = self.centered(dock, 23, 15)
        outer.addWidget(dock, 1)
        layout = box(self.workbench, 0, 13)
        layout.addWidget(self.link_bar())
        layout.addWidget(self.pages, 1)

        overview = QWidget()
        dashboard = QGridLayout(overview)
        dashboard.setContentsMargins(0, 0, 0, 0)
        dashboard.setSpacing(13)
        dashboard.setColumnStretch(0, 11)
        dashboard.setColumnStretch(1, 9)
        dashboard.setRowStretch(0, 7)
        dashboard.setRowStretch(1, 5)
        self.clock = ClockCard(self.motion)
        self.today = TodayCard(self.motion, self.open_courses, self.write_today)
        self.alarms = AlarmCard(self.motion, self.control, self.open_courses)
        self.faces = FaceCard(self.motion, self.control, self.report)
        self.temperature = TemperatureCard(self.motion, self.report)
        self.device = self.device_card()
        self.sounds = self.sound_card()
        self.weather_settings = WeatherSettings(self.motion, self.backend, self.report)
        self.today.pages_changed.connect(self.faces.set_timetable)
        self.courses.preview_changed.connect(self.today.set_book)
        dashboard.addWidget(self.clock, 0, 0)
        dashboard.addWidget(self.today, 0, 1)
        dashboard.addWidget(self.faces, 1, 0, 1, 2)
        self.pages.addWidget(overview)
        self.pages.addWidget(self.alarms)
        self.pages.addWidget(self.temperature)
        settings = QWidget()
        settings_layout = QVBoxLayout(settings)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.setSpacing(13)
        device_settings = QHBoxLayout()
        device_settings.setSpacing(13)
        for panel in (self.device, self.sounds):
            device_settings.addWidget(panel, 1)
        settings_layout.addLayout(device_settings)
        settings_layout.addWidget(self.weather_settings)
        settings_layout.addStretch()
        settings_view = QScrollArea()
        settings_view.setFrameShape(QFrame.Shape.NoFrame)
        settings_view.setWidgetResizable(True)
        settings_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        settings_view.viewport().setAutoFillBackground(False)
        settings_view.setWidget(settings)
        settings.setAutoFillBackground(False)
        self.pages.addWidget(settings_view)
        self.firmware = FirmwarePage(self.motion, self.start_firmware)
        self.pages.addWidget(self.firmware)
        self.help = HelpPage(self.motion, self.open_course_help, self.courses.open_extension, self.report)
        self.pages.addWidget(self.help)
        self.choose_tab(0)

        self.statusBar().setSizeGripEnabled(not WINDOWS)
        self.statusBar().showMessage("启动串口与课表服务…", 4000)
        self.set_board(None, None, {})
        if self.motion.enabled:
            for index, card in enumerate((self.clock, self.today, self.faces)):
                QTimer.singleShot(40 + index * 40, lambda widget=card: self.fade_in(widget))
        self.calendar = QTimer(self, interval=15000)
        self.calendar.timeout.connect(self.offline_date)
        self.calendar.start()
        QTimer.singleShot(0, self.backend.start)
        self.usb_watch = QTimer(self, interval=3500)
        self.usb_watch.timeout.connect(self.check_usb)
        self.usb_watch.start()

    def centered(self, outer, margin, top=0):
        row = QHBoxLayout(outer)
        row.setContentsMargins(margin, top, margin, top)
        row.addStretch()
        frame = QWidget()
        frame.setMaximumWidth(1320)
        row.addWidget(frame, 100)
        row.addStretch()
        return frame

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "workbench", None):
            # Keep long rows readable on wide displays while giving previews more room.
            width = max(1320, min(1760, round(event.size().height() * 1.55)))
            self.workbench.setMaximumWidth(width)

    def top_bar(self):
        border = frame("topBar")
        self.chrome_bar = border
        row = QHBoxLayout(border)
        row.setContentsMargins(21, 0, 12, 0)
        row.setSpacing(7)
        border.setFixedHeight(56)
        row.addWidget(BrandMark())
        row.addWidget(label("ClockLink", "brand"))
        row.addSpacing(23)
        self.nav = []
        for index, name in enumerate(("总览", "闹钟", "环境", "设置", "固件升级", "帮助")):
            tab = button(name, lambda _=False, i=index: self.choose_tab(i), role="nav")
            tab.setCheckable(True)
            tab.setMinimumWidth(62)
            self.nav.append(tab)
            row.addWidget(tab)
        row.addStretch()
        self.header_clock = label("--:--:--", "headerClock")
        self.header_clock.setAccessibleName("板卡时间")
        self.header_clock.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.header_clock.setFixedWidth(92)
        row.addWidget(self.header_clock)
        self.status = label("● 未连接", "chip")
        self.status.setObjectName("connectStatus")
        self.status.setFixedHeight(29)
        row.addWidget(self.status)
        row.addSpacing(6)
        divider = frame("rule")
        divider.setFixedSize(1, 20)
        row.addWidget(divider)
        self.full_button = WindowControl("full", self.toggle_fullscreen)
        row.addWidget(self.full_button)
        if WINDOWS:
            row.addWidget(WindowControl("min", self.showMinimized))
            self.max_button = WindowControl("max", self.toggle_maximized)
            row.addWidget(self.max_button)
            row.addWidget(WindowControl("close", self.close))
        return border

    def choose_tab(self, index):
        self.pages.setCurrentIndex(index)
        for i, tab in enumerate(self.nav):
            tab.setChecked(i == index)

    def link_bar(self):
        surface = Glass(self.motion, "link")
        surface.setMinimumHeight(61)
        row = QHBoxLayout(surface)
        row.setContentsMargins(15, 8, 15, 8)
        info = QVBoxLayout()
        info.setSpacing(3)
        self.link_title = label("USB 连接")
        self.link_hint = label("插好 USB 数据线后，选择设备。", "muted")
        info.addWidget(self.link_title)
        info.addWidget(self.link_hint)
        row.addLayout(info, 1)
        self.port_box = WorkbenchCombo()
        self.port_box.setMinimumWidth(185)
        self.port_box.setAccessibleName("串口")
        self.port_box.currentIndexChanged.connect(self.update_connection)
        row.addWidget(self.port_box)
        self.scan = button("刷新", self.scan_ports)
        self.demo_button = button("模拟演示", self.start_demo, role="quiet")
        self.connect_button = button("连接设备", self.toggle_connection, primary=True)
        self.connect_button.setObjectName("connectBoard")
        self.course_review = button("课表待同步", self.open_courses, role="quiet")
        self.course_review.hide()
        row.addWidget(self.demo_button)
        row.addWidget(self.scan)
        row.addWidget(self.course_review)
        row.addWidget(self.connect_button)
        return surface

    def sound_card(self):
        surface = Glass(self.motion, "card", 5.5)
        layout = box(surface, 20, 13)
        layout.addWidget(label("时钟音效", "heading"))
        self.sound_controls = []
        for title, detail, setting in (
            ("走秒咔哒声", "每秒一声，交替模拟转轮咔哒。", "sound_tick"),
            ("正点报时", "整点前五声短音，整点一声高音。", "sound_hour"),
        ):
            row = QHBoxLayout()
            captions = QVBoxLayout()
            captions.setSpacing(4)
            captions.addWidget(label(title))
            captions.addWidget(label(detail, "muted"))
            row.addLayout(captions, 1)
            switch = button("关闭", lambda checked, name=setting: self.control(name, value=checked))
            switch.setCheckable(True)
            switch.setAccessibleName(title)
            switch.setMinimumWidth(76)
            row.addWidget(switch)
            self.sound_controls.append(switch)
            layout.addLayout(row)
            layout.addWidget(rule())
        self.sound_status = label("", "muted")
        self.sound_status.setWordWrap(True)
        layout.addWidget(self.sound_status)
        layout.addStretch()
        return surface

    def update_sound(self, state):
        available = bool(state and state["info"].get("AUDIO") == "1")
        current = state.get("sound", 0) if available else 0
        for bit, control in enumerate(self.sound_controls):
            enabled = bool(current & (1 << bit))
            control.setEnabled(available and not self.day_writing)
            control.setChecked(enabled)
            control.setText("开启" if enabled else "关闭")
        if available:
            status = "由板载蜂鸣器播放 · 开关保存在板卡"
        elif state:
            status = "当前固件未提供时钟音效"
        else:
            status = "连接板卡后读取音效开关"
        self.sound_status.setText(status)

    def device_card(self):
        surface = Glass(self.motion, "card", 3.4)
        layout = box(surface, 18, 9)
        heading = QHBoxLayout()
        heading.addWidget(label("板卡设置", "heading"))
        heading.addStretch()
        self.board_port = label("USB CDC", "chip")
        heading.addWidget(self.board_port)
        layout.addLayout(heading)
        led = QHBoxLayout()
        text = QVBoxLayout()
        text.addWidget(label("LED2 手动开关"))
        self.led_state = label("等待回读", "muted")
        text.addWidget(self.led_state)
        led.addLayout(text, 1)
        self.led_button = button("关闭", self.toggle_led)
        self.led_button.setCheckable(True)
        self.led_button.setAccessibleName("板载 LED2")
        led.addWidget(self.led_button)
        layout.addLayout(led)
        layout.addWidget(rule())
        flash = QHBoxLayout()
        flash.addWidget(label("闹钟提醒灯"), 1)
        self.flash = picker(("关闭", "慢闪 · 1 Hz", "快闪 · 2.5 Hz", "双闪 · 每秒一组"),
                            range(4), lambda value: self.control("flash", value=value), "闹钟提醒灯")
        flash.addWidget(self.flash)
        layout.addLayout(flash)
        layout.addWidget(rule())
        fmt = QHBoxLayout()
        fmt.addWidget(label("OLED 时制"), 1)
        self.format = picker(("12 小时", "24 小时"), (12, 24),
                             lambda value: self.control("format", value=value), "OLED 时制")
        fmt.addWidget(self.format)
        layout.addLayout(fmt)
        self.config = label("连接设备后读取设置", "muted")
        self.config.setWordWrap(True)
        layout.addWidget(self.config)
        layout.addStretch()
        actions = QHBoxLayout()
        self.test = button("板上试响 8 秒", lambda: self.control("test"), primary=True)
        actions.addWidget(self.test)
        actions.addWidget(button("串口联调", self.open_diagnostics))
        actions.addStretch()
        layout.addLayout(actions)
        return surface

    def fade_in(self, widget):
        effect = RiseEffect(0, widget)
        widget.setGraphicsEffect(effect)
        transition = QPropertyAnimation(effect, b"progress", widget, duration=650)
        transition.setStartValue(0.0)
        transition.setEndValue(1.0)
        easing = QEasingCurve(QEasingCurve.Type.BezierSpline)
        easing.addCubicBezierSegment(QPointF(.2, .8), QPointF(.2, 1), QPointF(1, 1))
        transition.setEasingCurve(easing)
        transition.finished.connect(lambda: widget.setGraphicsEffect(None))
        transition.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)

    def report(self, message):
        self.diagnostics.append(message)
        self.statusBar().showMessage(message, 12000)

    def core_ready(self):
        self.report("Rust 核心已启动。")
        self.courses.load()
        self.scan_ports(auto=True)

    def core_stopped(self):
        self.connecting = False
        self.set_board(None, self.weather, {})
        self.diagnostics.set_recording(None, False)
        self.status.setText("● Rust 核心已停止")
        self.report("Rust 核心已停止，请重新打开上位机。")

    def check_usb(self):
        if (self.backend.available and not self.demo and not self.manual_disconnect and not self.board
                and not self.connecting and not self.firmware_dialog):
            self.scan_ports(auto=True)

    def scan_ports(self, _checked=False, *, auto=False):
        def listed(ok, result):
            if not ok:
                self.report(str(result))
                result = []
            previous = self.port_box.currentData()
            self.port_box.clear()
            for port in result:
                self.port_box.addItem(port["label"], port["name"])
            wanted = self.auto_port or previous
            if wanted and self.port_box.findData(wanted) == -1:
                self.port_box.addItem(wanted, wanted)
            if wanted:
                self.port_box.setCurrentIndex(self.port_box.findData(wanted))
            elif self.port_box.count() == 0:
                self.port_box.addItem("未发现串口", None)
            self.update_connection()
            if auto and self.demo:
                self.start_demo()
            elif auto and not self.board:
                known = [port["name"] for port in result
                         if port["preferred"] or port["name"] == self.auto_port]
                if known:
                    if self.port_box.currentData() not in known:
                        self.port_box.setCurrentIndex(self.port_box.findData(known[0]))
                    self.toggle_connection()
        self.backend.call("ports", listed)

    def start_demo(self):
        if not self.connecting and not self.board:
            self.connecting = True
            self.update_connection()
            self.backend.call("connect", self.connected, port="DEMO", demo=True)

    def toggle_connection(self):
        if self.connecting or self.courses.writing or self.day_writing or self.firmware_dialog:
            return
        if self.board:
            self.manual_disconnect = True
            self.connecting = True
            self.update_connection()
            self.backend.call("disconnect", self.connected)
        elif (port := self.port_box.currentData()):
            self.manual_disconnect = False
            self.connecting = True
            self.update_connection()
            self.backend.call("connect", self.connected, port=port)

    def connected(self, ok, result):
        self.connecting = False
        self.update_connection()
        if ok:
            if self.board:
                name = "模拟板卡" if self.board["simulated"] else self.board["port"]
                self.report(f"{name} 已连接 · 固件 {self.board['info'].get('FW', '—')}")
            else:
                self.report("已释放串口。")
        else:
            self.report(str(result))

    def update_connection(self, *_):
        ready = self.backend.available
        connected = self.board is not None
        self.connect_button.setText("请稍候…" if self.connecting else "断开连接" if connected else "连接设备")
        self.connect_button.setEnabled(ready and not self.connecting and not self.day_writing
                                       and self.firmware_dialog is None
                                       and bool(connected or self.port_box.currentData()))
        self.firmware.set_device(self.board, self.firmware_available())
        self.port_box.setVisible(not connected)
        self.scan.setVisible(not connected)
        self.scan.setEnabled(ready and not self.connecting)
        self.port_box.setEnabled(ready and not self.connecting)
        self.demo_button.setEnabled(ready and not self.connecting and not connected)
        self.demo_button.setVisible(not connected)
        if self.connecting:
            self.status.setText("● 正在连接")
            self.link_hint.setText("正在读取板卡信息。")
        elif connected:
            simulated = self.board["simulated"]
            self.status.setText("● 模拟数据" if simulated else "● 设备在线")
            self.link_title.setText("模拟设备" if simulated else f"USB 连接 · {self.board['port']}")
            self.link_hint.setText("当前数据来自模拟器。" if simulated else
                                   f"ClockLink 固件 {self.board['info'].get('FW', '—')} · 串口 115200 8N1")
        else:
            self.status.setText("● 未连接")
            self.link_title.setText("USB 连接")
            self.link_hint.setText("插好 USB 数据线后，选择设备。")

    def core_event(self, name, data):
        if name == "state":
            self.today.set_date(data.get("today") or day_in_beijing())
            self.set_board(data["board"], data["weather"], data.get("clock_sync"))
            board = data["board"]
            self.diagnostics.set_recording(data.get("diagnostics"), bool(board and board["info"].get("TRACE") == "1"))
        elif name == "upload":
            self.courses.upload_progress(data)
        elif name == "firmware" and self.firmware_dialog:
            dialog = self.firmware_dialog
            if data["phase"] == "write":
                dialog.setRange(0, data["total"])
                dialog.setValue(data["done"])
            else:
                dialog.setRange(0, 0)
                dialog.setLabelText("等待设备安装并重连…" if data["phase"] == "restart" else
                                    "串口尚未回应，可重新插拔 Type‑C 后继续等待确认。")
        elif name == "day_upload" and self.day_writing:
            percent = data["done"] * 100 // max(1, data["total"])
            self.today.note.setText(f"正在写入并回读 · {percent}%")

    def set_board(self, state, weather, clock_status):
        self.board, self.weather = state, weather
        self.header_clock.setText(state["time"] if state and (state["rtc_ok"] or state["manual"]) else "--:--:--")
        self.update_connection()
        self.clock.set_state(state)
        self.clock.set_clock(clock_status)
        self.today.set_status(state, self.day_writing or self.courses.writing)
        self.faces.set_state(state, weather)
        self.alarms.set_state(state)
        self.temperature.set_state(state, weather)
        self.weather_settings.set_state(state, weather)
        self.courses.set_board(state)
        self.course_review.setVisible(self.courses.has_changes())
        self.diagnostics.send.setEnabled(bool(state))
        capable = bool(state and state["info"].get("CTL") == "1")
        self.flash.setEnabled(capable)
        self.format.setEnabled(capable)
        self.test.setEnabled(capable and not state["ring"])
        self.led_button.setEnabled(bool(state))
        self.update_sound(state)
        if state:
            self.board_port.setText("模拟板卡" if state["simulated"] else state["port"])
            self.led_state.setText("当前亮" if state["led_output"] else "当前灭")
            self.led_button.setChecked(state["led"])
            self.led_button.setText("开启" if state["led"] else "关闭")
            select_value(self.flash, state["flash"])
            select_value(self.format, state["format"])
            note = {0: "设置正在保存。", 1: "设置已回读。", 2: "板卡正在重试保存设置。"}
            self.config.setText(note.get(state["storage"], "板卡已连接。"))
        else:
            self.board_port.setText("USB CDC")
            self.led_state.setText("等待回读")
            self.config.setText("连接设备后读取设置")

    def toggle_led(self):
        if self.board:
            self.control("led", value=not self.board["led"])

    def open_courses(self):
        if not self.day_writing:
            self.course_popup.present()

    def open_course_help(self):
        if not self.courses.writing:
            self.courses.source.setCurrentIndex(self.courses.source.findData("ysu"))
        self.open_courses()

    def open_diagnostics(self):
        self.diagnostics_popup.present()

    def firmware_available(self):
        return bool(self.backend.available and self.board and not self.board["simulated"] and
                    self.board["info"].get("IAP") == "1" and not (self.courses.writing or
                    self.day_writing or self.connecting or self.firmware_dialog))

    def start_firmware(self, path, name, package=None):
        if not self.firmware_available():
            return
        port = self.board["port"]
        version = self.board["info"].get("FW", "—")
        prompt = f"安装 {name}？\n当前固件 {version} · {port}\n升级时请保持 USB 数据线连接。"
        answer = QMessageBox.question(self, "固件升级", prompt,
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer != QMessageBox.StandardButton.Yes or not self.firmware_available() or self.board["port"] != port:
            return

        temporary = None
        if package is not None:
            temporary = QTemporaryDir()
            if not temporary.isValid():
                QMessageBox.warning(self, "固件升级", "无法创建临时固件目录。")
                return
            path = Path(temporary.filePath("ClockLink.clkfw"))
            try:
                path.write_bytes(package)
            except OSError:
                QMessageBox.warning(self, "固件升级", "无法暂存固件数据。")
                return

        dialog = QProgressDialog("正在传输固件…", "", 0, 0, self)
        dialog.setWindowTitle("ClockLink 固件升级")
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        dialog.setCancelButton(None)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        dialog.setMinimumDuration(0)
        self.firmware_dialog = dialog
        self.update_connection()
        dialog.show()

        def finished(ok, result):
            if temporary is not None:
                temporary.remove()
            self.firmware_dialog = None
            dialog.hide()
            dialog.deleteLater()
            self.update_connection()
            text = f"固件升级完成 · {result['version']}" if ok else str(result)
            self.report(text)
            if ok:
                QMessageBox.information(self, "固件升级", text)
            else:
                QMessageBox.warning(self, "固件升级", text)

        self.backend.call("firmware_update", finished, path=str(path))

    def control(self, setting, **args):
        if not self.board or self.courses.writing or self.day_writing or self.firmware_dialog:
            return
        self.backend.call("control", lambda _ok, result: self.report(str(result)), setting=setting, **args)

    def offline_date(self):
        if not self.board:
            self.today.set_date(day_in_beijing())

    def write_today(self):
        if not self.today.write.isEnabled() or self.day_writing or self.courses.writing:
            return
        if self.courses.supports_term():
            self.open_courses()
            return
        self.day_writing = True
        self.update_connection()
        self.today.set_status(self.board, True)
        self.backend.call("upload_day", self.day_written, date=self.today.date,
                          frames=b"".join(self.today.frames).hex())

    def day_written(self, ok, result):
        self.day_writing = False
        self.update_connection()
        self.today.set_status(self.board, False)
        if ok:
            self.backend.call("control", self.reveal_today, setting="face", value=3)
        else:
            self.report(str(result))

    def reveal_today(self, ok, result):
        self.report("今日课表已写入并回读，OLED 已切到课表页。" if ok else f"课表已保存。切换页面失败 · {result}")

    def closeEvent(self, event: QCloseEvent):
        if self.firmware_dialog:
            event.ignore()
            return
        if self.courses.writing or self.day_writing:
            self.statusBar().showMessage("课表正在写入，请等板卡回读完成。", 3000)
            event.ignore()
            return
        self.course_popup.reject()
        self.diagnostics_popup.reject()
        self.backend.close()
        super().closeEvent(event)
