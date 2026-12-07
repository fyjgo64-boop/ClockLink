"""Import dated lessons and save the local timetable."""

from __future__ import annotations

import datetime as dt
import json
import re
import tempfile
import threading
import time
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .course_flash import CAPACITY, minute_key

BEIJING = dt.timezone(dt.timedelta(hours=8), "Asia/Shanghai")
MAX_IMPORT_BYTES = 512 * 1024
MAX_LESSONS = 4096
CALENDAR_PATH = Path(__file__).resolve().parent.parent / "data" / "courses.json"


def beijing_now():
    return dt.datetime.now(BEIJING).replace(tzinfo=None)


def _https_url(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096
            or any(ch.isspace() or ord(ch) < 32 for ch in value)):
        raise ValueError("请输入有效的 HTTPS 课表订阅链接。")
    if value.lower().startswith("webcal://"):
        value = "https://" + value[9:]
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username is not None or url.fragment:
        raise ValueError("请使用 HTTPS 或 webcal 课表订阅链接。")
    return value


class CalendarRedirect(HTTPRedirectHandler):
    max_redirections = 4

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, _https_url(newurl))


def download_calendar(url):
    request = Request(_https_url(url.strip() if isinstance(url, str) else url),
                      headers={"Accept": "text/calendar, application/octet-stream",
                               "User-Agent": "ClockLink calendar import"})
    try:
        deadline = time.monotonic() + 20
        with build_opener(CalendarRedirect()).open(request, timeout=5) as response:
            data = bytearray()
            while len(data) <= MAX_IMPORT_BYTES:
                if time.monotonic() > deadline:
                    raise TimeoutError
                part = response.read1(min(64 * 1024, MAX_IMPORT_BYTES + 1 - len(data)))
                if not part:
                    break
                data.extend(part)
    except (OSError, ValueError, HTTPException) as exc:
        # Calendar subscription URLs can contain a private access token.
        raise ValueError("读取订阅失败。请检查网络及链接的访问权限。") from exc
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("课表文件超过 512 KiB。")
    return bytes(data)


def _lesson(start, title, room):
    if start.tzinfo is not None:
        start = start.astimezone(BEIJING).replace(tzinfo=None)
    title = " ".join(str(title or "课程").split())[:160]
    room = " ".join(str(room or "").split())[:120]
    return {"start": start.isoformat(timespec="minutes"), "title": title, "room": room}


def read_calendar(data, now):
    from icalendar import Calendar
    import recurring_ical_events

    try:
        calendar = Calendar.from_ical(data)
        events = calendar.walk("VEVENT")
        if len(events) > MAX_LESSONS:
            raise ValueError("课表条目过多，请按学期导入。")
        runs = 0
        for event in events:
            rule = event.get("RRULE")
            if rule:
                runs += 1
                if (runs > 128 or not hasattr(rule, "get")
                        or str(rule.get("FREQ", [""])[0]).upper() not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}
                        or {"BYHOUR", "BYMINUTE", "BYSECOND"} & rule.keys()):
                    raise ValueError("课表含过密的重复日程，请导出课程日历后重试。")
        start = now.replace(tzinfo=BEIJING)
        found = recurring_ical_events.of(calendar).between(start, start + dt.timedelta(days=183))
        lessons = []
        for event in found:
            date = event.decoded("DTSTART", None)
            status = str(event.get("STATUS", "")).upper()
            if isinstance(date, dt.datetime) and status != "CANCELLED":
                lessons.append(_lesson(date, event.get("SUMMARY"), event.get("LOCATION")))
        return lessons
    except (KeyError, TypeError, OverflowError, IndexError) as exc:
        raise ValueError("无法读取日历。请确认链接返回有效的 iCalendar 课表。") from exc
    except ValueError as exc:
        if str(exc).startswith("课表"):
            raise
        raise ValueError("无法读取日历。请确认链接返回有效的 iCalendar 课表。") from exc


