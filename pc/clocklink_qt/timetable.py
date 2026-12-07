import datetime as dt

from PySide6.QtCore import QRect, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QWidget

from .artwork import Glass
from .dashboard_parts import box, rule
from .geometry import ROW_RADIUS, continuous_rect
from .style import button, label


BEIJING = dt.timezone(dt.timedelta(hours=8))
OLED_PAGE_CAPACITY = 15


def day_in_beijing():
    return dt.datetime.now(BEIJING).date().isoformat()


def _draw_oled_lines(painter, left, baseline, width, text):
    text = " ".join(text.split())
    metrics = painter.fontMetrics()
    end = len(text)
    while end and metrics.horizontalAdvance(text[:end]) > width:
        end -= 1
    painter.drawText(left, baseline, text[:end].rstrip())
    if end < len(text):
        remaining = metrics.elidedText(text[end:].lstrip(), Qt.TextElideMode.ElideRight, width)
        painter.drawText(left, baseline + 10, remaining)


def oled_timetable(date, lessons):
    """Paint 128 × 64 one-bit pages in SSD1306 byte order."""
    pages = lessons or [None]
    number = QFont("Consolas")
    number.setPixelSize(8)
    time_font = QFont(number)
    time_font.setPixelSize(10)
    name = QFont("Microsoft YaHei UI")
    name.setPixelSize(11)
    body = QFont(name)
    body.setPixelSize(10)
    encoded = []
    for page, lesson in enumerate(pages, 1):
        canvas = QImage(128, 64, QImage.Format.Format_RGB32)
        canvas.fill(Qt.GlobalColor.black)
        painter = QPainter(canvas)
        painter.setPen(Qt.GlobalColor.white)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, False)
        if date:
            painter.setFont(number)
            painter.drawText(3, 12, f"{date[5:7]}/{date[8:]} {page}/{len(pages)}")
        else:
            painter.setFont(name)
            painter.drawText(3, 12, "今日课表")
        painter.drawLine(3, 19, 124, 19)
        if lesson is None:
            painter.setFont(name)
            painter.drawText(QRect(0, 25, 128, 28), Qt.AlignmentFlag.AlignCenter, "今天没有排课")
        else:
            painter.setFont(time_font)
            painter.drawText(3, 29, lesson["start"][11:16])
            painter.setFont(body)
            _draw_oled_lines(painter, 34, 29, 91, lesson["title"])
            painter.drawLine(3, 41, 124, 41)
            painter.drawText(3, 52, "教室")
            _draw_oled_lines(painter, 28, 52, 97, lesson["room"].strip() or "未填写")
        painter.end()
        encoded.append(bytes(
            sum((canvas.pixel(x, y + bit) & 255 > 127) << bit for bit in range(8))
            for y in range(0, 64, 8) for x in range(128)
        ))
    return encoded


def semester_bitmaps(lessons):
    by_day = {}
    for lesson in sorted(lessons, key=lambda row: (row["start"], row["title"], row["room"])):
        by_day.setdefault(lesson["start"][:10], []).append(lesson)
    days = []
    for date, rows in by_day.items():
        if len(rows) > OLED_PAGE_CAPACITY:
            raise ValueError(f"{date} 有 {len(rows)} 节课，超过板卡每日 {OLED_PAGE_CAPACITY} 页的容量。")
        days.append({"date": date, "frames": b"".join(oled_timetable(date, rows)).hex()})
    return {"days": days, "empty": oled_timetable(None, [])[0].hex(), "lessons_per_page": 1}


