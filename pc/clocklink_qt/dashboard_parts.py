import datetime as dt
import math
import struct
import sys
from threading import Thread

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSignalBlocker, Qt, QTime, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QGraphicsOpacityEffect, QHBoxLayout,
    QProgressBar, QTimeEdit, QVBoxLayout, QWidget,
)

from clocklink.alarm_tones import TONE_NAMES
from clocklink.font_catalog import FONT_NAMES

from .artwork import AnalogDial, Glass, RiseEffect
from .clock_sync import sync_text
from .oled import OledDisplay
from .style import SurfaceFrame, WorkbenchCombo, button, label

DIAL_NAMES = ("经典翻页", "信息窗", "三针石英")
FACE_NAMES = ("主时钟", "天气", "闹钟列表", "今日课表")


def box(widget, inside=22, spacing=11):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(inside, inside, inside, inside)
    layout.setSpacing(spacing)
    return layout


def frame(object_name):
    widget = SurfaceFrame(objectName=object_name)
    return widget


def rule():
    widget = frame("rule")
    widget.setFixedHeight(1)
    return widget


def picker(names, values, action, accessible):
    combo = WorkbenchCombo()
    combo.setAccessibleName(accessible)
    for name, value in zip(names, values):
        combo.addItem(name, value)
    combo.activated.connect(lambda index: action(combo.itemData(index)))
    return combo


def select_value(combo, value, limit=None):
    with QSignalBlocker(combo):
        index = combo.findData(value)
        if index != -1:
            combo.setCurrentIndex(index)
    if limit is not None:
        for index in range(combo.count()):
            combo.model().item(index).setEnabled(index < limit)


