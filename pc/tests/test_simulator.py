"""模拟器端到端测试：真实走 TCP，验证协议、校时、上报、LED。"""

from __future__ import annotations

import datetime as dt
import queue
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clocklink.link import TcpLink  # noqa: E402
from clocklink.protocol import (  # noqa: E402
    AlarmMessage,
    ErrorMessage,
    OkMessage,
    SampleMessage,
    parse_line,
)
from clocklink.simulator import DeviceModel, SimulatorServer  # noqa: E402


class SimulatorCase(unittest.TestCase):
    def setUp(self):
        self.model = DeviceModel(base_time=dt.datetime(2026, 11, 20, 12, 0, 0))
        self.server = SimulatorServer(port=0, model=self.model)
        self.port = self.server.start()
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.link = TcpLink("127.0.0.1", self.port, on_line=self.lines.put)
        self.link.open()

    def tearDown(self):
        try:
            self.link.close()
        finally:
            self.server.stop()

    def send(self, command: str) -> None:
        self.link.write_line(command)

    def wait_line(self, predicate, timeout: float = 2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self.lines.get(timeout=min(0.2, max(0.01, deadline - time.monotonic())))
            except queue.Empty:
                continue
            msg = parse_line(line)
            if predicate(msg):
                return msg
        self.fail(f"{timeout}s 内没有等到符合条件的行")

    def test_ping(self):
        self.send("PING")
        msg = self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "PONG")
        self.assertEqual(msg.parts, ("PONG", "ClockLink1"))

    def test_get_sample(self):
        self.send("GET")
        msg = self.wait_line(lambda m: isinstance(m, SampleMessage))
        self.assertEqual(msg.sample.device_time.date(), dt.date(2026, 11, 20))
        self.assertGreater(msg.sample.temp_x10, -100)

    def test_settime_applied(self):
        target = dt.datetime(2027, 3, 4, 5, 6, 7)
        self.send(f"SETTIME {target:%Y-%m-%d %H:%M:%S}")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "TIME_QUEUED")
        self.send("GET")
        msg = self.wait_line(lambda m: isinstance(m, SampleMessage))
        self.assertLessEqual(abs((msg.sample.device_time - target).total_seconds()), 2)

    def test_bad_settime(self):
        self.send("SETTIME 2027-02-29 00:00:00")
        msg = self.wait_line(lambda m: isinstance(m, ErrorMessage))
        self.assertEqual(msg.code, "BAD_TIME")

    def test_led(self):
        self.send("LED 1")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "LED")
        self.send("GET")
        msg = self.wait_line(lambda m: isinstance(m, SampleMessage))
        self.assertTrue(msg.sample.led)
        self.send("LED 0")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "LED")

    def test_stream(self):
        self.send("STREAM 1")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "STREAM")
        samples = []

        def collect(msg):
            if isinstance(msg, SampleMessage):
                samples.append(msg)
            return len(samples) >= 2

        self.wait_line(collect, timeout=3.5)
        self.assertGreaterEqual(len(samples), 2)
        self.send("STREAM 0")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "STREAM")
        # 清掉在途帧后确认不再周期上报
        time.sleep(0.3)
        while not self.lines.empty():
            self.lines.get_nowait()
        time.sleep(1.3)
        late = []
        while not self.lines.empty():
            late.append(self.lines.get_nowait())
        self.assertFalse(any(line.startswith("DATA") for line in late), late)

    def test_weather_commands(self):
        self.send("WEATHER 7 43")
        ok = self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "WEATHER")
        self.assertTrue(ok)
        self.send("WEATHER 99 200")
        err = self.wait_line(lambda m: isinstance(m, ErrorMessage))
        self.assertEqual(err.code, "BAD_WEATHER")

    def test_alarm_commands(self):
        self.send("ALARM SET 07:30")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "ALARM")
        self.send("ALARM GET")
        msg = self.wait_line(lambda m: isinstance(m, AlarmMessage))
        self.assertTrue(msg.enabled)
        self.assertEqual(msg.time_text, "07:30")

        self.send("ALARM OFF")
        self.wait_line(lambda m: isinstance(m, OkMessage) and m.kind == "ALARM")
        self.send("ALARM GET")
        msg = self.wait_line(lambda m: isinstance(m, AlarmMessage))
        self.assertFalse(msg.enabled)

        self.send("ALARM SET 25:00")
        err = self.wait_line(lambda m: isinstance(m, ErrorMessage))
        self.assertEqual(err.code, "BAD_ALARM")

    def test_unknown_command(self):
        self.send("FOO")
        msg = self.wait_line(lambda m: isinstance(m, ErrorMessage))
        self.assertEqual(msg.code, "UNKNOWN_COMMAND")


if __name__ == "__main__":
    unittest.main()
