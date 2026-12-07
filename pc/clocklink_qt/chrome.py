import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QKeySequence, QPainter, QPen, QShortcut
from PySide6.QtWidgets import QAbstractButton, QMainWindow

from .geometry import CONTROL_RADIUS, continuous_rect


WINDOWS = sys.platform == "win32"
if WINDOWS:
    user32 = ctypes.WinDLL("user32")
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT)
    user32.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.IsZoomed.argtypes = (wintypes.HWND,)
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.MonitorFromWindow.restype = wintypes.HANDLE

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                    ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

    user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(MonitorInfo))

    WM_SIZE, WM_NCCALCSIZE, WM_NCHITTEST = 0x0005, 0x0083, 0x0084
    HTCAPTION, HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT = 2, 10, 11, 12, 13, 14
    HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 15, 16, 17
    WS_CAPTION, WS_THICKFRAME = 0x00C00000, 0x00040000
    WS_SYSMENU, WS_MINIMIZEBOX, WS_MAXIMIZEBOX = 0x00080000, 0x00020000, 0x00010000
    SW_MAXIMIZE, SW_RESTORE = 3, 9


class WindowControl(QAbstractButton):
    captions = {"min": "最小化", "max": "最大化", "restore": "还原窗口", "close": "关闭窗口",
                "full": "全屏（F11）", "unfull": "退出全屏（Esc）"}

    def __init__(self, symbol, action):
        super().__init__()
        self.setFixedSize(36, 32)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(action)
        self.set_symbol(symbol)

    def set_symbol(self, symbol):
        self.symbol = symbol
        self.setAccessibleName(self.captions[symbol])
        self.setToolTip(self.captions[symbol])
        self.update()

    def sizeHint(self):
        return self.minimumSize()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        surface = continuous_rect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), CONTROL_RADIUS - .5)
        if self.isDown() or self.underMouse():
            color = "#a43b49" if self.symbol == "close" else "#20354c"
            painter.fillPath(surface, QColor(color))
        if self.hasFocus():
            painter.strokePath(surface, QPen(QColor("#8fe3f0"), 1))
        painter.translate(self.width() / 2, self.height() / 2)
        painter.setPen(QPen(QColor("#d7e8fa" if self.isEnabled() else "#64758a"), 1.15, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap))
        if self.symbol == "min":
            painter.drawLine(-5, 3, 5, 3)
        elif self.symbol == "max":
            painter.drawRect(QRectF(-5, -5, 10, 10))
        elif self.symbol == "restore":
            painter.drawLine(-2, -5, 5, -5)
            painter.drawLine(5, -5, 5, 2)
            painter.drawRect(QRectF(-5, -2, 7, 7))
        elif self.symbol in ("full", "unfull"):
            outer, inner = (5, 2) if self.symbol == "full" else (2, 5)
            for dx, dy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
                painter.drawLine(outer * dx, outer * dy, inner * dx, outer * dy)
                painter.drawLine(outer * dx, outer * dy, outer * dx, inner * dy)
        else:
            painter.drawLine(-4, -4, 4, 4)
            painter.drawLine(-4, 4, 4, -4)