class ClockCard(Glass):
    def __init__(self, motion):
        super().__init__(motion, "clock")
        self.setMinimumHeight(236)
        self.mode = -1
        self._digit_size = 0
        self._stamp = ""
        self.columns = QHBoxLayout(self)
        self.columns.setContentsMargins(24, 16, 24, 16)
        self.columns.setSpacing(12)
        self.body = QWidget()
        body = box(self.body, 0, 11)
        body.addStretch()
        top = QHBoxLayout()
        top.addWidget(label("设备时间", "heading"))
        self.rtc = label("等待数据", "muted")
        top.addWidget(self.rtc)
        top.addStretch()
        body.addLayout(top)
        digits = QHBoxLayout()
        digits.setSpacing(0)
        self.hour_min = label("--:--:")
        digits.addWidget(self.hour_min)
        self.seconds = label("--")
        digits.addWidget(self.seconds)
        digits.addStretch()
        digits.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(digits)
        self.date = label("等待板卡回传", "date")
        body.addWidget(self.date)
        self.sync = label("连接板卡后自动校时", "accent")
        self.sync.setObjectName("syncStatus")
        self.sync.setWordWrap(True)
        body.addSpacing(6)
        body.addWidget(self.sync)
        self.sync_detail = label("", "muted")
        self.sync_detail.hide()
        body.addWidget(self.sync_detail)
        body.addStretch()
        self.dial = AnalogDial(motion, size=134)
        self.modules = QWidget()
        modules = box(self.modules, 0, 7)
        self.module_room = self._module(modules, "室内")
        self.module_alarm = self._module(modules, "下个闹钟")
        self.modules.setFixedWidth(134)
        self._fade = QGraphicsOpacityEffect(self.seconds)
        self._fade.setOpacity(1.0)
        self.seconds.setGraphicsEffect(self._fade)
        self._tick = QPropertyAnimation(self._fade, b"opacity", self, duration=150)
        self._tick.setStartValue(.56)
        self._tick.setEndValue(1.0)
        self._tick.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._set_mode(0)

    def _module(self, layout, name):
        card = frame("module")
        column = box(card, 9, 4)
        title = label(name, "muted")
        value = label("—")
        for widget in (title, value):
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            column.addWidget(widget)
        layout.addWidget(card)
        return value

    def _set_mode(self, mode):
        if self.mode == mode:
            return
        self.mode = mode
        for widget in (self.body, self.dial, self.modules):
            self.columns.removeWidget(widget)
        self.dial.setVisible(mode != 1)
        self.modules.setVisible(mode == 1)
        if mode == 2:
            self.columns.addWidget(self.dial, 0, Qt.AlignmentFlag.AlignVCenter)
        self.columns.addWidget(self.body, 1)
        if mode == 0:
            self.columns.addWidget(self.dial, 0, Qt.AlignmentFlag.AlignVCenter)
        elif mode == 1:
            self.columns.addWidget(self.modules, 0, Qt.AlignmentFlag.AlignVCenter)
        self._fit_clock(self.width())
        if self.isVisible() and self.motion.enabled:
            effect = RiseEffect(5, self.body)
            self.body.setGraphicsEffect(effect)
            animation = QPropertyAnimation(effect, b"progress", effect, duration=260)
            animation.setStartValue(.72)
            animation.setEndValue(1.0)
            animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            animation.finished.connect(lambda: self.body.setGraphicsEffect(None))
            animation.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_clock(event.size().width())

    def _fit_clock(self, width):
        scale = 1 + max(0, min(width - 670, 320)) / 800
        extent = round(134 * scale)
        self.dial.setFixedSize(extent, extent)
        self.modules.setFixedWidth(extent)
        size = round((68, 62, 57)[self.mode] * scale)
        if size != self._digit_size:
            self._digit_size = size
            for widget, color in ((self.hour_min, "#f4f8fb"), (self.seconds, "#8fe3f0")):
                widget.setStyleSheet(f'color: {color}; font-family: "Bahnschrift", "Segoe UI"; font-size: {size}px; font-weight: 300;')

    def set_clock(self, status):
        title, detail = sync_text(status)
        self.sync.setText(title)
        self.sync.setToolTip(detail)
        source = (status or {}).get("source") or {}
        check = (status or {}).get("check") or {}
        if source and check:
            rtc = check["rtc"].split()[-1]
            self.sync_detail.setText(f"{source['server']}    ·    RTC 回读 {rtc}")
            self.sync_detail.show()
        else:
            self.sync_detail.hide()

    def set_state(self, state):
        self._set_mode(state.get("dial", 0) if state else 0)
        valid = state and (state["rtc_ok"] or state["manual"])
        time = state["time"] if valid else "--:--:--"
        self.rtc.setText("临时时间" if valid and state["manual"] else "RTC 时间" if valid else "等待数据")
        if time != self._stamp:
            if self._stamp not in ("", "--:--:--") and valid and self.motion.enabled:
                self._tick.stop()
                self._tick.start()
            self._stamp = time
            self.hour_min.setText(time[:6])
            self.seconds.setText(time[-2:])
            self.hour_min.setAccessibleName(time)
        if not valid:
            self.date.setText("等待板卡回传" if not state else "RTC 等待自动校时")
            self.dial.set_time(None, False)
            return
        try:
            stamp = dt.date.fromisoformat(state["date"])
            day = "一二三四五六日"[stamp.weekday()]
            self.date.setText(f"{stamp}    星期{day}")
            hour, minute, second = map(int, time.split(":"))
            minute_of_day = hour * 60 + minute
            self.dial.set_time(minute_of_day * 60 + second, self.mode == 2)
            enabled = [alarm for alarm in state["alarms"] if alarm["enabled"]]
            upcoming = min(enabled, key=lambda a: (a["hour"] * 60 + a["minute"] - minute_of_day) % 1440) if enabled else None
            temperature = state["temperature"]
            self.module_room.setText("—" if temperature is None else f"{temperature:.1f} °C")
            self.module_alarm.setText(f"{upcoming['hour']:02}:{upcoming['minute']:02}" if upcoming else "关闭")
        except (TypeError, ValueError):
            self.date.setText("等待 RTC 回读")


