"""仪表台连接状态回归测试。实物不可用时用伪终端练完整 pyserial 收发。"""

import csv
import io
import os
import select
import threading
import time
import unittest

from clocklink.link import serial
from clocklink.ports import PortInfo
from clocklink.session import DeviceSession, select_port
from clocklink.simulator import DeviceModel

try:
    import pty
except ImportError:
    pty = None


def candidate(device, serial_number="board-a", known=True):
    vid, pid = (0x1A86, 0x7021) if known else (0xFF00, 1)
    return PortInfo(device=device, vid=vid, pid=pid, serial_number=serial_number)


class PortSelectionTests(unittest.TestCase):
    def test_unique_board_only(self):
        a, b = candidate("COM1"), candidate("COM2", "board-b")
        self.assertEqual(select_port([candidate("COM3", known=False), a]), a)
        self.assertIsNone(select_port([a, b]))

    def test_original_device_reappears_on_new_port(self):
        a = candidate("COM1")
        b = candidate("COM3")
        self.assertEqual(select_port([candidate("COM1", "other"), b], a), b)
        self.assertIsNone(select_port([candidate("COM1", "other")], a))


@unittest.skipUnless(pty and serial, "需要 Unix 伪终端和 pyserial")
class SerialSessionTests(unittest.TestCase):
    def setUp(self):
        self.ports = []
        self.threads = []
        self.session = DeviceSession(enumerate_ports=lambda: list(self.ports))
        self.addCleanup(self._close)

    def _close(self):
        self.session.close()
        for stop, thread, master, slave in self.threads:
            stop.set()
            thread.join(timeout=1)
            os.close(master)
            os.close(slave)

    def add_board(self, silent=False, model=None):
        master, slave = pty.openpty()
        stop = threading.Event()
        silence = threading.Event()
        if silent:
            silence.set()
        if model is None:
            model = DeviceModel()
        commands = []

        def work():
            pending = b""
            while not stop.is_set():
                if not select.select([master], [], [], 0.05)[0]:
                    continue
                data = os.read(master, 512)
                pending += data
                while b"\n" in pending:
                    raw, pending = pending.split(b"\n", 1)
                    command = raw.decode("ascii", errors="ignore").strip()
                    commands.append(command)
                    if silence.is_set():
                        continue
                    for line in model.handle(command):
                        payload = (line + "\r\n").encode("ascii")
                        os.write(master, payload[:4])
                        time.sleep(0.003)
                        os.write(master, payload[4:])

        thread = threading.Thread(target=work, daemon=True)
        self.threads.append((stop, thread, master, slave))
        thread.start()
        port = candidate(os.ttyname(slave))
        self.ports.append(port)
        return port, silence, commands

    def wait_for(self, check, timeout=8):
        expiry = time.monotonic() + timeout
        while time.monotonic() < expiry:
            result = self.session.snapshot()
            if check(result):
                return result
            time.sleep(0.02)
        self.fail(self.session.snapshot())

    def test_no_ack_blocks_mutation_and_reconnects_to_original_board(self):
        old, silence, commands = self.add_board()
        self.session.start("serial", old.device)
        self.wait_for(lambda s: s["status"] == "online")
        silence.set()
        self.ports.clear()
        self.wait_for(lambda s: s["status"] == "retry")
        new, _, _ = self.add_board()
        online = self.wait_for(lambda s: s["status"] == "online" and s["port"] == new.device)
        self.assertEqual(online["session"], 1)
        self.assertNotIn("SETTIME", " ".join(commands))

    def test_operations_and_csv(self):
        port, _, _ = self.add_board()
        self.session.start("serial", port.device)
        self.wait_for(lambda s: s["status"] == "online")
        for action, values in (("led", {"enabled": True}),
                               ("set_alarm", {"hour": 6, "minute": 45}),
                               ("sync", {}), ("keys", {})):
            self.session.submit(action, values)
            result = self.wait_for(lambda s: s["result"] is not None)
            self.assertTrue(result["result"]["ok"], result["result"])
        self.assertEqual(result["alarm"]["hour"], 6)
        self.assertEqual(result["alarm"]["minute"], 45)
        self.assertTrue(result["sample"]["led"])
        csv_rows = list(csv.DictReader(io.StringIO(self.session.csv_bytes().decode("utf-8-sig"))))
        self.assertTrue(csv_rows and all(row["source"] == "serial" for row in csv_rows))

    def test_silent_open_is_not_online(self):
        port, _, commands = self.add_board(silent=True)
        self.session.start("serial", port.device)
        self.wait_for(lambda s: s["status"] == "handshake")
        with self.assertRaisesRegex(RuntimeError, "请先连接设备"):
            self.session.submit("sync", {})
        retry = self.wait_for(lambda s: s["status"] == "retry")
        self.assertIn("无应答", retry["hint"])
        self.assertEqual(commands, ["PING"] * 3)

    def test_legacy_firmware_hides_enhanced_actions_but_accepts_led(self):
        class LegacyModel(DeviceModel):
            def info_line(self):
                return "INFO,FW=1.1,BAUD=115200"
        port, _, commands = self.add_board(model=LegacyModel())
        self.session.start("serial", port.device)
        result = self.wait_for(lambda s: s["status"] == "online")
        self.assertIsNone(result["control"])
        with self.assertRaisesRegex(RuntimeError, "需要 ClockLink 1.2"):
            self.session.submit("test_alarm", {})
        self.session.submit("led", {"enabled": True})
        result = self.wait_for(lambda s: s["result"] is not None)
        self.assertTrue(result["result"]["ok"])
        self.assertNotIn("STATUS", commands)

    def test_control_readbacks_and_manual_led_restore(self):
        port, _, commands = self.add_board()
        self.session.start("serial", port.device)
        self.wait_for(lambda s: s["status"] == "online")
        for action, values in (("check_link", {}), ("alarm_flash", {"flash": 0}),
                               ("display_format", {"format": 24}), ("led", {"enabled": True}),
                               ("test_alarm", {})):
            self.session.submit(action, values)
            result = self.wait_for(lambda s: s["result"] is not None)
            self.assertTrue(result["result"]["ok"], result)
        self.assertEqual(result["control"]["ring"], 2)
        self.assertFalse(result["control"]["led_output"])
        self.assertTrue(result["control"]["led_manual"])
        self.assertEqual(result["control"]["format"], 24)
        self.session.submit("stop_alarm", {})
        result = self.wait_for(lambda s: s["result"] is not None)
        self.assertTrue(result["result"]["ok"])
        self.assertEqual(result["control"]["ring"], 0)
        self.assertTrue(result["control"]["led_output"])
        self.assertIn("ALARM TEST", commands)


    def test_face_controls_read_back_over_virtual_serial(self):
        port, _, commands = self.add_board()
        self.session.start("serial", port.device)
        result = self.wait_for(lambda s: s["status"] == "online" and s["face"] is not None)
        self.assertEqual(result["face"], {"index": 0, "seconds": 0, "manual": False})
        for action, values in (("face_select", {"face": 2}), ("face_auto", {"seconds": 20}),
                               ("time_live", {})):
            self.session.submit(action, values)
            result = self.wait_for(lambda s: s["result"] is not None)
            self.assertTrue(result["result"]["ok"], result)
        self.assertEqual(result["face"], {"index": 2, "seconds": 20, "manual": False})
        for cmd in ("FACE GET", "FACE SET 2", "FACE AUTO 20", "TIME LIVE"):
            self.assertIn(cmd, commands)
    