class ChromeWindow(QMainWindow):
    """A single client toolbar with Windows' native caption and resize behavior."""

    def __init__(self):
        flags = Qt.WindowType.Window
        if WINDOWS:
            flags |= (Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowSystemMenuHint
                      | Qt.WindowType.WindowMinMaxButtonsHint)
        super().__init__(None, flags)
        self.chrome_bar = None
        self.max_button = None
        self.full_button = None
        self._framed_window = 0
        self._resume_maximized = False
        QShortcut(QKeySequence("F11"), self, self.toggle_fullscreen)
        self._escape_fullscreen = QShortcut(QKeySequence("Esc"), self, self.toggle_fullscreen)
        self._escape_fullscreen.setEnabled(False)

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_frame()

    def _apply_frame(self):
        if not WINDOWS or self.isFullScreen():
            return
        handle = int(self.winId())
        if self._framed_window == handle:
            return
        self._framed_window = handle
        style = user32.GetWindowLongW(handle, -16)
        style = (style & ~WS_CAPTION) | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX
        user32.SetWindowLongW(handle, -16, style)
        # Apply the new nonclient metrics in place, without a show/hide cycle.
        user32.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0037)

    def toggle_maximized(self):
        if WINDOWS:
            handle = int(self.winId())
            user32.ShowWindow(handle, SW_RESTORE if user32.IsZoomed(handle) else SW_MAXIMIZE)
        elif self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
            self._apply_frame()
            if self._resume_maximized:
                if WINDOWS:
                    user32.ShowWindow(int(self.winId()), SW_MAXIMIZE)
                else:
                    self.showMaximized()
        else:
            self._resume_maximized = self.isMaximized()
            if WINDOWS:
                self._resume_maximized = bool(user32.IsZoomed(int(self.winId())))
            self._framed_window = 0
            self.showFullScreen()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._update_controls()

    def _update_controls(self):
        if not getattr(self, "full_button", None):
            return
        fullscreen = self.isFullScreen()
        self.full_button.set_symbol("unfull" if fullscreen else "full")
        self._escape_fullscreen.setEnabled(fullscreen)
        if self.max_button:
            self.max_button.setEnabled(not fullscreen)
            maximized = bool(user32.IsZoomed(int(self.winId()))) if WINDOWS else self.isMaximized()
            self.max_button.set_symbol("restore" if maximized else "max")

    def _in_caption(self, point):
        child = self.childAt(point)
        while child and child is not self.chrome_bar:
            if isinstance(child, QAbstractButton):
                return False
            child = child.parentWidget()
        return self.chrome_bar is not None and child is self.chrome_bar

    def nativeEvent(self, event_type, message):
        if WINDOWS and bytes(event_type) == b"windows_generic_MSG":
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_SIZE and getattr(self, "full_button", None):
                QTimer.singleShot(0, self._update_controls)
            if msg.message == WM_NCCALCSIZE and msg.wParam:
                # The first rectangle in NCCALCSIZE_PARAMS is the new client rect.
                if not self.isFullScreen() and user32.IsZoomed(msg.hWnd):
                    window_rect = wintypes.RECT.from_address(msg.lParam)
                    monitor = user32.MonitorFromWindow(msg.hWnd, 2)
                    info = MonitorInfo(ctypes.sizeof(MonitorInfo))
                    if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                        window_rect.left, window_rect.top = info.work.left, info.work.top
                        window_rect.right, window_rect.bottom = info.work.right, info.work.bottom
                return True, 0
            if msg.message == WM_NCHITTEST and getattr(self, "chrome_bar", None) is not None:
                point = wintypes.POINT(ctypes.c_short(msg.lParam & 0xffff).value,
                                       ctypes.c_short((msg.lParam >> 16) & 0xffff).value)
                user32.ScreenToClient(msg.hWnd, ctypes.byref(point))
                scale = self.devicePixelRatioF()
                client = QPoint(round(point.x / scale), round(point.y / scale))
                if self.isFullScreen():
                    return super().nativeEvent(event_type, message)
                if not user32.IsZoomed(msg.hWnd):
                    edge = max(5, round(6 * scale))
                    rect = wintypes.RECT()
                    if user32.GetClientRect(msg.hWnd, ctypes.byref(rect)):
                        left, right = point.x < edge, point.x >= rect.right - edge
                        top, bottom = point.y < edge, point.y >= rect.bottom - edge
                        if top:
                            return True, HTTOPLEFT if left else HTTOPRIGHT if right else HTTOP
                        if bottom:
                            return True, HTBOTTOMLEFT if left else HTBOTTOMRIGHT if right else HTBOTTOM
                        if left or right:
                            return True, HTLEFT if left else HTRIGHT
                if self._in_caption(client):
                    return True, HTCAPTION
        return super().nativeEvent(event_type, message)