class AlarmCard(Glass):
    def __init__(self, motion, control, courses, parent=None):
        super().__init__(motion, "alarm", 2.1, parent)
        self.control = control
        self.current = []
        self.last_ring = 0
        self.rows = []
        layout = box(self, 19, 6)
        head = QHBoxLayout()
        head.addWidget(label("闹钟 · 5 组", "heading"))
        head.addStretch()
        self.ring = label("等待数据", "chip")
        self.ring.setObjectName("ringState")
        head.addWidget(self.ring)
        layout.addLayout(head)
        for index in range(5):
            item = SurfaceFrame()
            item.setProperty("role", "alarmRow")
            item.setMinimumHeight(40)
            row = QHBoxLayout(item)
            row.setContentsMargins(11, 3, 6, 3)
            idx = label(str(index + 1), "muted")
            idx.setFixedWidth(23)
            row.addWidget(idx)
            at = label("--:--", "alarmTime")
            row.addWidget(at, 1)
            toggle = button("—", lambda _=False, i=index: self.toggle(i), role="quiet")
            toggle.setAccessibleName(f"切换每日闹钟 {index + 1}")
            edit = button("改", lambda _=False, i=index: self.edit(i), role="quiet")
            edit.setAccessibleName(f"修改每日闹钟 {index + 1}")
            for widget in (toggle, edit):
                widget.setFixedWidth(38)
                row.addWidget(widget)
            self.rows.append((item, at, toggle, edit))
            layout.addWidget(item)
        self.remaining = label("", "accent")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(7)
        layout.addWidget(self.remaining)
        layout.addWidget(self.bar)
        self.remaining.hide()
        self.bar.hide()
        tone = QHBoxLayout()
        tone.addWidget(label("闹钟铃声"))
        tone.addStretch()
        self.tones = picker(TONE_NAMES, range(len(TONE_NAMES)), lambda value: control("tone", value=value), "闹钟铃声")
        self.tones.setMinimumWidth(150)
        tone.addWidget(self.tones)
        layout.addLayout(tone)
        layout.addWidget(rule())
        row = QHBoxLayout()
        self.audio = QCheckBox("电脑提示音")
        row.addWidget(self.audio)
        row.addStretch()
        row.addWidget(button("电脑试听", self.play_tone, role="quiet"))
        self.stop = button("停止响铃", lambda: control("stop"), role="quiet")
        row.addWidget(self.stop)
        layout.addLayout(row)
        layout.addWidget(rule())
        actions = QHBoxLayout()
        self.courses = button("课表闹钟", courses)
        actions.addWidget(self.courses)
        actions.addStretch()
        self.summary = label("导入课表", "muted")
        actions.addWidget(self.summary)
        layout.addLayout(actions)
        self.set_state(None)
        self._playing = False
        self._chime_timer = QTimer(self, interval=1300)
        self._chime_timer.timeout.connect(self.play_tone)
        self.audio.toggled.connect(self._update_audio)

    def _update_audio(self, _=None):
        if self.audio.isChecked() and self.last_ring:
            self.play_tone()
            self._chime_timer.start()
        else:
            self._chime_timer.stop()

    def play_tone(self):
        if self._playing:
            return
        voices = (
            ((4000, 200), (0, 200)), ((2637, 130), (0, 60), (1976, 160)),
            ((2093, 120), (0, 40), (2637, 140), (0, 40), (3136, 210)),
        )
        tones = voices[self.tones.currentData() or 0]
        if sys.platform != "win32":
            from PySide6.QtWidgets import QApplication
            QApplication.beep()
            return
        self._playing = True

        def play():
            import winsound
            try:
                rate = 22050
                frames = bytearray()
                for frequency, milliseconds in tones:
                    samples = rate * milliseconds // 1000
                    for i in range(samples):
                        envelope = min(1.0, i / 110, (samples - i) / 160)
                        signal = math.sin(math.tau * frequency * i / rate) if frequency else 0
                        frames.extend(struct.pack("<h", int(3200 * signal * envelope)))
                headers = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + len(frames), b"WAVE", b"fmt ",
                    16, 1, 1, rate, rate * 2, 2, 16, b"data", len(frames))
                winsound.PlaySound(headers + frames, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
            except RuntimeError:
                pass
            finally:
                self._playing = False
        Thread(target=play, daemon=True).start()

    def toggle(self, index):
        alarm = self.current[index]
        self.control("alarm_enabled", index=index + 1, enabled=not alarm["enabled"])

    def edit(self, index):
        setting = self.current[index]
        dialog = QDialog(self.window())
        dialog.setWindowTitle(f"设置每日闹钟 {index + 1}")
        layout = box(dialog, 18)
        layout.addWidget(label("闹钟时间"))
        time = QTimeEdit(QTime(setting["hour"], setting["minute"]))
        time.setDisplayFormat("HH:mm")
        layout.addWidget(time)
        save = button("保存并开启", dialog.accept, primary=True)
        layout.addWidget(save, 0, Qt.AlignmentFlag.AlignRight)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.control("alarm", index=index + 1, value=time.time().toString("HH:mm"), enabled=True)
        dialog.deleteLater()

    def set_state(self, state):
        self.current = state["alarms"] if state else []
        ready = bool(state and state["info"].get("CTL") == "1")
        for index, (item, at, toggle, edit) in enumerate(self.rows):
            alarm = self.current[index] if ready else None
            enabled = bool(alarm and alarm["enabled"])
            at.setText(f"{alarm['hour']:02}:{alarm['minute']:02}" if alarm else "--:--")
            toggle.setText("开" if enabled else "关" if alarm else "—")
            toggle.setEnabled(ready)
            edit.setEnabled(ready)
            if item.property("on") != enabled:
                item.setProperty("on", enabled)
                item.style().unpolish(item)
                item.style().polish(item)
        ringing = state["ring"] if state else 0
        names = {1: "每日闹钟响铃", 2: "板上试响", 3: "课表闹钟响铃"}
        self.ring.setText(names.get(ringing, "等待数据" if not state else "板卡待机"))
        self.stop.setEnabled(ready and bool(ringing))
        self.set_ringing(bool(ringing))
        self.bar.setVisible(bool(ringing))
        self.remaining.setVisible(bool(ringing))
        if ringing:
            self.bar.setRange(0, 8 if ringing == 2 else 60)
            self.bar.setValue(state["remaining"])
            self.remaining.setText(f"板卡回传 · 剩余 {state['remaining']} 秒")
        if ringing != self.last_ring:
            self.last_ring = ringing
            self._update_audio()
        count = state.get("schedule_count") if state else None
        self.summary.setText("正在响铃" if ringing == 3 else "导入课表" if count is None else f"板载 {count} 条")
        tone_count = int(state["info"].get("TONES", 0)) if state else len(TONE_NAMES)
        self.tones.setEnabled(bool(tone_count))
        if state:
            select_value(self.tones, state["tone"], tone_count)


class FaceCard(Glass):
    def __init__(self, motion, control, report):
        super().__init__(motion, "card", 4.3)
        self.control = control
        self.off_face = 0
        self.off_dial = 0
        self.last_face = 0
        self.state = None
        self.weather = None
        self.live = True
        self.direction = 1
        self.today = ()
        self.today_hex = ()
        self.available_faces = 4
        layout = box(self, 19, 9)
        top = QHBoxLayout()
        top.addWidget(label("OLED 表盘", "heading"))
        top.addStretch()
        self.status = label("", "chip")
        top.addWidget(self.status)
        self.source = button("示例帧", self.toggle_source, role="quiet")
        top.addWidget(self.source)
        layout.addLayout(top)
        content = QHBoxLayout()
        content.setSpacing(15)
        viewer = frame("bezel")
        bar = QHBoxLayout(viewer)
        bar.setContentsMargins(7, 7, 7, 7)
        previous = button("‹", lambda: self.step(-1), role="arrow")
        previous.setAccessibleName("上一个 OLED 页面")
        bar.addWidget(previous)
        self.oled = OledDisplay()
        self.oled.setObjectName("oledPreview")
        self.oled.failure.connect(report)
        bar.addWidget(self.oled, 1)
        following = button("›", lambda: self.step(1), role="arrow")
        following.setAccessibleName("下一个 OLED 页面")
        bar.addWidget(following)
        content.addWidget(viewer, 5)
        options = QVBoxLayout()
        options.setSpacing(9)
        pages = QHBoxLayout()
        self.tiles = []
        for idx, title in enumerate(FACE_NAMES):
            thumb = button(title, lambda _=False, index=idx: self.choose_page(index), role="tile")
            thumb.setAccessibleName(title)
            thumb.setFixedHeight(39)
            thumb.setCheckable(True)
            pages.addWidget(thumb, 1)
            self.tiles.append(thumb)
        options.addLayout(pages)
        options.addWidget(rule())
        self.dial = picker(DIAL_NAMES, range(3), self.choose_dial, "主表盘样式")
        self.auto = picker(("关闭", "每 5 秒", "每 10 秒", "每 20 秒"),
                           (0, 5, 10, 20), lambda value: control("auto", value=value), "自动轮播")
        self.auto.setToolTip("主时钟 → 天气 → 今日课表")
        self.font = picker(FONT_NAMES, range(len(FONT_NAMES)), self.choose_font, "OLED 字体")
        controls = QHBoxLayout()
        for name, widget in (("主表盘", self.dial), ("OLED 字体", self.font), ("自动轮播", self.auto)):
            field = QVBoxLayout()
            field.setSpacing(4)
            field.addWidget(label(name, "muted"))
            field.addWidget(widget)
            controls.addLayout(field, 1)
        options.addLayout(controls)
        self.caption = label("", "muted")
        options.addWidget(self.caption)
        options.addStretch()
        content.addLayout(options, 8)
        layout.addLayout(content, 1)
        self.set_state(None, None)

    def step(self, direction):
        self.choose_page((self.last_face + direction) % self.available_faces, direction)

    def set_timetable(self, frames):
        self.today = tuple(frames)
        self.today_hex = tuple(frame.hex() for frame in frames)
        if self.last_face == 3:
            self.set_state(self.state, self.weather)

    def choose_page(self, index, direction=None):
        if index >= self.available_faces:
            return
        if index == self.last_face:
            self.tiles[index].setChecked(True)
            return
        self.direction = direction or (-1 if (index + 1) % self.available_faces == self.last_face else 1)
        if self.state:
            self.live = True
            self.control("face", value=index)
        else:
            self.off_face = index
            self.set_state(None, self.weather)

    def choose_dial(self, index):
        self.live = True
        if self.state:
            self.control("dial", value=index)
        else:
            self.off_dial = index
            self.off_face = 0
            self.set_state(None, self.weather)

    def choose_font(self, index):
        self.live = True
        self.control("font", value=index)

    def toggle_source(self):
        self.live = not self.live
        self.set_state(self.state, self.weather)

    def set_state(self, state, weather):
        self.state, self.weather = state, weather
        self.available_faces = 4 if not state or state["info"].get("DAY") == "1" else 3
        face = state["face"] if state else self.off_face
        if face >= self.available_faces:
            face = 0
        dial = state["dial"] if state else self.off_dial
        self.auto.setEnabled(bool(state and state["info"].get("FACE") == "1"))
        self.source.setEnabled(bool(state))
        self.font.setEnabled(bool(state and state["info"].get("FONTS")))
        self.dial.setEnabled(not state or bool(state["info"].get("DIALS")))
        select_value(self.dial, dial)
        if state:
            select_value(self.auto, state["auto_seconds"])
            select_value(self.font, state["font"], int(state["info"].get("FONTS", 0)))
        for idx, tile in enumerate(self.tiles):
            tile.setChecked(face == idx)
            tile.setEnabled(idx < self.available_faces)
        current = DIAL_NAMES[dial] if face == 0 else FACE_NAMES[face]
        if state and state["ring"] == 3 and self.live:
            current = "课表闹钟"
        self.status.setText(current)
        self.source.setText("示例帧" if self.live else "实时预览")
        if face == 3:
            period = state["auto_seconds"] if state and state["auto_seconds"] else 6
            self.caption.setText(f"本机今日课表预览 · 每 {period} 秒翻页")
        else:
            self.caption.setText("板卡当前画面" if state and self.live else "示例画面")
        if state and self.live:
            if face != self.last_face:
                self.direction = -1 if (face + 1) % self.available_faces == self.last_face else 1
            self.oled.set_state(state, weather, self.direction, self.today_hex)
        else:
            self.oled.show_example(face, dial, self.today)
        self.last_face = face

