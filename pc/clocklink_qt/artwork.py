import math
import random
import time

from PySide6.QtCore import QObject, Property, QPointF, QRectF, QTimer, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient
from PySide6.QtWidgets import QGraphicsEffect, QWidget

from .oled import system_animation_enabled
from .geometry import CARD_RADIUS, PANEL_RADIUS, continuous_rect

ICE = QColor("#8fe3f0")
TICKS = QColor("#426575")


class Motion(QObject):
    frame = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.enabled = system_animation_enabled()
        self.started = time.monotonic()
        self.timer = QTimer(self, interval=40)
        self.timer.timeout.connect(self.frame.emit)
        if self.enabled:
            self.timer.start()

    def seconds(self):
        return time.monotonic() - self.started if self.enabled else 0


class RiseEffect(QGraphicsEffect):
    def __init__(self, distance, parent=None):
        super().__init__(parent)
        self.distance = distance
        self._progress = 0.0

    @Property(float)
    def progress(self):
        return self._progress

    @progress.setter
    def progress(self, value):
        self._progress = value
        self.update()

    def draw(self, painter):
        painter.save()
        painter.setOpacity(painter.opacity() * self._progress)
        painter.translate(0, self.distance * (1 - self._progress))
        self.drawSource(painter)
        painter.restore()

    def boundingRectFor(self, rect):
        return rect.adjusted(0, 0, 0, self.distance)


def stars(count, seed):
    rng = random.Random(seed)
    return tuple((rng.random(), rng.random(), rng.uniform(.32, 1.38), rng.random()) for _ in range(count))


def glow(painter, rect, horizontal, vertical, size, hex_color, opacity):
    center = QPointF(rect.left() + rect.width() * horizontal, rect.top() + rect.height() * vertical)
    gradient = QRadialGradient(center, max(rect.width(), rect.height()) * size)
    tint = QColor(hex_color)
    tint.setAlphaF(opacity)
    gradient.setColorAt(0, tint)
    tint.setAlpha(0)
    gradient.setColorAt(1, tint)
    painter.fillRect(rect, gradient)


def dust(painter, rect, points, seconds, strength):
    painter.setPen(Qt.PenStyle.NoPen)
    for x, y, radius, offset in points:
        alpha = (.24 + .19 * math.sin(seconds * .72 + offset * 11)) * strength
        painter.setBrush(QColor.fromRgbF(.62, .78, .99, alpha))
        px = (x + seconds * (.0005 + offset * .00048)) % 1
        py = (y + seconds * .00068) % 1
        painter.drawEllipse(QPointF(rect.x() + px * rect.width(), rect.y() + py * rect.height()), radius, radius)


class Sky(QWidget):
    def __init__(self, motion, parent=None):
        super().__init__(parent)
        self.motion = motion
        self.points = stars(154, 1217)
        motion.frame.connect(self.update)

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect())
        t = self.motion.seconds()
        background = QLinearGradient(0, 0, 0, rect.height())
        background.setColorAt(0, "#070b14")
        background.setColorAt(.46, "#070d18")
        background.setColorAt(1, "#04070c")
        painter.fillRect(rect, background)
        drift = .032 * math.sin(t / 9)
        glow(painter, rect, .11 + drift, .17, .44, "#6f8dff", .24)
        glow(painter, rect, .9, -.12 + drift, .45, "#8fe3f0", .14)
        glow(painter, rect, .92, .80, .38, "#435da7", .16)
        dust(painter, rect, self.points, t, .86)


