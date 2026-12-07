from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QParallelAnimationGroup, QPropertyAnimation, Qt
from PySide6.QtWidgets import QDialog, QGraphicsBlurEffect, QHBoxLayout, QVBoxLayout, QWidget

from .artwork import Glass
from .dashboard_parts import box
from .style import button, label


class WorkbenchDialog(QDialog):
    def __init__(self, title, content, owner, motion, width=580, can_close=lambda: True):
        super().__init__(owner, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setWindowTitle(title)
        self.setAccessibleName(title)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.motion = motion
        self.can_close = can_close
        self.owner = owner
        self.scrim = None
        self.animation = None
        wrap = QVBoxLayout(self)
        wrap.setContentsMargins(0, 0, 0, 0)
        surface = Glass(motion, "dialog")
        wrap.addWidget(surface)
        layout = box(surface, 22, 8)
        head = QHBoxLayout()
        head.addWidget(label(title, "heading"))
        head.addStretch()
        head.addWidget(button("关闭", self.reject, role="quiet"))
        layout.addLayout(head)
        layout.addWidget(content)
        self.setFixedWidth(width)
        self.finished.connect(self.remove_scrim)

    def present(self):
        if self.isVisible():
            self.raise_()
            self.activateWindow()
            return
        background = self.owner.centralWidget()
        blur = QGraphicsBlurEffect(background)
        blur.setBlurRadius(7)
        background.setGraphicsEffect(blur)
        self.scrim = QWidget(background)
        self.scrim.setStyleSheet("background: rgba(2,5,10,150);")
        self.scrim.setGeometry(background.rect())
        self.scrim.show()
        self.scrim.raise_()
        self.adjustSize()
        central = self.owner.rect().center()
        end = self.owner.mapToGlobal(central) - self.rect().center()
        if not self.motion.enabled:
            self.setWindowOpacity(1)
            self.move(end)
            self.open()
            return
        start = end + QPoint(0, 12)
        self.move(start)
        self.setWindowOpacity(0)
        self.open()
        self.animation = QParallelAnimationGroup(self)
        for property_name, begin, finish in ((b"pos", start, end), (b"windowOpacity", 0.0, 1.0)):
            effect = QPropertyAnimation(self, property_name, self.animation, duration=340)
            effect.setStartValue(begin)
            effect.setEndValue(finish)
            easing = QEasingCurve(QEasingCurve.Type.BezierSpline)
            easing.addCubicBezierSegment(QPointF(.2, .8), QPointF(.2, 1), QPointF(1, 1))
            effect.setEasingCurve(easing)
            self.animation.addAnimation(effect)
        self.animation.start()

    def remove_scrim(self, *_):
        if self.animation:
            self.animation.stop()
            self.animation.deleteLater()
            self.animation = None
        if self.scrim:
            self.scrim.hide()
            self.scrim.deleteLater()
            self.scrim = None
        self.owner.centralWidget().setGraphicsEffect(None)

    def reject(self):
        if self.can_close():
            super().reject()

    def closeEvent(self, event):
        if self.can_close():
            super().closeEvent(event)
        else:
            event.ignore()
