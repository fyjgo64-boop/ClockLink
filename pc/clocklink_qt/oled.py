import ctypes
import datetime as dt
import json
import sys
from pathlib import Path

from PySide6.QtCore import QRect, Qt, QElapsedTimer, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQml import QJSEngine, QJSValue
from PySide6.QtWidgets import QWidget

ART = Path(__file__).resolve().parent.parent / "clocklink" / "panel"
WIDTH, HEIGHT = 128, 64
INDEX = tuple(bytes((byte >> bit) & 1 for byte in range(256)) for bit in range(8))
UNLIT = QColor("#050d12")
LIT = QColor("#9df5dd")


def page_image(frame):
    rows = (frame[page:page + WIDTH].translate(table)
            for page in range(0, len(frame), WIDTH) for table in INDEX)
    image = QImage(b"".join(rows), WIDTH, HEIGHT, WIDTH, QImage.Format.Format_Indexed8)
    image.setColorTable([UNLIT.rgb(), LIT.rgb()])
    return image.copy()


def system_animation_enabled():
    if sys.platform != "win32":
        return True
    enabled = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


class OledDisplay(QWidget):
    failure = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(256, 128)
        self.setAccessibleName("板卡 OLED 动态预览")
        self._engine = QJSEngine(self)
        self._engine.evaluate("var globalThis = this;")
        for name in ("oled-art.js", "oled-fonts.js", "oled-cn.js", "oled-preview.js"):
            self._evaluate((ART / name).read_text(encoding="utf-8"), name)
        self._render = self._evaluate("""
            (function() {
                let renderer;
                return function(sample, now, animate) {
                    if (!sample) { renderer = null; return ""; }
                    renderer = renderer || new ClockLinkOled.Renderer();
                    const value = JSON.parse(sample);
                    const {face, weekdayIndex, hour24, minute, format, alarms, english} = value;
                    const words = english ? ClockLinkCn.english : ClockLinkCn.words;
                    value.weekday = [words.monday, words.tuesday, words.wednesday, words.thursday,
                        words.friday, words.saturday, words.sunday][weekdayIndex] || "---";
                    value.suffix = format === 12 ? (hour24 < 12 ? words.am : words.pm) : words.h24;
                    const nowMinute = hour24 * 60 + minute;
                    const delay = a => (a.hour * 60 + a.minute - nowMinute + 1440) % 1440;
                    value.alarm = alarms.reduce((first, alarm) =>
                        alarm.enabled && (!first || delay(alarm) < delay(first)) ? alarm : first, null);
                    const {frame, active} = renderer.draw(face, value, now, animate, value.direction);
                    return (active ? "1" : "0") + Array.from(frame)
                        .map(byte => byte.toString(16).padStart(2, "0")).join("");
                };
            })()
        """, "qt-oled")
        self._clock = QElapsedTimer()
        self._clock.start()
        self._payload = ""
        self._image = QImage()
        self._example = QImage()
        self._animate = system_animation_enabled()
        self._frame = QTimer(self)
        self._frame.setTimerType(Qt.TimerType.PreciseTimer)
        self._frame.setInterval(25)
        self._frame.timeout.connect(self._draw)

    def _evaluate(self, source, filename):
        result = self._engine.evaluate(source, filename)
        if result.isError():
            raise RuntimeError(f"{filename}:{result.property('lineNumber').toInt()} · {result.toString()}")
        return result

    def show_example(self, face, dial, today=()):
        if face == 3:
            self._example = page_image(today[0]) if today else QImage()
        else:
            asset = f"oled-dial-{dial}.png" if face == 0 and dial else f"oled-{face}.png"
            self._example = QImage(str(ART / asset))
        self.set_state(None, None)

    def set_state(self, state, weather, direction=1, today=()):
        if not state:
            self._frame.stop()
            self._payload = ""
            self._image = QImage()
            self._render.call([QJSValue("")])
            self.update()
            return
        hour, minute, second = 0, 0, 0
        try:
            sample = dt.datetime.fromisoformat(f"{state['date']}T{state['time']}")
            hour, minute, second = sample.hour, sample.minute, sample.second
            weekday = sample.weekday()
            valid = state["rtc_ok"] or state["manual"]
        except ValueError:
            weekday = -1
            valid = False
        ringing = None
        if state["ring"] == 3 and state.get("ring_time"):
            ringing = dict(zip(("hour", "minute"), state["ring_time"]))
            ringing["remaining"] = state["remaining"]
        temperature = state.get("temperature")
        if weather:
            age = dt.datetime.now(dt.timezone.utc).timestamp() - weather.get("fetched_at", 0)
            if age >= 1800:
                weather = {**weather, "kind": 0, "temp_c": None, "humidity": None, "aqi": None}
        value = {
            "face": state["face"],
            "direction": direction,
            "hour": hour if state["format"] == 24 else hour % 12 or 12,
            "hour24": hour,
            "minute": minute,
            "second": second,
            "date": state["date"],
            "weekdayIndex": weekday,
            "valid": valid,
            "indoor": f"{temperature:.1f}" if temperature is not None else "--.-",
            "alarms": state["alarms"],
            "weather": weather,
            "courseRing": ringing,
            "selected": state["selected"],
            "forecastDay": state["forecast_day"],
            "idleScroll": 0 if state["ring"] else int(state["info"].get("SCROLL", 0)),
            "screenProtection": state["info"].get("SCROLL") == "3",
            "autoSeconds": state["auto_seconds"],
            "format": state["format"],
            "font": state["font"],
            "dial": state["dial"],
            "english": state["english"],
        }
        if state["face"] == 3 and not state["manual"] and state["rtc_ok"]:
            value["todayFrames"] = today
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if encoded != self._payload:
            self._payload = encoded
            self._draw()

    def _draw(self):
        args = [QJSValue(self._payload), QJSValue(float(self._clock.elapsed())), QJSValue(self._animate)]
        result = self._render.call(args)
        if result.isError():
            self._frame.stop()
            self.failure.emit(f"OLED 预览 · {result.toString()}")
            return
        data = result.toString()
        if len(data) != 1 + WIDTH * HEIGHT // 4:
            return
        active = data[0] == "1"
        if active and not self._frame.isActive():
            self._frame.start()
        elif not active:
            self._frame.stop()
        self._image = page_image(bytes.fromhex(data[1:]))
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#070e18"))
        frame = self._image if not self._image.isNull() else self._example
        if frame.isNull():
            painter.setPen(QColor("#6a8b96"))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "连接板卡后显示 OLED")
            return
        scale = max(1, min(self.width() // WIDTH, self.height() // HEIGHT))
        w, h = WIDTH * scale, HEIGHT * scale
        target = QRect((self.width() - w) // 2, (self.height() - h) // 2, w, h)
        painter.drawImage(target, frame)
