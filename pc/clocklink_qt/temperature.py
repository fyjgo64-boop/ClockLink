import csv
import datetime as dt
import time
from collections import deque

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QWidget

from .artwork import Glass
from .dashboard_parts import box, rule
from .geometry import ROW_RADIUS, continuous_rect
from .style import button, label


class Plot(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumHeight(164)
        self.setAccessibleName("室内温度曲线")
        self.range = 120
        self.points = []
        self.tick = 0

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        painter.setPen(QPen(QColor("#2a3546"), 1))
        painter.setBrush(QColor("#0a111d"))
        painter.drawPath(continuous_rect(area, ROW_RADIUS - .5))
        painter.setPen(QColor("#95a3b8"))
        if not self.points:
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, "收到温度数据后开始绘制")
            return
        chart = area.adjusted(49, 14, -13, -26)
        values = [value for _, _, value in self.points]
        low = min(values) - .25
        high = max(values) + .25
        for step in range(5):
            y = chart.top() + chart.height() * step / 4
            painter.setPen(QColor("#77899f"))
            painter.drawText(QPointF(10, y + 4), f"{high - (high - low) * step / 4:.1f}")
            painter.setPen(QPen(QColor("#223248"), 1, Qt.PenStyle.DashLine))
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        painter.setPen(QColor("#77899f"))
        for index in range(5):
            x = chart.left() + chart.width() * index / 4
            painter.drawText(QPointF(x - 14, chart.bottom() + 18),
                             "现在" if index == 4 else f"−{self.range * (4 - index) // 4}s")

        points = [
            QPointF(chart.right() - (self.tick - tick) / self.range * chart.width(),
                    chart.bottom() - (value - low) / (high - low) * chart.height())
            for tick, _, value in self.points
        ]
        curve = QPainterPath(points[0])
        for p1, p2 in zip(points, points[1:]):
            center = (p1.x() + p2.x()) / 2
            curve.cubicTo(QPointF(center, p1.y()), QPointF(center, p2.y()), p2)
        shade = QPainterPath(curve)
        shade.lineTo(points[-1].x(), chart.bottom())
        shade.lineTo(points[0].x(), chart.bottom())
        shade.closeSubpath()
        fade = QLinearGradient(chart.topLeft(), chart.bottomLeft())
        fade.setColorAt(0, QColor(143, 227, 240, 61))
        fade.setColorAt(1, QColor(111, 141, 255, 0))
        painter.fillPath(shade, fade)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#8fe3f0"), 2))
        painter.drawPath(curve)
        painter.setBrush(QColor("#c0f5fb"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(points[-1], 3.2, 3.2)


class TemperatureCard(Glass):
    def __init__(self, motion, backend, report):
        super().__init__(motion, "card", 6.2)
        self.backend = backend
        self.report = report
        self.history = deque(maxlen=1200)
        self.last = None
        self.port = None
        self.state = None
        self.weather_pending = False
        layout = box(self)
        head = QHBoxLayout()
        head.addWidget(label("室内温度", "heading"))
        head.addStretch()
        self.ranges = {}
        self.plot = Plot()
        for seconds in (30, 60, 120):
            toggle = button(f"{seconds} 秒", lambda _=False, interval=seconds: self.set_range(interval), role="quiet")
            toggle.setCheckable(True)
            self.ranges[seconds] = toggle
            head.addWidget(toggle)
        layout.addLayout(head)
        values = QHBoxLayout()
        self.temperature = label("--.- °C", "temp")
        values.addWidget(self.temperature)
        values.addStretch()
        self.bounds = label("最低 —  ·  最高 —", "muted")
        values.addWidget(self.bounds)
        layout.addLayout(values)
        layout.addWidget(self.plot, 1)
        footer = QHBoxLayout()
        self.note = label("最近 120 秒", "muted")
        footer.addWidget(self.note)
        footer.addStretch()
        self.export_button = button("导出 CSV", self.export, role="quiet")
        footer.addWidget(self.export_button)
        layout.addLayout(footer)
        layout.addWidget(rule())
        weather = QHBoxLayout()
        self.outdoor = label("室外 秦皇岛 · 等待更新", "accent")
        weather.addWidget(self.outdoor, 1)
        self.update_weather = button("刷新", self.refresh_weather, role="quiet")
        weather.addWidget(self.update_weather)
        layout.addLayout(weather)
        self.set_range(120)

    def set_range(self, seconds):
        self.plot.range = seconds
        for value, toggle in self.ranges.items():
            toggle.setChecked(value == seconds)
        self.render()

    def render(self):
        self.plot.tick = time.monotonic()
        self.plot.points = [point for point in self.history if self.plot.tick - point[0] <= self.plot.range]
        values = [point[2] for point in self.plot.points]
        self.bounds.setText(f"最低 {min(values):.1f}  ·  最高 {max(values):.1f}" if values else "最低 —  ·  最高 —")
        self.note.setText(f"最近 {self.plot.range} 秒")
        self.export_button.setEnabled(bool(self.history))
        self.plot.update()

    def set_state(self, state, weather):
        self.state = state
        port = state["port"] if state else None
        if self.port != port:
            self.port = port
            self.history.clear()
            self.last = None
        value = state["temperature"] if state else None
        if value is not None:
            stamp = f"{state['date']} {state['time']}"
            self.temperature.setText(f"{value:.1f} °C")
            if stamp != self.last:
                self.history.append((time.monotonic(), stamp, value))
                self.last = stamp
        else:
            self.temperature.setText("--.- °C")
        self.render()
        self.update_weather.setEnabled(self.backend.available and not self.weather_pending)
        if self.weather_pending:
            self.outdoor.setText("室外 秦皇岛 · 正在更新")
        elif weather:
            aqi = f" · AQI {weather['aqi']}" if weather.get("aqi") is not None else ""
            stamp = dt.datetime.fromtimestamp(weather["fetched_at"], tz=dt.timezone(dt.timedelta(hours=8)))
            self.outdoor.setText(f"室外 秦皇岛 · {weather['temp_c']} °C · 湿度 {weather['humidity']}%{aqi}")
            self.outdoor.setToolTip(f"上次获取 {stamp:%m-%d %H:%M}")
        else:
            self.outdoor.setText("室外 秦皇岛 · 等待更新")

    def refresh_weather(self):
        self.weather_pending = True
        self.update_weather.setEnabled(False)
        self.outdoor.setText("室外 秦皇岛 · 正在更新")
        self.backend.call("weather", self.weather_done)

    def weather_done(self, ok, result):
        self.weather_pending = False
        self.update_weather.setEnabled(self.backend.available)
        if ok and self.state and self.state["info"].get("WX") == "1":
            self.backend.call("sync_weather", self.sync_done)
        elif ok:
            self.report("秦皇岛天气已更新。")
        else:
            self.report(str(result))

    def sync_done(self, ok, result):
        self.report("天气已更新并同步到板卡。" if ok else str(result))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出温度曲线", "clocklink.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(("设备时间", "温度 (°C)"))
                writer.writerows((stamp, f"{value:.1f}") for _, stamp, value in self.history)
        except OSError as error:
            self.report(f"保存 CSV 失败 · {error}")
        else:
            self.report("温度记录已导出。")
