import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clocklink.course_flash import HEADER, SLOT_ADDRESSES, active_slot, minute_key, write_schedule
from clocklink.courses import CourseSchedule, read_calendar
from clocklink.protocol import parse_line
from clocklink.simulator import DeviceModel


CALENDAR = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//ClockLink//Test//CN
BEGIN:VEVENT
UID:course-test
DTSTART;TZID=Asia/Shanghai:20270104T080000
DTEND;TZID=Asia/Shanghai:20270104T094000
SUMMARY:电子技术
LOCATION:教学楼 302
RRULE:FREQ=WEEKLY;COUNT=3;INTERVAL=2
EXDATE;TZID=Asia/Shanghai:20270118T080000
END:VEVENT
BEGIN:VEVENT
UID:midnight
DTSTART:20270104T160500Z
SUMMARY:跨日课程
END:VEVENT
END:VCALENDAR"""


class CourseTests(unittest.TestCase):
    def test_import_and_reminders(self):
        now = dt.datetime(2027, 1, 1)
        with tempfile.TemporaryDirectory() as folder, patch("clocklink.courses.beijing_now", return_value=now):
            path = Path(folder) / "courses.json"
            store = CourseSchedule(path)
            saved = store.import_schedule({"kind": "file", "calendar": CALENDAR})
            self.assertEqual([row["start"] for row in saved["lessons"]],
                             ["2027-01-04T08:00", "2027-01-05T00:05", "2027-02-01T08:00"])
            keys = store.alarms(10)
            self.assertEqual(keys, tuple(minute_key(when) for when in (
                dt.datetime(2027, 1, 4, 7, 50), dt.datetime(2027, 1, 4, 23, 55),
                dt.datetime(2027, 2, 1, 7, 50))))
            store.save_lead(10)
            with self.assertRaises(ValueError):
                store.import_schedule({"kind": "file", "calendar": "<html>login</html>"})
            self.assertEqual(CourseSchedule(path).snapshot(), saved)

    def test_nor_interruption_and_clear(self):
        time = dt.datetime(2027, 1, 4, 7, 50)
        device = DeviceModel(base_time=time - dt.timedelta(minutes=1))
        key, later = minute_key(time), minute_key(time + dt.timedelta(days=7))

        def read(address, size):
            return bytes.fromhex(device.handle(f"SCH R {address:06X} {size:02X}")[0].split(",")[3])

        def erase(address):
            self.assertEqual(device.handle(f"SCH E {address:06X}"), ["OK,EXT,E"])

        def program(address, data):
            self.assertEqual(device.handle(f"SCH W {address:06X} {data.hex()}"), ["OK,EXT,W"])

        self.assertEqual(write_schedule((key,), read, erase, program), 1)
        self.assertEqual(active_slot(read), (SLOT_ADDRESSES[0], 1, 1))

        def corrupt(address, size):
            data = read(address, size)
            if address == SLOT_ADDRESSES[1] + 4:
                return b"\0" * size
            return data

        with self.assertRaises(OSError):
            write_schedule((later,), corrupt, erase, program)
        self.assertEqual(read(SLOT_ADDRESSES[1], HEADER.size)[:4], b"\xff" * 4)
        device.set_time(time)
        self.assertEqual(parse_line(device.handle("STATUS")[0]).ring, 3)
        self.assertEqual(device.handle("ALARM STOP"), ["OK,ALARM_STOP"])
        self.assertEqual(parse_line(device.handle("STATUS")[0]).ring, 0)
        self.assertEqual(write_schedule((), read, erase, program), 0)
        self.assertEqual(active_slot(read), (SLOT_ADDRESSES[1], 0, 2))
        device.set_time(time + dt.timedelta(days=7))
        self.assertEqual(parse_line(device.handle("STATUS")[0]).ring, 0)

    def test_cancelled_event(self):
        data = CALENDAR.replace("SUMMARY:跨日课程", "SUMMARY:跨日课程\nSTATUS:CANCELLED")
        self.assertEqual(len(read_calendar(data, dt.datetime(2027, 1, 1))), 2)