class LessonPages(QWidget):
    """Draw and clip both timetable pages directly in vector coordinates."""
    page_changed = Signal()

    def __init__(self, animate, page_size, row_height=44):
        super().__init__()
        self.page_size = page_size
        self.row_height = row_height
        self.rows = ()
        self.page = 0
        self.outgoing = ()
        self.direction = 1
        self.progress = 1.0
        self.animate = animate
        self.empty = "今天没有排课"
        self.setFixedHeight(page_size * row_height + 2)
        self.setAccessibleName("课程列表")
        self.transition = QVariantAnimation(self, duration=340, startValue=0.0, endValue=1.0)
        self.transition.valueChanged.connect(self.advance)
        self.transition.finished.connect(self.finish)

    @property
    def count(self):
        return max(1, (len(self.rows) + self.page_size - 1) // self.page_size)

    def visible_rows(self):
        start = self.page * self.page_size
        return self.rows[start:start + self.page_size]

    def set_rows(self, rows, empty):
        rows = tuple(rows)
        if self.rows == rows and self.empty == empty:
            return
        self.transition.stop()
        self.outgoing = ()
        self.progress = 1.0
        self.rows, self.empty = rows, empty
        self.page = 0
        self.refresh()

    def move(self, direction):
        index = self.page + direction
        if not 0 <= index < self.count or self.progress < 1:
            return
        self.outgoing = self.visible_rows()
        self.direction = direction
        self.page = index
        if self.animate:
            self.progress = 0.0
            self.transition.start()
        self.refresh()

    def advance(self, value):
        self.progress = value * value * (3 - 2 * value)
        self.update()

    def finish(self):
        self.outgoing = ()
        self.update()

    def refresh(self):
        self.setAccessibleDescription("；".join(" ".join(row) for row in self.visible_rows()) or self.empty)
        self.page_changed.emit()
        self.update()

    def paintEvent(self, _):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        area = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
        boundary = continuous_rect(area, ROW_RADIUS - .5)
        painter.setClipPath(boundary)
        if self.progress < 1:
            distance = self.direction * area.width()
            painter.save()
            painter.translate(-distance * self.progress, 0)
            self.paint_page(painter, area, self.outgoing)
            painter.restore()
            painter.save()
            painter.translate(distance * (1 - self.progress), 0)
            self.paint_page(painter, area, self.visible_rows())
            painter.restore()
        else:
            self.paint_page(painter, area, self.visible_rows())
        painter.setClipping(False)
        painter.strokePath(boundary, QPen(QColor("#2a3a51"), 1))

    def paint_page(self, painter, area, rows):
        painter.fillRect(area, QColor("#0e1827"))
        if not rows:
            painter.setPen(QColor("#a9bbd2"))
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, self.empty)
            return
        fonts = [QFont(self.font()), QFont("Bahnschrift"), QFont(self.font())]
        fonts[0].setPixelSize(13)
        fonts[0].setWeight(QFont.Weight.DemiBold)
        fonts[1].setPixelSize(16)
        fonts[2].setPixelSize(11)
        stamp_metrics = QFontMetrics(fonts[1])
        time_width = max(stamp_metrics.horizontalAdvance(stamp) for stamp, _, _ in rows) + 15
        for index, (stamp, title, detail) in enumerate(rows):
            y = area.top() + index * self.row_height
            if index:
                painter.setPen(QColor("#233248"))
                painter.drawLine(QRectF(12, y, area.width() - 24, 1).topLeft(),
                                 QRectF(12, y, area.width() - 24, 1).topRight())
            painter.setFont(fonts[1])
            painter.setPen(QColor("#9fe4ee"))
            painter.drawText(QRectF(12, y, time_width, self.row_height), Qt.AlignmentFlag.AlignVCenter, stamp)
            start = 14 + time_width
            for text, font, color, top, height in (
                (title, fonts[0], "#eaf3ff", y + 5 if detail else y, 18 if detail else self.row_height),
                (detail, fonts[2], "#9eb0c7", y + 22, 15),
            ):
                if text:
                    width = max(1, int(area.width() - start - 10))
                    painter.setFont(font)
                    painter.setPen(QColor(color))
                    text = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, width)
                    painter.drawText(QRectF(start, top, width, height), Qt.AlignmentFlag.AlignVCenter, text)

    def add_navigation(self, layout):
        previous = button("‹", lambda: self.move(-1), role="arrow")
        following = button("›", lambda: self.move(1), role="arrow")
        for control, name in ((previous, "上一页课表"), (following, "下一页课表")):
            control.setAccessibleName(name)
            control.setFixedWidth(34)
        counter = label("", "muted")
        layout.addWidget(previous)
        layout.addWidget(counter)
        layout.addWidget(following)

        def update_navigation():
            previous.setEnabled(self.page > 0)
            following.setEnabled(self.page + 1 < self.count)
            counter.setText(f"{self.page + 1} / {self.count}")

        self.page_changed.connect(update_navigation)
        update_navigation()


