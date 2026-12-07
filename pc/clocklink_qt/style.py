from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QLabel, QPushButton

from .geometry import CONTROL_RADIUS, PANEL_RADIUS, ROW_RADIUS, continuous_rect


def paint_outline(painter, rectangle, radius, fill, stroke):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = continuous_rect(QRectF(rectangle).adjusted(.5, .5, -.5, -.5), radius - .5)
    painter.fillPath(path, QBrush(QColor(fill) if isinstance(fill, str) else fill))
    painter.strokePath(path, QPen(QColor(stroke), 1))


class SurfaceFrame(QFrame):
    def paintEvent(self, event):
        if self.objectName() == "bezel":
            fill, stroke, radius = "#060f1a", "#304654", PANEL_RADIUS
        elif self.objectName() == "module":
            fill, stroke, radius = "#13263a", "#345167", ROW_RADIUS
        elif self.property("role") == "alarmRow":
            fill, stroke, radius = "#182538", "#418a7d" if self.property("on") else "#263549", ROW_RADIUS
        else:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        paint_outline(painter, self.rect(), radius, fill, stroke)


class Badge(QLabel):
    def paintEvent(self, event):
        painter = QPainter(self)
        if self.property("role") == "logo":
            paint_outline(painter, self.rect(), ROW_RADIUS, "#13293c", "#375d74")
        else:
            paint_outline(painter, self.rect(), CONTROL_RADIUS, "#0d1724", "#293a4c")
        painter.end()
        super().paintEvent(event)


class WorkbenchButton(QPushButton):
    def paintEvent(self, _):
        role = self.property("role")
        active = self.isChecked()
        hovered = self.underMouse()
        enabled = self.isEnabled()
        fill, stroke, text_color = "#172638", "#314157", "#e8f0ff"
        if not enabled:
            fill, stroke, text_color = "#121b29", "#233041", "#728197"
        elif role == "primary":
            fill = QLinearGradient(0, 0, self.width(), self.height())
            fill.setColorAt(0, QColor("#d9fbff" if hovered else "#b4f0fb"))
            fill.setColorAt(1, QColor("#91baff" if hovered else "#759dff"))
            stroke, text_color = "#a6d5ed", "#071422"
        elif active or self.isDown():
            fill, stroke, text_color = "#173744", "#4c8794", "#d7f8ff"
        elif hovered:
            fill, stroke = "#20374d", "#426078"
        elif role in ("quiet", "nav", "arrow"):
            fill, stroke, text_color = "transparent", "transparent", "#aebed2"
        if self.hasFocus() and enabled:
            stroke = "#8fe3f0"
        painter = QPainter(self)
        paint_outline(painter, self.rect(), CONTROL_RADIUS, fill, stroke)
        painter.setPen(QColor(text_color))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())


class WorkbenchCombo(QComboBox):
    def paintEvent(self, _):
        painter = QPainter(self)
        enabled = self.isEnabled()
        color = "#e8f0ff" if enabled else "#78869b"
        stroke = "#8fe3f0" if self.hasFocus() else "#314157"
        paint_outline(painter, self.rect(), CONTROL_RADIUS, "#111e2d", stroke)
        text_area = self.rect().adjusted(10, 0, -25, 0)
        painter.setPen(QColor(color))
        text = self.fontMetrics().elidedText(self.currentText(), Qt.TextElideMode.ElideRight, text_area.width())
        painter.drawText(text_area, Qt.AlignmentFlag.AlignVCenter, text)
        x, y = self.width() - 13, self.height() / 2
        arrow = QPainterPath(QPointF(x - 3, y - 1.5))
        arrow.lineTo(x, y + 1.5)
        arrow.lineTo(x + 3, y - 1.5)
        painter.strokePath(arrow, QPen(QColor(color), 1.2))


def label(text="", role=""):
    widget = Badge(text) if role in ("logo", "chip") else QLabel(text)
    if role:
        widget.setProperty("role", role)
    return widget


def button(text, on_click, *, primary=False, role=""):
    widget = WorkbenchButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if primary or role:
        widget.setProperty("role", "primary" if primary else role)
    widget.clicked.connect(on_click)
    return widget


