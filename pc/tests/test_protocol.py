"""协议解析单元测试：python -m unittest discover -v tests"""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clocklink.protocol import (  # noqa: E402
    AlarmMessage,
    ControlStatus,
    ErrorMessage,
    InfoMessage,
    LineAssembler,
    OkMessage,
    ProtocolError,
    SampleMessage,
    UnknownMessage,
    cmd_settime,
    cmd_weather,
    normalize_command,
    parse_line,
    parse_settime,
)


class TestDataFrame(unittest.TestCase):
    def test_valid_frame(self):
        msg = parse_line("DATA,2026-11-20,22:31:05,213,1,1,0\r\n")
        self.assertIsInstance(msg, SampleMessage)
        s = msg.sample
        self.assertEqual(s.device_time, dt.datetime(2026, 11, 20, 22, 31, 5))
        self.assertAlmostEqual(s.temp_c, 21.3)
        self.assertTrue(s.temp_valid)
        self.assertTrue(s.rtc_ok)
        self.assertFalse(s.led)
        self.assertEqual(s.weekday_cn, "五")

    def test_negative_temperature(self):
        s = parse_line("DATA,2026-01-01,00:00:00,-35,1,1,1").sample
        self.assertAlmostEqual(s.temp_c, -3.5)
        self.assertTrue(s.led)

    def test_invalid_temperature_still_parses_but_none(self):
        s = parse_line("DATA,2026-01-01,00:00:00,213,0,1,0").sample
        self.assertIsNone(s.temp_c)
        self.assertFalse(s.temp_valid)

    def test_bad_field_count(self):
        with self.assertRaises(ProtocolError):
            parse_line("DATA,2026-01-01,00:00:00,213,1,1")

    def test_bad_calendar(self):
        with self.assertRaises(ProtocolError):
            parse_line("DATA,2027-02-29,00:00:00,213,1,1,0")  # 2027 不是闰年

    def test_leap_year_ok(self):
        msg = parse_line("DATA,2028-02-29,00:00:00,213,1,1,0")
        self.assertIsInstance(msg, SampleMessage)

    def test_bad_flags(self):
        for bad in ("2", "-1", "", "x"):
            with self.assertRaises(ProtocolError):
                parse_line(f"DATA,2026-01-01,00:00:00,213,{bad},1,0")

    def test_bad_year(self):
        with self.assertRaises(ProtocolError):
            parse_line("DATA,1999-01-01,00:00:00,213,1,1,0")

    def test_temp_out_of_range(self):
        with self.assertRaises(ProtocolError):
            parse_line("DATA,2026-01-01,00:00:00,2000,1,1,0")

    def test_extra_spaces(self):
        msg = parse_line("  DATA,2026-11-20,22:31:05,213,1,1,0  ")
        self.assertIsInstance(msg, SampleMessage)


class TestWeatherCommand(unittest.TestCase):
    def test_weather(self):
        self.assertEqual(cmd_weather(7, 43), "WEATHER 7 43")
        self.assertEqual(cmd_weather(-5, 30), "WEATHER -5 30")

    def test_weather_bad(self):
        with self.assertRaises(ValueError):
            cmd_weather(100, 50)
        with self.assertRaises(ValueError):
            cmd_weather(10, 101)


class TestAlarmFrame(unittest.TestCase):
    def test_alarm(self):
        msg = parse_line("ALARM,1,07,30")
        self.assertIsInstance(msg, AlarmMessage)
        self.assertTrue(msg.enabled)
        self.assertEqual(msg.time_text, "07:30")

    def test_alarm_off(self):
        msg = parse_line("ALARM,0,00,00")
        self.assertFalse(msg.enabled)

    def test_alarm_bad(self):
        for bad in ("ALARM,2,07,30", "ALARM,1,24,00", "ALARM,1,07,60", "ALARM,1,7"):
            with self.assertRaises(ProtocolError):
                parse_line(bad)


