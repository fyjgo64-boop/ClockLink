"""Offline classroom H5: read-only by default, paired controls on a separate LAN port.

Never publish the desktop panel's privileged endpoints on the LAN.
"""
from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
import socket
import subprocess
import threading
import time
from collections import defaultdict, deque
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

MOBILE = Path(__file__).with_name("mobile")
MOBILE_STATIC = {
    "/m/": ("index.html", "text/html"),
    "/m/style.css": ("style.css", "text/css"),
    "/m/app.js": ("app.js", "text/javascript"),
    **{f"/m/oled-{n}.png": (f"oled-{n}.png", "image/png") for n in range(3)},
}
CONTROLS = frozenset({"sync", "set_alarm", "alarm_enabled", "stop_alarm",
                      "face_select", "face_auto", "led", "display_format"})


def network_ips():
    """Find local IPv4s, caching for ten seconds to avoid many ipconfig processes."""
    return list(_network_ips_cached(int(time.monotonic() // 10)))


@lru_cache(maxsize=3)
def _network_ips_cached(_slot):
    """Find routable RFC1918 IPv4 addresses, including offline Windows hotspots."""
    results = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            results.add(info[4][0])
    except OSError:
        pass
    try:
        # No packet is transmitted; this only asks the local OS for its route.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))
            results.add(sock.getsockname()[0])
    except OSError:
        pass
    if __import__("sys").platform == "win32":
        import re
        try:
            output = subprocess.run(["ipconfig"], capture_output=True,
                                    timeout=3, check=False).stdout.decode("gbk", errors="replace")
            for line in output.splitlines():
                if "IPv4" in line:
                    results.update(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", line))
        except (OSError, subprocess.TimeoutExpired):
            pass
    def good(value):
        try:
            ip = ipaddress.IPv4Address(value)
            return (ip in ipaddress.IPv4Network("10.0.0.0/8") or
                    ip in ipaddress.IPv4Network("172.16.0.0/12") or
                    ip in ipaddress.IPv4Network("192.168.0.0/16"))
        except ipaddress.AddressValueError:
            return False
    return tuple(sorted((value for value in results if good(value)),
                  key=lambda x: (0 if x.startswith("192.168.137.") else 1, x)))


def qr_svg(url):
    """Generate an offline QR code. No browser CDN or cloud API required."""
    import qrcode
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    rows = qr.get_matrix()
    count = len(rows)
    cells = "".join(f"M{col},{row}h1v1h-1z" for row, line in enumerate(rows)
                    for col, filled in enumerate(line) if filled)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {count} {count}" '
            f'width="320" height="320" shape-rendering="crispEdges">'
            f'<path fill="white" d="M0,0h{count}v{count}H0z"/>'
            f'<path fill="#12213a" d="{cells}"/></svg>').encode("ascii")


def public_state(session):
    raw = session.snapshot()
    sample = raw.get("sample")
    alarm = raw.get("alarm")
    control = raw.get("control")
    face = raw.get("face")
    return {
        "status": raw.get("status", "idle"),
        "mode": raw.get("mode"),
        "hint": raw.get("hint", ""),
        "sample": {key: sample.get(key) for key in
                   ("index", "received_ms", "time", "date", "weekday", "temperature", "temp_valid", "rtc_ok", "led")}
                  if isinstance(sample, dict) else None,
        "alarm": {k: alarm.get(k) for k in ("hour", "minute", "enabled", "ringing", "time_text")}
                 if isinstance(alarm, dict) else None,
        "alarm_supported": raw.get("alarm_supported"),
        "control": {k: control.get(k) for k in ("format", "led_manual", "led_output", "ring", "flash")}
                   if isinstance(control, dict) else None,
        "face": {k: face.get(k) for k in ("index", "seconds", "manual")}
                if isinstance(face, dict) else None,
        "history": raw.get("history", [])[-120:],
        "busy": raw.get("busy"),
        "result": raw.get("result"),
        "session": raw.get("session", 0),
        "samples": raw.get("samples", 0),
    }


class MobileServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, session, port=8766, control=False, host="0.0.0.0"):
        self.session = session
        self.control_enabled = bool(control)
        self.pair_pin = f"{secrets.randbelow(1000000):06d}" if control else None
        self._guard = threading.Lock()
        self._attempts = defaultdict(deque)
        self._actions = defaultdict(deque)
        self._tokens = {}
        super().__init__((host, port), MobileHandler)

    def hosts(self):
        return network_ips()

    def authorize_token(self, token):
        if not self.control_enabled or not token:
            return False
        with self._guard:
            now = time.monotonic()
            expiry = self._tokens.get(token, 0)
            if expiry <= now:
                self._tokens.pop(token, None)
                return False
            return True

    def pair(self, ip, supplied):
        with self._guard:
            now = time.monotonic()
            attempts = self._attempts[ip]
            while attempts and now - attempts[0] > 900:
                attempts.popleft()
            if len(attempts) >= 5:
                return "locked", None
            if not self.control_enabled or not hmac.compare_digest(str(supplied), self.pair_pin or ""):
                attempts.append(now)
                return "bad", None
            attempts.clear()
            token = secrets.token_urlsafe(32)
            self._tokens[token] = now + 3600
            return "ok", token

    def may_act(self, ip):
        with self._guard:
            now = time.monotonic()
            actions = self._actions[ip]
            while actions and now - actions[0] > 60:
                actions.popleft()
            if len(actions) >= 20 or (actions and now - actions[-1] < .65):
                return False
            actions.append(now)
            return True


class MobileHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *_args):
        pass

    def _send(self, status, body, mime, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self'; script-src 'self'; connect-src 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, value):
        self._send(code, json.dumps(value, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _permit(self, modifying=False):
        # The guest server is for trusted classroom/hotspot networks, not the internet.
        try:
            peer = ipaddress.IPv4Address(self.client_address[0])
            allowed_peer = peer.is_loopback or any(peer in ipaddress.IPv4Network(net) for net in
                                                    ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
        except ipaddress.AddressValueError:
            allowed_peer = False
        host = self.headers.get("Host", "")
        acceptable = {f"{ip}:{self.server.server_port}" for ip in self.server.hosts()}
        acceptable.update({f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"})
        if not allowed_peer or host not in acceptable:
            self._json(403, {"error": "仅允许本地局域网访问。"})
            return False
        if modifying and self.headers.get("Origin") != f"http://{host}":
            self._json(403, {"error": "请求来源不合法。"})
            return False
        return True

    def do_GET(self):
        url = urlsplit(self.path)
        if not self._permit():
            return
        if url.path in ("/", "/m"):
            self._send(302, b"", "text/plain", {"Location": "/m/"})
        elif url.path in MOBILE_STATIC:
            filename, mimetype = MOBILE_STATIC[url.path]
            self._send(200, (MOBILE / filename).read_bytes(),
                       mimetype if mimetype.startswith("image/") else f"{mimetype}; charset=utf-8")
        elif url.path == "/m/api/state":
            body = public_state(self.server.session)
            body["control_enabled"] = self.server.control_enabled
            self._json(200, body)
        else:
            self._json(404, {"error": "页面不存在。"})

    def do_POST(self):
        url = urlsplit(self.path)
        if not self._permit(modifying=True):
            return
        try:
            if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise ValueError("只接受 JSON。")
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError("请求大小无效。")
            payload = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("请求格式无效。")
        except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
            return
        if url.path == "/m/api/pair":
            supplied = payload.get("pin", "")
            if not isinstance(supplied, str) or len(supplied) != 6 or not supplied.isascii() or not supplied.isdigit():
                self._json(400, {"error": "请输入 6 位控制码。"})
                return
            outcome, token = self.server.pair(self.client_address[0], supplied)
            if outcome != "ok":
                self._json(429 if outcome == "locked" else 403,
                           {"error": "错误次数过多，请 15 分钟后重试。" if outcome == "locked" else "控制码不正确。"})
                return
            self._json(200, {"token": token, "expires_in": 3600})
        elif url.path == "/m/api/action":
            auth = self.headers.get("Authorization", "")
            token = auth[7:] if auth.startswith("Bearer ") else ""
            if not self.server.authorize_token(token):
                self._json(403, {"error": "无控制权限，请重新配对。"})
                return
            action = payload.get("action")
            if action not in CONTROLS:
                self._json(403, {"error": "该操作仅限电脑端。"})
                return
            if not self.server.may_act(self.client_address[0]):
                self._json(429, {"error": "操作过于频繁。"})
                return
            try:
                self.server.session.submit(action, payload)
            except (ValueError, RuntimeError, OSError) as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(202, {"accepted": True})
        else:
            self._json(404, {"error": "操作不存在。"})
