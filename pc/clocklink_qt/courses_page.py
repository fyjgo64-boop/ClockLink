import datetime as dt

from PySide6.QtCore import Qt, QTimer, QUrl, QSignalBlocker, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLineEdit,
    QMessageBox, QProgressBar, QSpinBox, QStackedWidget,
    QTextEdit, QVBoxLayout, QWidget,
)

from .dashboard_parts import rule
from .resources import extension_directory
from .style import WorkbenchCombo, button, label
from .timetable import LessonPages, semester_bitmaps

YSU_PORTAL = "https://ehall.ysu.edu.cn/index.html"
YSU_WEBVPN = "https://webvpn.ysu.edu.cn/"
YSU_CAMPUS = "https://jwxt.ysu.edu.cn/jwapp/sys/yjsrzfwapp/index.do?type=kcbcx"


def short_time(stamp):
    return stamp[5:].replace("T", " ") if stamp else "已过提醒时间"


class CoursesPage(QWidget):
    preview_changed = Signal(object)

    def __init__(self, backend, report, guide=False, parent=None, animate=True):
        super().__init__(parent)
        self.backend = backend
        self.report = report
        self.board = None
        self.preview = {}
        self.loading_source = False
        self.writing = False
        self.test_time = None
        self._last_ring = 0
        self._preview_timer = QTimer(self, interval=160, singleShot=True)
        self._preview_timer.timeout.connect(self.update_preview)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(9)
        layout.addWidget(label("导入来源"))
        self.source = WorkbenchCombo(self, objectName="courseSource")
        for title, kind in (
            ("在线课表订阅", "url"), ("iCalendar 文件", "file"),
            ("燕山大学教务", "ysu"), ("示例课表", "sample"),
        ):
            self.source.addItem(title, kind)
        self.source.setFixedWidth(260)
        self.source.setAccessibleName("课表来源")
        layout.addWidget(self.source, 0, Qt.AlignmentFlag.AlignLeft)
        self.lead = QSpinBox(self, objectName="courseLead")
        self.lead.setRange(0, 120)
        self.lead.setValue(10)
        self.lead.setAccessibleName("提前提醒分钟数")
        self.lead.valueChanged.connect(self._lead_changed)
        self.import_button = button("导入并预览", self.import_book, primary=True)
        self.import_button.setObjectName("courseImport")
        self.import_button.setDefault(True)

        self.inputs = QStackedWidget(self)
        self.url = QLineEdit(self)
        self.url.setAccessibleName("在线课表订阅链接")
        self.url.setPlaceholderText("https://…/schedule.ics")
        self.url.returnPressed.connect(self.import_book)
        self.inputs.addWidget(self._field("课表订阅链接", self._input_row(self.url)))
        self.file = QLineEdit(self)
        self.file.setPlaceholderText("选择或粘贴 .ics 文件路径")
        self.file.setAccessibleName("本地 ICS 文件路径")
        self.file.returnPressed.connect(self.import_book)
        self.inputs.addWidget(self._field("课表文件",
                              self._input_row(self.file, button("选择文件…", self.select_file))))

        ysu = QWidget()
        ysu_layout = QVBoxLayout(ysu)
        ysu_layout.setContentsMargins(0, 0, 0, 0)
        ysu_layout.setSpacing(5)
        ysu_hint = label("在「我的课表」，或在「全校课表查询」中选好班级或教室，再用扩展复制。", "muted")
        ysu_hint.setWordWrap(True)
        ysu_layout.addWidget(ysu_hint)
        self.ysu = QTextEdit(self)
        self.ysu.setAcceptRichText(False)
        self.ysu.setMaximumHeight(62)
        self.ysu.setPlaceholderText("粘贴 ClockLink 浏览器扩展复制的课表")
        self.ysu.setAccessibleName("燕大教务课表数据")
        ysu_layout.addWidget(self.ysu)
        links = QHBoxLayout()
        links.addWidget(button("打开一网通办", lambda: self.open_ysu(YSU_PORTAL)))
        links.addWidget(button("全校课表查询", lambda: self.open_ysu(YSU_CAMPUS)))
        links.addWidget(button("校外 WebVPN", lambda: self.open_ysu(YSU_WEBVPN)))
        links.addWidget(button("打开扩展目录", self.open_extension))
        links.addStretch()
        ysu_layout.addLayout(links)
        self.inputs.addWidget(ysu)
        sample = label("生成一条约 2–3 分钟后响铃的示例。", "muted")
        sample.setWordWrap(True)
        self.inputs.addWidget(self._input_row(sample))
        layout.addWidget(self.inputs)
        layout.addWidget(self.import_button, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(rule())

        preview_header = QHBoxLayout()
        self.source_detail = label("尚未导入课表")
        self.source_detail.setTextFormat(Qt.TextFormat.PlainText)
        self.source_detail.setWordWrap(True)
        preview_header.addWidget(self.source_detail, 1)
        preview_header.addWidget(label("提前提醒（分钟）"))
        preview_header.addWidget(self.lead)
        layout.addLayout(preview_header)
        self.restore_button = button("恢复本机课表", self.restore, role="quiet")
        self.restore_button.hide()
        self.lessons = LessonPages(animate, 3, 39)
        self.lessons.setObjectName("coursePreview")
        self.lessons.setAccessibleName("课程和提醒时间")
        layout.addWidget(self.lessons)
        summary = QHBoxLayout()
        self.count = label("板载提醒 · 未连接", "muted")
        summary.addWidget(self.count, 1)
        self.readback_button = button("回读", self.read_count, role="quiet")
        summary.addWidget(self.readback_button)
        self.lessons.add_navigation(summary)
        layout.addLayout(summary)

        self.feedback = label("核对时间后可下载到板卡。时间以北京时间为准。", "muted")
        self.feedback.setWordWrap(True)
        self.feedback.setObjectName("courseFeedback")
        layout.addWidget(self.feedback)
        self.progress = QProgressBar(self)
        self.progress.setFixedHeight(5)
        self.progress.setTextVisible(False)
        self.progress.setAccessibleName("板卡课表写入进度")
        self.progress.hide()
        layout.addWidget(self.progress)
        actions = QHBoxLayout()
        actions.addWidget(self.restore_button)
        actions.addStretch()
        self.clear_button = button("清除板上课表", self.clear, role="quiet")
        actions.addWidget(self.clear_button)
        self.upload_button = button("下载到板卡", self.upload, primary=True)
        self.upload_button.setObjectName("courseUpload")
        actions.addWidget(self.upload_button)
        layout.addLayout(actions)
        self.source.currentIndexChanged.connect(self._source_changed)
        self.source.setCurrentIndex(3 if guide else 0)
        self._source_changed(self.source.currentIndex())
        self.update_buttons()

    def _input_row(self, *widgets):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        for index, widget in enumerate(widgets):
            layout.addWidget(widget, 1 if index == 0 else 0)
        return row

    def _field(self, title, widget):
        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setSpacing(6)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label(title))
        layout.addWidget(widget)
        return row

    def _source_changed(self, index):
        self.inputs.setCurrentIndex(index)
        for row in range(self.inputs.count()):
            widget = self.inputs.widget(row)
            policy = widget.sizePolicy()
            policy.setRetainSizeWhenHidden(False)
            policy.setVerticalPolicy(policy.Policy.Preferred if index == row else policy.Policy.Ignored)
            widget.setSizePolicy(policy)
        self.import_button.setText({
            "sample": "生成示例课表", "url": "联网导入", "file": "导入文件", "ysu": "导入课表",
        }[self.source.currentData()])
        self.update_buttons()

    def select_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择课表文件", "", "iCalendar (*.ics *.ical);;所有文件 (*)")
        if path:
            self.file.setText(path)

    def open_ysu(self, address):
        if not QDesktopServices.openUrl(QUrl(address)):
            self.feedback.setText(f"请在浏览器打开 {QUrl(address).host()}。")

    def open_extension(self):
        path = extension_directory()
        if not (path / "manifest.json").is_file():
            self.report("找不到 Edge 扩展。请解压完整的 ClockLink 发布包。")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.report(f"请在资源管理器中打开 {path}。")

    def load(self):
        self.update_buttons()
        self.backend.call("get_book", self._set_preview)

    def restore(self):
        self.backend.call("restore_book", self._set_preview)

    def import_book(self):
        if not self.import_button.isEnabled():
            return
        kind = self.source.currentData()
        inputs = {"url": self.url.text().strip(), "file": self.file.text().strip().strip('"'),
                  "ysu": self.ysu.toPlainText().strip(), "sample": ""}
        if kind != "sample" and not inputs[kind]:
            self.feedback.setText({
                "url": "请先粘贴课表订阅链接。", "file": "请先选择课表文件。", "ysu": "请先粘贴扩展复制的课表。",
            }[kind])
            return
        self._preview_timer.stop()
        self.loading_source = True
        self.feedback.setText("正在读取课表…" if kind != "sample" else "正在生成示例课表…")
        self.update_buttons()
        self.backend.call("import", self._imported, kind=kind, input=inputs[kind], lead=self.lead.value())

    def _imported(self, ok, result):
        self.loading_source = False
        if ok:
            self.test_time = None
        self._set_preview(ok, result)
        self.update_buttons()

    def update_preview(self):
        if not self.loading_source and not self.writing:
            lead = self.lead.value()

            def updated(ok, result):
                if self.lead.value() == lead and not self.loading_source and not self.writing:
                    self._set_preview(ok, result)

            self.backend.call("preview", updated, lead=lead)

    def _lead_changed(self, _value):
        self._preview_timer.start()
        self.update_buttons()

    def _set_preview(self, ok, result):
        if not ok:
            self.feedback.setText(str(result))
            return
        self.preview = result
        with QSignalBlocker(self.lead):
            self.lead.setValue(result["lead"])
        self.restore_button.setVisible(result["temporary"])
        lessons = result["lessons"]
        rows = []
        for lesson in lessons:
            if lesson["reminder"]:
                reminder = f"提醒 {short_time(lesson['reminder'])}"
            else:
                reminder = "上课时间已过" if lesson.get("past") else "提醒时间已过"
            detail = " · ".join(value for value in (lesson["room"], reminder) if value)
            rows.append((short_time(lesson["start"]), lesson["title"], detail))
        self.lessons.set_rows(rows, "尚未导入课表")
        if result["source"]:
            reminder_count = result["reminders"]
            source = result["source"]
            self.source_detail.setText(
                f"{source} · {len(lessons)} 节课程 · {reminder_count} 个待提醒"
                + (f"（板卡最多 {result['capacity']} 个）" if reminder_count > result["capacity"] else "")
            )
            if self.test_time is None:
                if reminder_count:
                    action = "下载整学期课表" if self.supports_term() else "下载到板卡"
                    self.feedback.setText(f"请核对提醒时间，再点击「{action}」。")
                else:
                    self.feedback.setText("课表已导入，当前没有待提醒的课程。可选「示例课表」测试响铃。")
        else:
            self.source_detail.setText("尚未导入课表")
        self.update_buttons()
        self.preview_changed.emit(result)

    def update_buttons(self):
        ready = self.backend.available and not self.loading_source and not self.writing
        supports = bool(self.board and self.board["info"].get("SCHED") == "1")
        count = self.board.get("schedule_count") if supports else None
        self.source.setEnabled(ready)
        self.inputs.setEnabled(ready)
        self.lead.setEnabled(ready)
        self.import_button.setEnabled(ready)
        self.restore_button.setEnabled(ready)
        self.readback_button.setEnabled(ready and supports)
        self.clear_button.setEnabled(ready and supports and count != 0)
        term = self.supports_term()
        self.upload_button.setText("下载整学期课表" if term else "下载到板卡")
        remind = self.preview.get("all_reminders" if term else "reminders", 0)
        valid_preview = (0 < remind <= self.preview.get("capacity", 0)
                         and self.preview.get("lead") == self.lead.value())
        self.upload_button.setEnabled(ready and supports and valid_preview)

    def supports_term(self):
        return bool(self.board and self.board["info"].get("TERM") == "1")

    def has_changes(self):
        fingerprint = self.preview.get("fingerprint")
        return bool(self.supports_term() and self.board["info"].get("NEXT") == "1"
                    and fingerprint is not None and not self.preview.get("temporary")
                    and not self.writing and self.board.get("schedule_count") is not None
                    and fingerprint != self.board.get("course_fingerprint"))

    def set_board(self, board):
        self.board = board
        if not board:
            self.count.setText("板载提醒 · 未连接")
        elif board["info"].get("SCHED") != "1":
            self.count.setText("固件未提供课表存储")
        elif board["schedule_count"] is None:
            self.count.setText("板载提醒 · 待回读")
        elif self.has_changes():
            self.count.setText("课表待同步 · 请核对后下载")
        elif board.get("term_loaded"):
            self.count.setText(f"板载整学期课表 · {board['schedule_count']} 个提醒时刻")
        else:
            self.count.setText(f"板上已保存 {board['schedule_count']} 条课表提醒。")
        ring = board["ring"] if board else 0
        if board and ring == 3 and self._last_ring != 3:
            self.feedback.setText("板卡已触发课表闹钟。关闭此窗后可观察 OLED 转场或停止响铃。")
            self.test_time = None
        elif board and ring == 0 and self._last_ring == 3:
            self.feedback.setText("课表闹钟已结束，板卡已退出响铃画面。")
        elif board and self.test_time and not self.writing:
            try:
                current = dt.datetime.fromisoformat(f"{board['date']}T{board['time']}")
                remaining = int((dt.datetime.fromisoformat(self.test_time) - current).total_seconds())
                if remaining > 0:
                    minutes, seconds = divmod(remaining, 60)
                    self.feedback.setText(f"已写入并回读。距示例提醒还有 {minutes} 分 {seconds:02} 秒。")
                elif remaining < -10:
                    self.test_time = None
                    self.feedback.setText("当前未读到课表响铃。请核对板卡时间，再生成一条示例。")
            except ValueError:
                pass
        self._last_ring = ring
        self.update_buttons()

    def read_count(self):
        def done(ok, result):
            kind = "整学期课表" if self.board and self.board.get("term_loaded") else "课表"
            self.feedback.setText(f"板载{kind}已回读，包含 {result['count']} 个提醒时刻。" if ok else str(result))
        self.backend.call("refresh_schedule", done)

    def upload(self):
        if not self.upload_button.isEnabled():
            return
        count = self.board.get("schedule_count")
        replace = count is None or count > 0
        if replace:
            reply = QMessageBox.question(
                self, "更换板载课表",
                "继续会用当前预览中的提醒更换板卡上的课表。确认下发？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if self.supports_term():
            self.writing = True
            self.feedback.setText("正在生成整学期 OLED 画面…")
            self.update_buttons()
            QTimer.singleShot(0, lambda: self._upload_term(replace))
        else:
            self._transfer("upload", self._uploaded, lead=self.lead.value(), replace=replace)

    def _upload_term(self, replace):
        try:
            images = semester_bitmaps(self.preview["lessons"])
        except ValueError as error:
            self._transfer_done(False, error, "")
            return
        self._transfer("upload_term", self._uploaded, lead=self.lead.value(), replace=replace, **images)

    def clear(self):
        note = ("清除板上的整学期课表及提醒？本机课表仍可再次下发。" if self.supports_term()
                else "清除板卡上的全部课表提醒？本机导入的课表仍可再次下发。")
        reply = QMessageBox.question(
            self, "清除板载课表", note,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._transfer("clear", self._cleared, confirmed=True)

    def _transfer(self, action, callback, **args):
        self.writing = True
        self.feedback.setText("正在写入并回读板卡课表…")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.update_buttons()
        self.backend.call(action, callback, **args)

    def upload_progress(self, progress):
        self.progress.setRange(0, progress["total"])
        self.progress.setValue(progress["done"])

    def _transfer_done(self, ok, result, message):
        self.writing = False
        self.progress.hide()
        self.feedback.setText(message if ok else str(result))
        self.report(self.feedback.text())
        self.update_buttons()

    def _uploaded(self, ok, result):
        self.test_time = None
        if ok:
            first = min((row["reminder"] for row in self.preview["lessons"] if row["reminder"]), default=None)
            self.test_time = first if self.preview.get("temporary") else None
            if result.get("term"):
                message = f"整学期课表已写入并回读。涵盖 {result['days']} 个上课日期，下位机按日期显示。"
            else:
                message = f"已写入并回读 {result['count']} 条提醒。"
            if first:
                message += f" 下次提醒 {short_time(first)}。"
        else:
            message = ""
        self._transfer_done(ok, result, message)

    def _cleared(self, ok, result):
        if ok:
            self.test_time = None
        message = "板载课表和提醒已清除。" if ok and result.get("term") else "板载提醒已清除，回读 0 条。"
        self._transfer_done(ok, result, message)