class TestControlStatus(unittest.TestCase):
    def test_status_with_active_test(self):
        self.assertEqual(parse_line("STATUS,2,08,3,24,0,1,1"),
                         ControlStatus(2, 8, 3, 24, False, True, 1))

    def test_rejects_invalid_status(self):
        for frame in ("STATUS,0,01,2,12,0,1,1", "STATUS,2,09,2,12,1,0,0",
                      "STATUS,1,60,4,12,1,1,1", "STATUS,1,01,2,18,0,0,1",
                      "STATUS,1,10,2,24,1,1,3", "STATUS,0,00,2,12,0,0"):
            with self.subTest(frame=frame), self.assertRaises(ProtocolError):
                parse_line(frame)


class TestOtherFrames(unittest.TestCase):
    def test_info(self):
        msg = parse_line("INFO,FW=1.0,MCU=STM32F103C8,BRIDGE=CH32V203,BAUD=115200,RXDROP=7")
        self.assertIsInstance(msg, InfoMessage)
        self.assertEqual(msg.fields["FW"], "1.0")
        self.assertEqual(msg.fields["RXDROP"], "7")

    def test_info_without_pairs_rejected(self):
        with self.assertRaises(ProtocolError):
            parse_line("INFO,hello")

    def test_ok_pong(self):
        msg = parse_line("OK,PONG,ClockLink1")
        self.assertIsInstance(msg, OkMessage)
        self.assertEqual(msg.kind, "PONG")
        self.assertEqual(msg.parts, ("PONG", "ClockLink1"))

    def test_err(self):
        msg = parse_line("ERR,BAD_TIME")
        self.assertIsInstance(msg, ErrorMessage)
        self.assertEqual(msg.code, "BAD_TIME")
        self.assertIn("时间", msg.text)

    def test_unknown(self):
        msg = parse_line("some debug log")
        self.assertIsInstance(msg, UnknownMessage)


class TestAssembler(unittest.TestCase):
    def test_partial_chunks(self):
        a = LineAssembler()
        self.assertEqual(a.feed(b"OK,PO"), [])
        self.assertEqual(a.feed(b"NG,ClockLink1\r\nDA"), ["OK,PONG,ClockLink1"])
        self.assertEqual(a.feed(b"TA,2026-01-01,00:00:00,1,1,1,0\n"), ["DATA,2026-01-01,00:00:00,1,1,1,0"])

    def test_crlf_no_empty_line(self):
        a = LineAssembler()
        self.assertEqual(a.feed(b"PING\r\n"), ["PING"])

    def test_cr_only(self):
        a = LineAssembler()
        self.assertEqual(a.feed(b"PING\r"), ["PING"])

    def test_overflow_drops_whole_line(self):
        a = LineAssembler(max_line=20)
        self.assertEqual(a.feed(b"A" * 25 + b"\n"), [])
        self.assertEqual(a.dropped_lines, 1)
        self.assertEqual(a.feed(b"PING\n"), ["PING"])

    def test_non_ascii_replaced(self):
        a = LineAssembler()
        self.assertEqual(a.feed(b"AB\xd6CD\n"), ["AB?CD"])


class TestCommands(unittest.TestCase):
    def test_settime_roundtrip(self):
        when = dt.datetime(2026, 11, 20, 14, 36, 45)
        text = cmd_settime(when)
        self.assertEqual(text, "SETTIME 2026-11-20 14:36:45")
        self.assertEqual(parse_settime(text), when)

    def test_settime_leap(self):
        self.assertEqual(parse_settime("SETTIME 2028-02-29 00:00:00"), dt.datetime(2028, 2, 29))
        with self.assertRaises(ProtocolError):
            parse_settime("SETTIME 2027-02-29 00:00:00")

    def test_settime_bad_format(self):
        for bad in (
            "SETTIME 2026-1-1 00:00:00",
            "SETTIME 2026/01/01 00:00:00",
            "PING",
            "SETTIME 2026-01-01 24:00:00",
        ):
            with self.assertRaises(ProtocolError):
                parse_settime(bad)

    def test_command_too_long(self):
        with self.assertRaises(ValueError):
            normalize_command("X" * 64)
        self.assertEqual(normalize_command("  PING  "), "PING")

    def test_command_newline(self):
        with self.assertRaises(ValueError):
            normalize_command("PING\nGET")


if __name__ == "__main__":
    unittest.main()
