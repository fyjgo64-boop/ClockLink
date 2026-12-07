"""在本机回环地址提供仪表台。"""

from __future__ import annotations

import argparse
import errno
import hmac
import json
import secrets
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .courses import MAX_IMPORT_BYTES, CourseSchedule
from .session import COURSE_ACTION, DeviceError, DeviceSession
from .mobile_server import MobileServer, network_ips, qr_svg

ASSETS = Path(__file__).with_name("panel")
STATIC = {"/": ("index.html", "text/html"), "/panel.css": ("panel.css", "text/css"),
          "/panel.js": ("panel.js", "text/javascript"),
          "/courses.js": ("courses.js", "text/javascript"),
          "/oled-art.js": ("oled-art.js", "text/javascript"),
          "/oled-fonts.js": ("oled-fonts.js", "text/javascript"),
          "/alarm-tones.js": ("alarm-tones.js", "text/javascript"),
          "/oled-cn.js": ("oled-cn.js", "text/javascript"),
          "/oled-preview.js": ("oled-preview.js", "text/javascript"),
          **{f"/oled-dial-{i}.png": (f"oled-dial-{i}.png", "image/png") for i in (1, 2)},
          **{f"/oled-{i}.png": (f"oled-{i}.png", "image/png") for i in range(4)}}


class PanelServer(ThreadingHTTPServer):
    def __init__(self, session, port=0, courses=None):
        self.session = session
        self.courses = courses if courses is not None else CourseSchedule()
        self.share = None
        self.share_error = None
        self.token = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), PanelHandler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.url = f"http://{self.authority}"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.allow_reuse_address = False
        super().server_bind()


class PanelHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_args):
        pass

    def _send(self, status, body, content_type, **headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status, body):
        self._send(status, json.dumps(body, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _authorized(self, api=False):
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        token = self.headers.get("X-ClockLink-Token", "")
        valid = host == self.server.authority and origin in (None, self.server.url)
        if valid and (not api or hmac.compare_digest(token.encode("utf-8"), self.server.token.encode("ascii"))):
            return True
        self._json(403, {"error": "请从本机仪表台访问。"})
        return False

    def do_GET(self):
        url = urlsplit(self.path)
        if not self._authorized(api=url.path.startswith("/api/")):
            return
        session = self.server.session
        if url.path in STATIC:
            name, mime = STATIC[url.path]
            data = (ASSETS / name).read_bytes()
            if url.path == "/":
                data = data.replace(b"__CLOCKLINK_TOKEN__", self.server.token.encode("ascii"))
            self._send(200, data, mime if mime.startswith("image/") else f"{mime}; charset=utf-8")
        elif url.path == "/api/share":
            share = self.server.share
            ips = network_ips() if share else []
            self._json(200, {"enabled": bool(share), "port": share.server_port if share else None,
                             "hosts": [{"ip": ip, "url": f"http://{ip}:{share.server_port}/m/"} for ip in ips] if share else [],
                             "control_enabled": share.control_enabled if share else False,
                             "pair_pin": share.pair_pin if share else None,
                             "error": self.server.share_error})
        elif url.path == "/share/qr":
            share = self.server.share
            ip = parse_qs(url.query).get("ip", [""])[0]
            if not share or ip not in network_ips():
                self._json(400, {"error": "请选择当前电脑的局域网地址。"})
                return
            self._send(200, qr_svg(f"http://{ip}:{share.server_port}/m/"), "image/svg+xml")
        elif url.path == "/api/state":
            query = parse_qs(url.query)
            try:
                session_id = int(query.get("session", [0])[0])
                after = int(query.get("after", [0])[0])
            except ValueError:
                self._json(400, {"error": "查询参数无效。"})
                return
            self._json(200, session.snapshot(session_id, after))
        elif url.path == "/api/ports":
            try:
                self._json(200, session.ports())
            except OSError as exc:
                self._json(503, {"error": f"读取系统串口失败：{exc}"})
        elif url.path == "/api/courses":
            try:
                self._json(200, self.server.courses.snapshot())
            except (OSError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
        elif url.path == "/api/csv":
            self._send(200, session.csv_bytes(), "text/csv; charset=utf-8",
                       Content_Disposition='attachment; filename="clocklink.csv"')
        else:
            self._json(404, {"error": "页面不存在。"})

    def do_POST(self):
        if not self._authorized(api=True):
            return
        session = self.server.session
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = 2 * MAX_IMPORT_BYTES + 8192 if self.path == "/api/courses/import" else 1024
            if not 0 < size <= limit:
                raise ValueError("请求长度无效。")
            data = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(data, dict):
                raise ValueError("请求格式无效。")
            if self.path == "/api/connect":
                session.start(data.get("mode"), data.get("device"))
            elif self.path == "/api/disconnect":
                session.disconnect()
            elif self.path == "/api/action":
                session.submit(data.get("action"), data)
            elif self.path == "/api/courses/import":
                self._json(200, self.server.courses.import_schedule(data))
                return
            elif self.path == "/api/courses/sync":
                if data.get("clear") is True:
                    keys = ()
                else:
                    lead = data.get("lead")
                    keys = self.server.courses.alarms(lead)
                    self.server.courses.save_lead(lead)
                session.submit(COURSE_ACTION, {"keys": keys})
            elif self.path == "/api/quit":
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self._json(404, {"error": "操作不存在。"})
                return
        except (ValueError, DeviceError, OSError) as exc:
            self._json(400, {"error": str(exc)})
            return
        self._json(202, {"accepted": True})


def main():
    parser = argparse.ArgumentParser(description="ClockLink 本机仪表台")
    parser.add_argument("--demo", action="store_true", help="启动后打开模拟设备")
    parser.add_argument("--no-share", action="store_true", help="关闭局域网手机端")
    parser.add_argument("--share-port", type=int, default=8766, help="手机端端口，默认 8766")
    parser.add_argument("--allow-mobile-control", action="store_true", help="启用配对码手机控制（默认仅可观看）")
    parser.add_argument("--no-browser", action="store_true", help="只启动本机服务")
    parser.add_argument("--port", type=int, help="本机网页端口，默认优先使用 8765")
    args = parser.parse_args()
    session = DeviceSession()
    try:
        server = PanelServer(session, args.port if args.port is not None else 8765)
    except OSError as exc:
        if args.port is not None or exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10013, 10048):
            raise
        server = PanelServer(session, 0)
    with server:
        mobile = None
        mobile_thread = None
        if not args.no_share:
            try:
                mobile = MobileServer(session, args.share_port, args.allow_mobile_control)
                mobile_thread = threading.Thread(target=mobile.serve_forever, daemon=True)
                mobile_thread.start()
                server.share = mobile
            except OSError as exc:
                server.share_error = str(exc)
                print(f"[手机端] 启动失败：{exc}", flush=True)
        print(f"ClockLink · {server.url}", flush=True)
        if mobile:
            addresses = mobile.hosts()
            print(f"手机端局域网服务已启动（端口 {mobile.server_port}）", flush=True)
            for address in addresses:
                print(f"  手机浏览器：http://{address}:{mobile.server_port}/m/", flush=True)
            if not addresses:
                print("  尚未检测到局域网 IP，请连接 Wi-Fi/开启电脑热点后在网页点击『手机扫码』刷新。", flush=True)
            if mobile.control_enabled:
                print(f"  ★ 本次运行的手机控制码：{mobile.pair_pin} （仅给需要控制设备的人）", flush=True)
            else:
                print("  同学扫码可查看实物数据，不能修改设备；需授权控制请使用 --allow-mobile-control。", flush=True)
        print("退出：网页右上角「退出」或在此按 Ctrl+C。", flush=True)
        session.refresh_weather()
        if args.demo:
            session.start("demo")
        else:
            # 只有一个已知 ClockLink 端口时自动连接；没有/多个则留给用户手选。
            try:
                session.start("serial")
            except DeviceError:
                pass
        if not args.no_browser:
            webbrowser.open(server.url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if mobile:
                mobile.shutdown()
                mobile.server_close()
                if mobile_thread:
                    mobile_thread.join(timeout=2)
            session.close()
    return 0
