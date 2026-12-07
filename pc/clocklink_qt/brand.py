"""ClockLink's vector logo, shared by the toolbar and the shipped icons."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from .geometry import continuous_rect


def paint_mark(painter, bounds):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    edge = min(bounds.width(), bounds.height())
    painter.translate(bounds.center() - QPointF(edge / 2, edge / 2))
    painter.scale(edge / 64, edge / 64)

    outer = continuous_rect(QRectF(2, 2, 60, 60), 18)
    base = QLinearGradient(4, 4, 58, 61)
    base.setColorAt(0, QColor("#254c70"))
    base.setColorAt(.55, QColor("#132c49"))
    base.setColorAt(1, QColor("#0a1629"))
    painter.fillPath(outer, QBrush(base))
    painter.strokePath(outer, QPen(QColor("#4d7699"), 1.5))

    spectrum = QLinearGradient(49, 14, 12, 52)
    spectrum.setColorAt(0, QColor("#d2fbff"))
    spectrum.setColorAt(.58, QColor("#78e1f6"))
    spectrum.setColorAt(1, QColor("#788dff"))
    rim = QPainterPath()
    wheel = QRectF(13, 13, 38, 38)
    rim.arcMoveTo(wheel, 13)
    rim.arcTo(wheel, 13, -312)
    painter.strokePath(rim, QPen(QBrush(spectrum), 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))

    hands = QPainterPath(QPointF(32, 21))
    hands.lineTo(32, 32)
    hands.lineTo(40, 37)
    painter.strokePath(hands, QPen(QColor("#eefaff"), 3.6, Qt.PenStyle.SolidLine,
                                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#c0f6ff"))
    painter.drawEllipse(QPointF(48, 17), 3.2, 3.2)
    painter.restore()


def mark_image(size):
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    paint_mark(painter, QRectF(image.rect()))
    painter.end()
    return image


def app_icon():
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(QPixmap.fromImage(mark_image(size)))
    return icon


class BrandMark(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedSize(34, 34)

    def paintEvent(self, _event):
        painter = QPainter(self)
        paint_mark(painter, QRectF(self.rect()))