def read_ysu(payload):
    term = payload.get("term")
    rows = payload.get("lessons")
    if (payload.get("format") != "clocklink-ysu-1" or not isinstance(term, str)
            or re.fullmatch(r"\d{4}-\d{4}-[123]", term) is None
            or not isinstance(rows, list) or len(rows) > MAX_LESSONS):
        raise ValueError("燕大课表数据格式有误，请重新从扩展复制。")
    lessons = []
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("start"), str)
                or not isinstance(row.get("title"), str) or not isinstance(row.get("room"), str)):
            raise ValueError("燕大课表含格式有误的课程，请重新导入。")
        try:
            start = dt.datetime.strptime(row["start"], "%Y-%m-%dT%H:%M")
        except ValueError as exc:
            raise ValueError("燕大课表含无效的日期或时间。") from exc
        lessons.append(_lesson(start, row["title"], row["room"]))
    return lessons, f"燕山大学 · {term}"


class CourseSchedule:
    def __init__(self, path=CALENDAR_PATH):
        self.path = Path(path)
        self.lock = threading.Lock()

    def _read(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"source": None, "lead": 10, "lessons": []}
        except (ValueError, UnicodeError) as exc:
            raise ValueError("本机保存的课表无法读取。请重新导入。") from exc

    def _save(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                         prefix=".courses-", delete=False) as output:
            temp = Path(output.name)
            try:
                json.dump(value, output, ensure_ascii=False)
                output.close()
                temp.replace(self.path)
            finally:
                output.close()
                temp.unlink(missing_ok=True)

    def snapshot(self):
        with self.lock:
            saved = self._read()
        now = beijing_now().isoformat(timespec="minutes")
        return {**saved, "lessons": [lesson for lesson in saved["lessons"] if lesson["start"] >= now]}

    def import_schedule(self, values):
        now = beijing_now()
        if values.get("kind") == "url":
            lessons = read_calendar(download_calendar(values.get("url")), now)
            source = "在线日历"
        elif values.get("kind") == "file" and isinstance(values.get("calendar"), str):
            if len(values["calendar"].encode("utf-8")) > MAX_IMPORT_BYTES:
                raise ValueError("课表文件超过 512 KiB。")
            lessons = read_calendar(values["calendar"], now)
            source = "日历文件"
        elif values.get("kind") == "ysu" and isinstance(values.get("schedule"), dict):
            lessons, source = read_ysu(values["schedule"])
        else:
            raise ValueError("请选择课表导入方式。")
        start_minute = now.isoformat(timespec="minutes")
        unique = {(row["start"], row["title"], row["room"]): row for row in lessons
                  if row["start"] >= start_minute}
        if not unique:
            raise ValueError("课表里没有即将开始的定时课程。")
        if len(unique) > MAX_LESSONS:
            raise ValueError("课表条目过多，请按学期导入。")
        with self.lock:
            try:
                lead = self._read()["lead"]
            except ValueError:
                lead = 10
            saved = {"source": source, "lead": lead,
                     "lessons": [unique[key] for key in sorted(unique)]}
            self._save(saved)
        return saved

    def alarms(self, lead):
        if type(lead) is not int or not 0 <= lead <= 120:
            raise ValueError("提前提醒的分钟数须为 0–120。")
        with self.lock:
            saved = self._read()
        now = beijing_now()
        reminders = {dt.datetime.fromisoformat(lesson["start"]) - dt.timedelta(minutes=lead)
                     for lesson in saved["lessons"]}
        keys = tuple(minute_key(when) for when in sorted(reminders) if when > now)
        if not keys:
            raise ValueError("没有尚未到点的提醒，请检查课表日期和提前量。")
        if len(keys) > CAPACITY:
            raise ValueError(f"已生成 {len(keys)} 个提醒，板卡容量为 {CAPACITY} 个。请按学期缩小课表范围。")
        return keys

    def save_lead(self, lead):
        with self.lock:
            saved = self._read()
            if lead != saved["lead"]:
                self._save({**saved, "lead": lead})
