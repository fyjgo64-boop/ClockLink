from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QButtonGroup, QHBoxLayout, QStackedWidget, QWidget

from .artwork import Glass
from .courses_page import YSU_CAMPUS, YSU_PORTAL, YSU_WEBVPN
from .dashboard_parts import box, rule
from .geometry import CONTROL_RADIUS, continuous_rect
from .resources import extension_directory
from .style import button, label


EDGE_SETTINGS = "edge://extensions"
EDGE_GUIDE = "https://learn.microsoft.com/zh-cn/microsoft-edge/extensions/getting-started/extension-sideloading"
ASSETS = Path(__file__).resolve().parent / "help_assets"


class AnnotatedShot(QWidget):
    def __init__(self, name, description, marks):
        super().__init__()
        self.capture = QPixmap(str(ASSETS / name))
        self.marks = marks
        self.setAccessibleName(description)
        self.setMinimumSize(260, 125)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        border = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        surface = continuous_rect(border, CONTROL_RADIUS)
        painter.fillPath(surface, QColor("#0a111b"))
        painter.strokePath(surface, QPen(QColor("#314357"), 1))
        if self.capture.isNull():
            return
        target = self.capture.size().scaled(self.size() - QSize(22, 18), Qt.AspectRatioMode.KeepAspectRatio)
        area = QRectF(0, 0, target.width(), target.height())
        area.moveCenter(border.center())
        painter.drawPixmap(area, self.capture, QRectF(self.capture.rect()))
        scale = area.width() / self.capture.width()
        painter.setFont(QFont("Segoe UI", 9, QFont.Weight.Bold))
        for number, x, y, width, height in self.marks:
            mark = QRectF(area.x() + x * scale, area.y() + y * scale, width * scale, height * scale)
            outline = continuous_rect(mark.adjusted(-2, -2, 2, 2), 5)
            painter.strokePath(outline, QPen(QColor("#063047"), 4))
            painter.strokePath(outline, QPen(QColor("#92ecfc"), 2))
            tag = QRectF(mark.left() - 14, mark.top() - 11, 22, 22)
            painter.setPen(QPen(QColor("#bcf3ff"), 1.25))
            painter.setBrush(QColor("#08738e"))
            painter.drawEllipse(tag)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, str(number))


class HelpPage(QWidget):
    def __init__(self, motion, open_course, open_extension, report):
        super().__init__()
        self.report = report
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(13)
        index = Glass(motion, "dialog")
        index.setFixedWidth(174)
        sidebar = box(index, 15, 9)
        sidebar.addWidget(label("帮助", "heading"))
        sidebar.addWidget(label("燕大课表导入", "muted"))
        sidebar.addWidget(rule())
        group = QButtonGroup(self)
        self.steps = QStackedWidget()
        chapters = (
            ("安装 Edge 扩展", "在 Edge 中加载扩展", (
                "复制扩展管理地址，粘贴到 Edge 地址栏。页面左侧打开「开发人员模式」，窄窗口先点左上角菜单。",
                "点击「加载解压缩的扩展」，在文件夹选择框里选中随发布版提供的「Edge扩展」文件夹。",
            ), "edge.png", "Edge 扩展管理页，标出开发人员模式和加载解压缩的扩展",
                ((1, 24, 234, 240, 41), (2, 826, 77, 147, 31)), (
                    ("复制扩展管理地址", lambda: self.copy(EDGE_SETTINGS, "已复制扩展管理地址。")),
                    ("复制扩展目录", self.copy_extension),
                    ("打开扩展目录", open_extension),
                    ("微软帮助", lambda: self.open_link(EDGE_GUIDE)),
                ), "文件夹中应直接包含 manifest.json。"),
            ("从教务复制", "读取个人、班级或教室课表", (
                "登录燕大本科教务。在「我的课表」查看个人课表，或在「全校课表查询」里选好学期和班级或教室。",
                "点击 Edge 的拼图图标「扩展」。如果没看到拼图，从右上角「…」进入「扩展」。打开「ClockLink 燕大课表」，点击「读取课表」。",
                "核对结果里的班级或教室、学期和课次数，再点「复制课表」。",
            ), "popup.png", "ClockLink 燕大课表扩展，标出读取课表和复制课表",
                ((2, 18, 211, 75, 33), (3, 102, 211, 75, 33)), (
                    ("一网通办", lambda: self.open_link(YSU_PORTAL)),
                    ("全校课表查询", lambda: self.open_link(YSU_CAMPUS)),
                    ("校外 WebVPN", lambda: self.open_link(YSU_WEBVPN)),
                ), "如果未读到校历，请按校历填写第 1 周周一。图中数据为示例。"),
            ("导入并下发", "把整学期课表写入板卡", (
                "打开「管理课表」，选择「燕山大学教务」，粘贴刚复制的课表数据。",
                "点击「导入课表」。核对上课时间和提前提醒分钟数。",
                "用 USB 连接板卡，点击「下载整学期课表」，等到提示「整学期课表已写入并回读」。板上已有课表时会先询问是否更换。",
            ), "course.png", "管理课表窗口，标出导入来源、导入课表和下载整学期课表",
                ((1, 22, 45, 260, 35), (2, 22, 236, 74, 32), (3, 456, 231, 113, 32)), (
                    ("打开管理课表", open_course),
                ), "板卡按 K2 切到「今日课表」。每页一节，下方单独显示教室。"),
        )
        for number, (nav, title, tasks, picture, alt, marks, actions, footer) in enumerate(chapters, 1):
            item = button(f"{number}　{nav}", lambda _=False, i=number - 1: self.steps.setCurrentIndex(i), role="nav")
            item.setCheckable(True)
            group.addButton(item, number - 1)
            sidebar.addWidget(item)
            self.steps.addWidget(self.chapter(motion, title, tasks, picture, alt, marks, actions, footer))
        group.button(0).setChecked(True)
        sidebar.addStretch()
        sidebar.addWidget(label("F11 切换全屏\nEsc 退出全屏", "muted"))
        row.addWidget(index)
        row.addWidget(self.steps, 1)

    def chapter(self, motion, title, tasks, picture, alt, marks, actions, footer):
        pane = Glass(motion, "dialog")
        layout = box(pane, 17, 8)
        layout.addWidget(label(title, "heading"))
        for number, instruction in enumerate(tasks, 1):
            line = QHBoxLayout()
            line.setSpacing(8)
            step = label(str(number), "accent")
            step.setFixedWidth(14)
            line.addWidget(step, 0, Qt.AlignmentFlag.AlignTop)
            text = label(instruction)
            text.setWordWrap(True)
            line.addWidget(text, 1)
            layout.addLayout(line)
        layout.addWidget(AnnotatedShot(picture, alt, marks), 1)
        hint = label(footer, "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        buttons = QHBoxLayout()
        for index, (caption, action) in enumerate(actions):
            buttons.addWidget(button(caption, action, primary=index == 0))
        buttons.addStretch()
        layout.addLayout(buttons)
        return pane

    def copy(self, content, message):
        QApplication.clipboard().setText(content)
        self.report(message)

    def copy_extension(self):
        directory = extension_directory()
        if (directory / "manifest.json").is_file():
            self.copy(str(directory), "已复制扩展目录。可粘贴到 Edge 的文件夹选择框。")
        else:
            self.report("找不到 Edge 扩展。请解压完整的 ClockLink 发布包。")

    def open_link(self, address):
        if not QDesktopServices.openUrl(QUrl(address)):
            self.copy(address, "已复制网址。请在浏览器地址栏中打开。")