def apply_style(app: QApplication):
    app.setStyle("Fusion")
    palette = app.palette()
    for role, color in (
        (QPalette.ColorRole.Window, "#0f1724"),
        (QPalette.ColorRole.WindowText, "#f3ede0"),
        (QPalette.ColorRole.Base, "#0f1724"),
        (QPalette.ColorRole.AlternateBase, "#151e2c"),
        (QPalette.ColorRole.Text, "#f3ede0"),
        (QPalette.ColorRole.Button, "#162333"),
        (QPalette.ColorRole.ButtonText, "#f3ede0"),
        (QPalette.ColorRole.Highlight, "#244963"),
        (QPalette.ColorRole.HighlightedText, "#e6fcff"),
        (QPalette.ColorRole.PlaceholderText, "#95a3b8"),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet("""
        QWidget { font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 13px; }
        QMainWindow { background: #070c15; }
        QFrame#topBar { background: #0b121e; border-bottom: 1px solid #242d3a; }
        QFrame#rule { background: #283443; }
        QLabel[role="brand"] { color: #eff5ff; font-size: 22px; font-weight: 750; }
        QLabel[role="logo"] { color: #8fe3f0; font-size: 23px; }
        QLabel[role="heading"] { color: #eef4ff; font-size: 18px; font-weight: 700; }
        QLabel[role="headerClock"] { color: #9de6f2; font-family: "Bahnschrift"; font-size: 18px; }
        QLabel[role="muted"] { color: #95a3b8; }
        QLabel[role="accent"] { color: #8fe3f0; font-weight: 650; }
        QLabel[role="chip"] { color: #b4c2d5; padding: 4px 10px; }
        QLabel[role="ring"] { color: #ffc19d; font-weight: 650; }
        QLabel[role="temp"] { font-family: "Bahnschrift", "Segoe UI"; font-size: 44px; font-weight: 300; color: #e4f9ff; }
        QLabel[role="date"] { color: #b3c9dd; }
        QFrame[role="alarmRow"][on="true"] QLabel[role="alarmTime"] { color: #6ee7b7; }
        QLabel[role="alarmTime"] { font-family: "Bahnschrift", "Segoe UI"; font-size: 17px; font-weight: 500; }
        QPushButton, QComboBox, QSpinBox, QTimeEdit, QLineEdit {
            background: #101925; color: #f3ede0; border: 1px solid #2c394b;
            padding: 7px 11px; min-height: 18px;
        }
        QPushButton { background: transparent; border: none; font-weight: 600; }
        QPushButton[role="primary"] { font-weight: 750; }
        QPushButton[role="quiet"], QPushButton[role="nav"] { padding: 6px 10px; }
        QPushButton[role="arrow"] { padding: 0 5px; font-size: 22px; min-width: 24px; min-height: 28px; }
        QPushButton[role="tile"] { padding: 7px 11px; }
        QComboBox:disabled {
            color: #59677a; background: #111924; border-color: #202b3a;
        }
        QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QTimeEdit:focus {
            border-color: #8fe3f0;
        }
        QScrollBar:vertical { background: #0b121c; width: 10px; margin: 0; }
        QScrollBar::handle:vertical { background: #34445c; min-height: 27px; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        QTextEdit, QPlainTextEdit, QTableWidget, QListWidget {
            background: #0f1724; border: 1px solid #2b3748;
            selection-background-color: #153344;
        }
        QTableWidget { alternate-background-color: #131d2d; gridline-color: #26333f; }
        QTableWidget::item { padding: 3px 8px; }
        QListWidget::item { border-bottom: 1px solid #263345; }
        QHeaderView::section { background: #172434; color: #bbc9dc; border: none; padding: 7px 8px; }
        QProgressBar { background: #243244; border: none; border-radius: 3px; }
        QProgressBar::chunk {
            background: qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #6f8dff,stop:1 #8fe3f0);
            border-radius: 3px;
        }
        QStatusBar { color: #95a3b8; background: #0a111a; }
        QToolTip { background: #152235; color: #f0f8fc; border: 1px solid #526e8a; }
    """)
