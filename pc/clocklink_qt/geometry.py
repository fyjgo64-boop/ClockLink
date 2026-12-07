from PySide6.QtCore import QPointF
from PySide6.QtGui import QPainterPath


CARD_RADIUS = 24
PANEL_RADIUS = 16
ROW_RADIUS = 12
CONTROL_RADIUS = 10


def continuous_rect(rect, radius):
    """Join straight edges to mirrored cubic segments with continuous curvature."""
    r = min(radius, rect.width() / 2, rect.height() / 2)
    path = QPainterPath()
    if r <= 0:
        path.addRect(rect)
        return path

    path.moveTo(rect.left() + r, rect.top())
    for corner, tangent_in, tangent_out in (
        (rect.topRight(), QPointF(1, 0), QPointF(0, 1)),
        (rect.bottomRight(), QPointF(0, 1), QPointF(-1, 0)),
        (rect.bottomLeft(), QPointF(-1, 0), QPointF(0, -1)),
        (rect.topLeft(), QPointF(0, -1), QPointF(1, 0)),
    ):
        def point(u, v):
            return corner - tangent_in * (u * r) + tangent_out * (v * r)

        path.lineTo(point(1, 0))
        # The first two controls lie on the edge. Reflection at the midpoint
        # makes the curvature agree where the two cubics meet.
        path.cubicTo(point(.72, 0), point(.42, 0), point(.21, .21))
        path.cubicTo(point(0, .42), point(0, .72), point(0, 1))
    path.closeSubpath()
    return path