class Glass(QWidget):
    def __init__(self, motion, surface="card", phase=0, parent=None):
        super().__init__(parent)
        self.motion = motion
        self.surface = surface
        self.phase = phase
        self.points = stars(58, 2014) if surface == "clock" else ()
        self.ring_level = 0.0
        self.ring_on = False
        self.ring_animation = QVariantAnimation(self, duration=200)
        self.ring_animation.valueChanged.connect(self._ring_level)
        motion.frame.connect(self._frame)

    def _ring_level(self, value):
        self.ring_level = value
        self.update()

    def _frame(self):
        if self.isVisible() and not self.visibleRegion().isEmpty():
            self.update()

    def set_ringing(self, active):
        if active == self.ring_on:
            return
        self.ring_on = active
        level = float(active)
        if self.motion.enabled:
            self.ring_animation.stop()
            self.ring_animation.setStartValue(self.ring_level)
            self.ring_animation.setEndValue(level)
            self.ring_animation.start()
        else:
            self._ring_level(level)

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        radius = CARD_RADIUS if self.surface != "link" else PANEL_RADIUS
        shape = continuous_rect(rect, radius - .5)
        painter.setClipPath(shape)

        light = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if self.surface == "clock":
            light.setColorAt(0, "#0e1a2c")
            light.setColorAt(.54, "#101e35")
            light.setColorAt(1, "#172846")
        else:
            light.setColorAt(0, "#131d2d")
            light.setColorAt(1, "#0d1420")
        painter.fillRect(rect, light)
        t = self.motion.seconds() + self.phase
        if self.surface == "clock":
            glow(painter, rect, .91, .06, .85, "#6f8dff", .23)
            glow(painter, rect, .09, .96, .80, "#8fe3f0", .13)
            dust(painter, rect, self.points, t, .8)
        elif self.ring_level > 0:
            glow(painter, rect, .9, .02, .85, "#e07854", .26 * self.ring_level)
            painter.fillRect(rect, QColor.fromRgbF(.2, .08, .04, .23 * self.ring_level))

        if self.motion.enabled and self.surface in ("card", "clock", "alarm"):
            phase = (t % 8.5) / 8.5
            travel = .5 - .5 * math.cos(2 * math.pi * phase)
            center = rect.width() * (-.38 + travel * 1.76)
            sheen = QLinearGradient(center - rect.width() * .34, 0, center + rect.width() * .28, rect.height() * .46)
            sheen.setColorAt(0, QColor(143, 227, 240, 0))
            sheen.setColorAt(.52, QColor(143, 227, 240, 14))
            sheen.setColorAt(.59, QColor(111, 141, 255, 12))
            sheen.setColorAt(1, QColor(111, 141, 255, 0))
            painter.fillRect(rect, sheen)
            if self.surface != "clock":
                x = (t % 8) / 8 * (rect.width() * 1.36) - rect.width() * .33
                edge = QLinearGradient(x, 0, x + rect.width() * .33, 0)
                edge.setColorAt(0, QColor(143, 227, 240, 0))
                edge.setColorAt(.48, QColor(143, 227, 240, 150))
                edge.setColorAt(1, QColor(111, 141, 255, 0))
                painter.fillRect(QRectF(x, 0, rect.width() * .33, 1.4), edge)

        painter.setClipping(False)
        if self.ring_level:
            level = self.ring_level
            border = QColor(int(44 + 110 * level), int(54 + 28 * level), int(72 + 4 * level))
        elif self.surface in ("clock", "dialog"):
            border = QColor("#35556a")
        else:
            border = QColor("#2a3546")
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 1))
        painter.drawPath(shape)


class AnalogDial(QWidget):
    def __init__(self, motion, parent=None, size=176):
        super().__init__(parent)
        self.motion = motion
        self.base = None
        self.last = time.monotonic()
        self.quartz = False
        self.setFixedSize(size, size)
        self.setAccessibleName("三针时钟预览")
        motion.frame.connect(self._frame)

    def _frame(self):
        if self.isVisible():
            self.update()

    def set_time(self, total, quartz):
        if total != self.base:
            self.base = total
            self.last = time.monotonic()
        self.quartz = quartz
        self.update()

    @staticmethod
    def at(length, angle):
        return QPointF(math.sin(angle) * length, -math.cos(angle) * length)

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = min(self.width(), self.height()) / 2 - 1
        painter.translate(self.width() / 2, self.height() / 2)
        case = QRadialGradient(QPointF(-r * .3, -r * .4), r * 1.35)
        case.setColorAt(0, "#121e31")
        case.setColorAt(1, "#050a12")
        painter.setPen(QPen(QColor("#31556b"), 1))
        painter.setBrush(case)
        painter.drawEllipse(QPointF(), r, r)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor("#223b50"), 1))
        painter.drawEllipse(QPointF(), r * .80, r * .80)
        for tick in range(60):
            rad = math.tau * tick / 60
            major = tick % 5 == 0
            painter.setPen(QPen(QColor("#ccecf4") if major else TICKS, 2 if major else 1))
            painter.drawLine(self.at(r * (.8 if major else .84), rad), self.at(r * .92, rad))
        total = self.base or 0
        if self.base is not None and self.motion.enabled and not self.quartz:
            total += min(1.0, time.monotonic() - self.last)
        for length, width, color, cycle in (
            (.48, 3.1, QColor("#f2f7fb"), 43200),
            (.68, 2.0, QColor("#c4d4e2"), 3600),
            (.77, 1.1, ICE, 60),
        ):
            painter.setPen(QPen(color, width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(), self.at(r * length, math.tau * (total % cycle) / cycle))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ICE)
        painter.drawEllipse(QPointF(), 3.4, 3.4)
