"""本地网页资源与 API 权限的轻量回归测试。"""

import http.client
import threading
import unittest

from clocklink.panel_server import PanelServer


class _StubSession:
    def snapshot(self, session, after):
        return {"session": 0, "status": "idle", "history": []}

    def ports(self):
        return {"ports": [], "suggested": None, "serial_available": False}

    def submit(self, name, values):
        raise AssertionError("测试不得向硬件发送指令")


class PanelHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = PanelServer(_StubSession(), 0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def get(self, path, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def test_page_includes_canvas_but_keeps_existing_controls(self):
        status, headers, page = self.get("/")
        self.assertEqual(status, 200)
        self.assertIn(b'id="starfield"', page)
        self.assertIn(b'id="clock-sky"', page)
        self.assertIn(b'id="device-time"', page)
        self.assertIn(b'id="refresh-weather"', page)
        self.assertIn(b'ClockLink', page)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])

    def test_js_css_are_served_without_cache(self):
        for path, marker in (("/panel.js", b"readClockSample"),
                             ("/panel.css", b"#clock-sky")):
            with self.subTest(path=path):
                status, headers, data = self.get(path)
                self.assertEqual(status, 200)
                self.assertIn(marker, data)
                self.assertEqual(headers["Cache-Control"], "no-store")

    def test_share_qr_is_image_loadable_without_api_header(self):
        from unittest.mock import patch
        class Share:
            server_port = 8766
            control_enabled = False
            pair_pin = None
        self.server.share = Share()
        try:
            with patch("clocklink.panel_server.network_ips", return_value=["192.168.137.1"]):
                status, headers, image = self.get("/share/qr?ip=192.168.137.1")
                self.assertEqual(status, 200)
                self.assertEqual(headers["Content-Type"], "image/svg+xml")
                self.assertIn(b"<svg", image)
                status, _, _ = self.get("/api/share")
                self.assertEqual(status, 403)
                status, _, data = self.get("/api/share", {"X-ClockLink-Token": self.server.token})
                self.assertEqual(status, 200)
                self.assertIn(b"192.168.137.1", data)
        finally:
            self.server.share = None

    def test_state_api_requires_token(self):
        status, _, _ = self.get("/api/state")
        self.assertEqual(status, 403)
        status, _, data = self.get("/api/state", {"X-ClockLink-Token": self.server.token})
        self.assertEqual(status, 200)
        self.assertIn(b'"session": 0', data)


if __name__ == "__main__":
    unittest.main()