class TodayCard(Glass):
    pages_changed = Signal(object)

    def __init__(self, motion, open_courses, upload):
        super().__init__(motion, "card", 1.7)
        self.date = ""
        self.source = None
        self.board = None
        self.busy = False
        self.book = []
        self.entries = []
        self.frames = []
        layout = box(self, 19, 8)
        top = QHBoxLayout()
        top.addWidget(label("今日课表", "heading"))
        top.addStretch()
        self.day = label("", "muted")
        top.addWidget(self.day)
        layout.addLayout(top)
        self.lessons = LessonPages(motion.enabled, 3, 39)
        layout.addWidget(self.lessons)
        footer = QHBoxLayout()
        self.manage = button("管理课表", open_courses, role="quiet")
        footer.addWidget(self.manage)
        footer.addStretch()
        self.lessons.add_navigation(footer)
        layout.addLayout(footer)
        layout.addStretch()
        layout.addWidget(rule())
        row = QHBoxLayout()
        self.note = label("", "muted")
        row.addWidget(self.note, 1)
        self.write = button("写入 OLED", upload, primary=True)
        self.write.setObjectName("writeToday")
        row.addWidget(self.write)
        layout.addLayout(row)
        self.set_date(day_in_beijing())

    def set_book(self, data):
        self.source = data.get("source")
        self.book = data.get("lessons", [])
        self.update_book()

    def set_date(self, day):
        if day != self.date:
            self.date = day
            date = dt.date.fromisoformat(day)
            self.day.setText(f"{date:%m.%d}  星期{'一二三四五六日'[date.weekday()]}")
            self.update_book()

    def update_book(self):
        self.entries = sorted((row for row in self.book if row["start"][:10] == self.date),
                              key=lambda row: (row["start"], row["title"], row["room"]))
        self.lessons.set_rows(
            ((row["start"][11:16], row["title"], row["room"]) for row in self.entries),
            "今天没有排课" if self.source else "导入课表后查看今日课程",
        )
        display_rows = self.entries[:OLED_PAGE_CAPACITY]
        self.frames = oled_timetable(self.date, display_rows) if self.source else []
        self.pages_changed.emit(self.frames)
        self.update_actions()

    def set_status(self, board, busy):
        self.board, self.busy = board, busy
        self.update_actions()

    def update_actions(self):
        board = self.board
        term = bool(board and board["info"].get("TERM") == "1")
        supports = bool(board and board["info"].get("DAY") == "1")
        fits = len(self.entries) <= OLED_PAGE_CAPACITY
        correct_date = bool(board and board["date"] == self.date and board["rtc_ok"] and not board["manual"])
        self.write.setText("下发整学期" if term else "写入 OLED")
        ready = bool(self.book) if term else supports and correct_date and fits and bool(self.frames)
        self.write.setEnabled(ready and not self.busy)
        self.manage.setEnabled(not self.busy)
        if self.busy:
            self.note.setText("正在写入并回读课表…")
        elif term:
            if board.get("term_loaded"):
                self.note.setText(f"{len(self.entries)} 节课 · 板卡按日期自动显示")
            else:
                self.note.setText("可下发整学期离线课表")
        elif not fits:
            self.note.setText(f"OLED 每日最多 {OLED_PAGE_CAPACITY} 页，每页一节")
        elif not board:
            self.note.setText("连接后可写入 OLED")
        elif not supports:
            self.note.setText("当前固件未提供今日课表")
        elif not correct_date:
            self.note.setText("等待 RTC 日期确认")
        elif self.source:
            self.note.setText(f"{len(self.entries)} 节课 · K2 切换页面")
        else:
            self.note.setText("等待导入课表")
