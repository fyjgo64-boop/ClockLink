"""Separate LAN guest host must never expose desktop admin endpoints or serial internals."""
import http.client
import json
import threading
import unittest
from unittest.mock import patch

from clocklink.mobile_server import MobileServer, network_ips, public_state, qr_svg


class StubSession:
    def __init__(self):
        self.actions = []

    def snapshot(self, *_args):
        return {
            "status": "online", "hint": "测试设备已就绪", "mode": "demo", "session": 1,
            "samples": 7, "port": "COM99", "busy": None, "result": None,
            "events": [{"text": "Private: COM99"}], "info": {"private_key": "secret"},
            "sample": {"index":7, "received_ms":123,"time":"13:04:05", "date":"2026-11-25",
                       "weekday":"三", "temperature":23.1, "temp_valid":True,
                       "rtc_ok":True,"led":False,"raw":"PRIVATE_SERIAL"},
            "alarm": {"hour":7,"minute":30,"enabled":True,"raw":"PRIVATE_ALARM"},
            "control": {"format":24,"flash":2,"ring":0,"led_manual":False,"led_output":False},
            "face": {"index":0,"seconds":0,"manual":True},
            "history": [[1, 123, 23.1]],
        }

    def submit(self, action, value):
        self.actions.append((action,value))


class MobileHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stub = StubSession()
        cls.server = MobileServer(cls.stub, port=0, control=True, host="127.0.0.1")
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(2)

    def request(self, method, path, data=None, headers=None):
        port = self.server.server_port
        conn = http.client.HTTPConnection("127.0.0.1",port,timeout=3)
        head = {"Host": f"localhost:{port}", **(headers or {})}
        if data is not None:
            head.setdefault("Content-Type", "application/json")
            data=json.dumps(data).encode()
        conn.request(method,path,body=data,headers=head)
        response=conn.getresponse()
        status = response.status
        body = response.read()
        hdr=dict(response.getheaders())
        conn.close()
        return status,body,hdr

    def test_mobile_assets_and_state(self):
        status,body,_=self.request("GET", "/m/")
        self.assertEqual(status,200)
        self.assertIn(b'"/m/app.js',body)
        for name in ("style.css","app.js","oled-0.png"):
            status,body,_=self.request("GET", f"/m/{name}")
            self.assertEqual(status,200)
            self.assertTrue(body)
        status,body,_=self.request("GET","/m/api/state")
        self.assertEqual(status,200)
        self.assertNotIn(b"COM99",body)
        self.assertNotIn(b"PRIVATE",body)
        self.assertIn(b'"time": "13:04:05"',body)
        self.assertIn(b'"control_enabled": true',body)

    def test_desktop_admin_is_not_public(self):
        for method,path in (("GET","/api/ports"),("GET","/api/state"),
                            ("POST","/api/connect"),("POST","/api/quit")):
            with self.subTest(path=path):
                status,_,_=self.request(method,path,{} if method=="POST" else None,
                    {"Origin":f"http://localhost:{self.server.server_port}"} if method=="POST" else None)
                self.assertEqual(status,404)

    def test_dns_rebinding_and_origin(self):
        status,_,_=self.request("GET","/m/api/state",headers={"Host":"evil.example"})
        self.assertEqual(status,403)
        status,_,_=self.request("POST","/m/api/pair",{"pin":self.server.pair_pin},
                                {"Origin":"https://evil.example"})
        self.assertEqual(status,403)

    def test_pin_and_action_permission(self):
        origin={"Origin":f"http://localhost:{self.server.server_port}"}
        status,_,_=self.request("POST","/m/api/action",{"action":"sync"},origin)
        self.assertEqual(status,403)
        status,_,_=self.request("POST","/m/api/pair",{"pin":"bad!"},origin)
        self.assertEqual(status,400)
        status,body,_=self.request("POST","/m/api/pair",{"pin":self.server.pair_pin},origin)
        self.assertEqual(status,200)
        token=json.loads(body)["token"]
        headers={**origin,"Authorization":"Bearer "+token}
        status,_,_=self.request("POST","/m/api/action",{"action":"quit"},headers)
        self.assertEqual(status,403)
        status,_,_=self.request("POST","/m/api/action",{"action":"face_select","face":2},headers)
        self.assertEqual(status,202)
        self.assertEqual(self.stub.actions[-1][0],"face_select")

    def test_qr_generator_offline(self):
        svg=qr_svg("http://192.168.137.1:8766/m/")
        self.assertIn(b'<svg',svg)
        self.assertIn(b'path',svg)
        self.assertNotIn(b'http://192.168',svg)

    def test_read_only_server(self):
        readonly=MobileServer(self.stub,0,False,host="127.0.0.1")
        th=threading.Thread(target=readonly.serve_forever,daemon=True);th.start()
        try:
            c=http.client.HTTPConnection("127.0.0.1",readonly.server_port,timeout=3)
            c.request("POST","/m/api/action",body=b'{"action":"sync"}',headers={
                "Host":f"localhost:{readonly.server_port}",
                "Origin":f"http://localhost:{readonly.server_port}",
                "Content-Type":"application/json"})
            response=c.getresponse()
            self.assertEqual(response.status,403)
            c.close()
        finally:
            readonly.shutdown();readonly.server_close();th.join(2)

if __name__ == "__main__": unittest.main()
