"""ClockLink 仪表台的串口会话。设备读写由一个后台线程串行执行。"""

from __future__ import annotations

import csv
import datetime as dt
import io
import queue
import threading
import time
from collections import deque
from dataclasses import asdict

from . import protocol as p
from .font_catalog import FONT_NAMES
from .alarm_tones import TONE_NAMES
from .course_flash import CAPACITY as COURSE_CAPACITY, active_slot, write_schedule
from .courses import beijing_now
from .link import LinkError, SerialLink, TcpLink, serial
from .ports import list_ports_info
from .simulator import DeviceModel, SimulatorServer
from .weather import WEATHER_KIND_MAX, fetch_daily, fetch_or_cache


class NoReply(LinkError):
    pass


class DeviceError(RuntimeError):
    pass


def select_port(ports, previous=None):
    """按已连接设备的 USB 序列号重找串口，避免替换设备时误连。"""
    if previous is not None:
        if previous.serial_number and previous.vid_pid:
            matches = [
                port for port in ports
                if (port.vid_pid, port.serial_number) == (previous.vid_pid, previous.serial_number)
            ]
            if len(matches) == 1:
                return matches[0]
            return next((port for port in matches if port.device == previous.device), None)
        return next((port for port in ports if (
            port.device == previous.device and port.vid_pid == previous.vid_pid
        )), None)
    matches = [port for port in ports if port.is_known_clocklink]
    return matches[0] if len(matches) == 1 else None


ALARM_COUNT = 5  # 与固件 LOCAL_ALARM_COUNT 一致
CONTROL_ACTIONS = ("alarm_flash", "test_alarm", "display_format")
FACE_ACTIONS = ("face_select", "face_auto", "time_live")
COURSE_ACTION = "course_schedule"
DIAL_NAMES = ("经典翻页", "信息窗", "三针石英")


class DeviceSession:
    def __init__(self, enumerate_ports=list_ports_info, serial_link=SerialLink):
        self.enumerate_ports = enumerate_ports
        self.serial_link = serial_link
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._commands = queue.Queue(maxsize=1)
        self._worker = None
        self._link = self._simulator = None
        self._weather_busy = False
        self._weather_timer = None
        self._records = deque(maxlen=3600)
        self._logs = deque(maxlen=24)
        self._state = {
            "status": "idle", "hint": "插好 USB 数据线后，连接电子钟。",
            "mode": None, "port": None, "sample": None, "alarm": None, "alarms": [],
            "alarm_supported": None, "control": None, "face": None, "font": None, "tone": None,
            "dial": None, "english": False, "info": {}, "bad_frames": 0,
            "busy": None, "result": None, "session": 0, "samples": 0,
            "weather": None, "weather_error": None,
            "course_count": None,
        }

    def _update(self, **values):
        with self._lock:
            self._state.update(values)

    def _log(self, text, level="info"):
        with self._lock:
            self._logs.append({"time": dt.datetime.now().strftime("%H:%M:%S"), "text": text,
                               "level": level})

    def snapshot(self, history_session=None, history_after=None):
        with self._lock:
            state = dict(self._state)
            state["events"] = list(self._logs)
            records = list(self._records)[-120:]
            if history_session == state["session"] and history_after is not None:
                records = [row for row in records if row["index"] > history_after]
            state["history"] = [
                [row["index"], row["received_ms"], row["temperature"]] for row in records
            ]
            return state

    def refresh_weather(self):
        with self._lock:
            if self._weather_busy:
                return
            self._weather_busy = True

        def work():
            weather = fetch_or_cache()
            days = fetch_daily() if weather is not None else None
            if weather is None:
                with self._lock:
                    self._weather_busy = False
                    self._state["weather_error"] = "天气获取失败，且没有缓存。"
                    self._schedule_weather()
                return
            data = {
                "area": weather.area, "temp_c": weather.temp_c,
                "humidity": weather.humidity, "desc": weather.desc,
                "kind": weather.kind, "code": weather.code,
                "line": weather.line, "age_text": weather.age_text,
                "fetched_at": weather.fetched_at, "aqi": weather.aqi, "days": days,
            }
            with self._lock:
                self._weather_busy = False
                self._state["weather"] = data
                self._state["weather_error"] = None
            try:
                self.submit("weather", self._weather_values(data))
            except (DeviceError, ValueError):
                pass
            self._schedule_weather()

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _weather_values(data):
        return {"temperature": data["temp_c"], "humidity": data["humidity"],
                "kind": data.get("kind", 0), "fetched_at": data["fetched_at"],
                "aqi": data.get("aqi"), "days": data.get("days")}

    def _schedule_weather(self):
        with self._lock:
            if self._weather_timer is not None:
                self._weather_timer.cancel()
                self._weather_timer = None
            if self._stop.is_set():
                return
            timer = threading.Timer(600.0, self.refresh_weather)
            timer.daemon = True
            self._weather_timer = timer
            timer.start()

    def ports(self):
        ports = self.enumerate_ports()
        return {
            "serial_available": serial is not None,
            "suggested": selected.device if (selected := select_port(ports)) else None,
            "ports": [dict(asdict(port), label=port.label, known=port.is_known_clocklink)
                      for port in ports],
        }

    def start(self, mode, device=None):
        if mode not in ("serial", "demo"):
            raise ValueError("连接类型无效。")
        selected = None
        if mode == "serial":
            ports = self.enumerate_ports()
            selected = next((port for port in ports if port.device == device), None) if device else select_port(ports)
            if not selected:
                raise DeviceError("请选择电子钟的串口。若列表为空，请检查 USB 数据线。")
        with self._lock:
            if self._worker and self._worker.is_alive():
                raise DeviceError("请先断开当前连接。")
            self._stop.clear()
            self._records.clear()
            self._logs.clear()
            self._update(mode=mode, status="opening", hint="正在打开连接…",
                         port=selected.device if selected else None, sample=None, alarm=None,
                         alarm_supported=None, control=None, face=None, font=None, tone=None, dial=None,
                         english=False, info={}, bad_frames=0, busy=None, result=None,
                         session=self._state["session"] + 1, samples=0, course_count=None)
            self._worker = threading.Thread(target=self._run, args=(mode, selected), daemon=True)
            self._worker.start()

    def disconnect(self):
        with self._lock:
            if self._state["status"] in ("idle", "stopping"):
                return
            if not self._worker or not self._worker.is_alive():
                self._offline()
                return
            self._update(status="stopping", hint="正在关闭连接…")
            self._stop.set()

    def close(self):
        self.disconnect()
        if self._worker:
            self._worker.join(timeout=4)
        with self._lock:
            if self._weather_timer is not None:
                self._weather_timer.cancel()
                self._weather_timer = None

    def submit(self, action, values):
        if action not in ("sync", "led", "set_alarm", "alarm_enabled", "stop_alarm",
                          "weather", "weather_refresh", "keys", "read", "check_link", "font_select", "tone_select", "dial_select",
                          COURSE_ACTION, *CONTROL_ACTIONS, *FACE_ACTIONS):
            raise ValueError("操作无效。")
        if action == COURSE_ACTION:
            keys = values.get("keys")
            if not isinstance(keys, tuple) or len(keys) > COURSE_CAPACITY:
                raise ValueError("请从课表窗口下载或清除提醒。")
        if action in ("set_alarm", "weather"):
            pair = ("hour", "minute") if action == "set_alarm" else ("temperature", "humidity")
            bounds = ((0, 23), (0, 59)) if action == "set_alarm" else ((-40, 60), (0, 100))
            if any(type(values.get(key)) is not int or not low <= values[key] <= high
                   for key, (low, high) in zip(pair, bounds)):
                raise ValueError("输入超出有效范围。")
        if action in ("led", "alarm_enabled") and type(values.get("enabled")) is not bool:
            raise ValueError("开关值无效。")
        if action in ("set_alarm", "alarm_enabled") and values.get("index") is not None and (type(values.get("index")) is not int or not 0 <= values.get("index") < 5):
            raise DeviceError("闹钟序号只能是 0-4。")
        if action == "alarm_flash" and (type(values.get("flash")) is not int or values["flash"] not in range(4)):
            raise ValueError("请选择有效的提醒灯模式。")
        if action == "display_format" and (type(values.get("format")) is not int or values["format"] not in (12, 24)):
            raise ValueError("请选择 12 或 24 小时制。")
        if action == "face_select" and (type(values.get("face")) is not int or not 0 <= values["face"] <= 2):
            raise ValueError("表盘编号无效。")
        if action == "face_auto" and (type(values.get("seconds")) is not int or values["seconds"] not in (0, 5, 10, 20)):
            raise ValueError("请选择有效的轮播间隔。")
        if action == "dial_select" and (type(values.get("dial")) is not int or values["dial"] not in range(len(DIAL_NAMES))):
            raise ValueError("主表盘样式无效。")
        if action == "font_select" and (type(values.get("font")) is not int or values["font"] not in range(len(FONT_NAMES))):
            raise ValueError("请选择有效的 OLED 数字字体。")
        if action == "tone_select" and (type(values.get("tone")) is not int or values["tone"] not in range(len(TONE_NAMES))):
            raise ValueError("请选择有效的闹钟铃声。")
        if action == "weather" and (type(values.get("kind", 0)) is not int or
                                    not 0 <= values.get("kind", 0) <= WEATHER_KIND_MAX):
            raise ValueError("天气类型无效。")
        with self._lock:
            if self._state["status"] != "online":
                raise DeviceError("请先连接设备。")
            if self._state["busy"]:
                raise DeviceError("正在等上一条操作的回读。")
            if action in ("set_alarm", "alarm_enabled", "stop_alarm") and not self._state["alarm_supported"]:
                raise DeviceError("当前固件没有应答闹钟命令。")
            if action in CONTROL_ACTIONS and self._state["info"].get("CTL") != "1":
                raise DeviceError("此功能需要 ClockLink 1.2 固件。")
            if action in FACE_ACTIONS and self._state["info"].get("FACE") != "1":
                raise DeviceError("表盘控制需要 ClockLink 1.4 固件。")
            if action == COURSE_ACTION and self._state["info"].get("SCHED") != "1":
                raise DeviceError("板卡需要支持课表的固件和可用的 W25Q16。")
            if action == "font_select" and values["font"] >= self._font_count():
                raise DeviceError("当前固件未提供该字体，请更新固件。")
            if action == "tone_select" and self._state["info"].get("TONES") != str(len(TONE_NAMES)):
                raise DeviceError("板载铃声设置需要新版固件。")
            if action == "dial_select" and self._state["info"].get("DIALS") != str(len(DIAL_NAMES)):
                raise DeviceError("主表盘切换需要新版固件。")
            self._commands.put_nowait((action, values))
            self._update(busy=action, result=None)

    def csv_bytes(self):
        with self._lock:
            rows = list(self._records)
            mode = self._state["mode"]
        out = io.StringIO(newline="")
        writer = csv.writer(out)
        writer.writerow(["source", "received_at", "device_time", "temperature_c",
                         "temp_valid", "rtc_ok", "led2", "raw"])
        for row in rows:
            writer.writerow([mode, row["received_at"], row["device_time"], row["temperature"],
                             int(row["temp_valid"]), int(row["rtc_ok"]), int(row["led"]), row["raw"]])
        return out.getvalue().encode("utf-8-sig")

    def _offline(self):
        self._update(status="idle", port=None, hint="连接已断开。选择串口即可重新连接。",
                     sample=None, alarm=None, alarm_supported=None, control=None, face=None, font=None, tone=None,
                     dial=None, english=False, info={}, busy=None, course_count=None)
        self._log("已断开连接。")

    def _run(self, mode, selected):
        port = selected
        retry = 0
        attempt_delay = (1, 2, 4, 5)
        try:
            if mode == "demo":
                self._simulator = SimulatorServer(port=0, model=DeviceModel())
                demo_port = self._simulator.start()
            while not self._stop.is_set():
                if retry:
                    if self._stop.wait(attempt_delay[min(retry - 1, len(attempt_delay) - 1)]):
                        break
                    try:
                        port = select_port(self.enumerate_ports(), selected)
                    except OSError as exc:
                        self._log(str(exc), "error")
                        continue
                    if port is None:
                        self._update(hint="等待原设备重新枚举。若 COM 号已变且无法识别，请断开后手动选择。")
                        continue
                try:
                    self._incoming = queue.Queue(maxsize=256)
                    inbox = self._incoming

                    def incoming(line):
                        try:
                            inbox.put_nowait(line)
                        except queue.Full:
                            pass

                    self._link = (TcpLink(port=demo_port, on_line=incoming) if mode == "demo"
                                  else self.serial_link(port.device, on_line=incoming))
                    self._update(status="opening", port=port.device if port else None,
                                 hint="正在打开串口…" if port else "正在启动模拟设备…")
                    self._link.open()
                    self._update(status="handshake", hint="连接已打开，正在等待 STM32 应答…")
                    self._handshake()
                    retry = 0
                    self._poll()
                except (LinkError, OSError) as exc:
                    if self._stop.is_set():
                        break
                    self._clear_operation()
                    self._log(str(exc), "error")
                    if mode == "demo" or (retry == 0 and self._state["status"] == "opening"):
                        self._update(status="failed", hint=f"打开失败：{exc}。检查串口是否被占用。")
                        return
                    retry += 1
                    status = self._state["status"]
                    if status == "handshake" and str(exc).startswith("PING"):
                        hint = ("COM 已打开，STM32 无应答。请确认 OLED 在走秒，关闭调试暂停；"
                                "如果刚烧录或复位，给整板断电再接回。")
                    elif status == "handshake":
                        hint = f"握手未完成 · {exc}。可在联调记录中查看具体响应。"
                    else:
                        hint = "设备已掉线，正在寻找原串口。"
                    self._update(status="retry", hint=hint, sample=None, alarm=None,
                                 alarm_supported=None, control=None, face=None, font=None, tone=None,
                                 dial=None, english=False, info={}, course_count=None)
                finally:
                    if self._link:
                        self._link.close()
                        self._link = None
        finally:
            if self._simulator:
                self._simulator.stop()
                self._simulator = None
            self._clear_operation()
            if self._stop.is_set():
                self._offline()

    def _clear_operation(self):
        with self._lock:
            try:
                self._commands.get_nowait()
            except queue.Empty:
                pass
            if self._state["busy"]:
                self._update(busy=None, result={"ok": False, "text": "连接已中断，操作结果无法确认。",
                                               "action": self._state["busy"]})

    def _request(self, command, accepts, timeout=0.65):
        if self._stop.is_set():
            raise LinkError("正在断开连接。")
        # 每次建立新的请求边界，丢弃上一个请求留下的已接收帧。
        for _ in range(self._incoming.maxsize):
            try:
                self._incoming.get_nowait()
            except queue.Empty:
                break
        self._link.write_line(command)
        expires = time.monotonic() + timeout
        while (remaining := expires - time.monotonic()) > 0:
            if self._stop.is_set() or not self._link.is_open:
                raise LinkError(self._link.last_error or "设备连接已关闭。")
            try:
                line = self._incoming.get(timeout=min(0.10, remaining))
            except queue.Empty:
                continue
            try:
                message = p.parse_line(line)
            except p.ProtocolError:
                with self._lock:
                    self._state["bad_frames"] += 1
                continue
            if isinstance(message, p.ErrorMessage):
                raise DeviceError(f"设备拒绝命令 {command} · {message.code}")
            if accepts(message):
                return message
        raise NoReply(f"{command} 未收到应答")

    def _ack(self, command, *parts):
        return self._request(command, lambda message: isinstance(message, p.OkMessage)
                             and message.parts == parts)

    def _course_flash(self, op, address, argument=""):
        command = f"SCH {op} {address:06X}{argument}"

        def matches(message):
            return (isinstance(message, p.OkMessage) and message.parts[:2] == ("EXT", op)
                    and len(message.parts) == (3 if op == "R" else 2))

        for attempt in range(3):
            try:
                return self._request(command, matches, timeout=0.85)
            except (DeviceError, NoReply) as exc:
                if attempt == 2 or (isinstance(exc, DeviceError) and not str(exc).endswith("EXT_IO")):
                    raise
                if self._stop.wait(0.04):
                    raise LinkError("正在断开连接。") from exc

    def _read_course_bytes(self, address, size):
        reply = self._course_flash("R", address, f" {size:02X}")
        try:
            data = bytes.fromhex(reply.parts[2])
        except ValueError as exc:
            raise DeviceError("板卡返回了无效的课表数据。") from exc
        if len(data) != size:
            raise DeviceError("板卡课表回读长度不一致。")
        return data

    def _read_course_count(self):
        try:
            active = active_slot(self._read_course_bytes)
            self._update(course_count=active[1] if active else 0)
        except (DeviceError, NoReply):
            self._update(course_count=None)

    def _weather_kind(self, kind):
        if self._state["info"].get("WXK") == str(WEATHER_KIND_MAX):
            return kind
        return {7: 2, 8: 1, 9: 2}.get(kind, kind)

    def _push_forecast(self, days):
        """把 7 天预报逐条写进板载 Flash；失败不影响当前天气的推送。"""
        if not days:
            return
        try:
            for i, day in enumerate(days[:7], start=1):
                kind = self._weather_kind(day["kind"])
                self._ack(f"WXD {i} {day['low']} {day['high']} {kind} {day['humidity']}",
                          "WXD", str(i))
            self._ack("WXCOMMIT", "WXCOMMIT")
        except (DeviceError, NoReply):
            pass

    def _ack_alarm(self, command, expected_last: str):
        """ALARM 回执可能是 OK,ALARM,hh:mm（旧）或 OK,ALARM,n,hh:mm（新），按末字段比对。"""
        return self._request(command, lambda message: isinstance(message, p.OkMessage)
                             and bool(message.parts) and message.parts[0] == "ALARM"
                             and message.parts[-1] == expected_last)

    def _handshake(self):
        for _ in range(3):
            try:
                self._ack(p.cmd_ping(), "PONG", p.PROTOCOL_NAME)
                break
            except (NoReply, DeviceError):
                if self._stop.wait(0.18):
                    raise LinkError("正在断开连接。")
        else:
            raise NoReply("PING 无 ClockLink 应答")
        # 结束前一个工具可能遗留的主动上报，后续每条 DATA 对应一次 GET。
        try:
            self._ack(p.cmd_stream(False), "STREAM", "0")
            self._read_sample()
        except DeviceError as exc:
            raise LinkError(str(exc)) from exc
        try:
            info = self._request(p.cmd_info(), lambda msg: isinstance(msg, p.InfoMessage))
        except (DeviceError, NoReply):
            self._log("固件信息暂不可用。")
        else:
            self._update(info=info.fields)
        self._read_alarm()
        self._read_control()
        self._read_face()
        self._read_font()
        self._read_tone()
        self._read_dial()
        if self._state["info"].get("SCHED") == "1":
            self._read_course_count()
        self._update(status="online", hint="握手通过，设备数据每秒刷新。")
        self._log("握手通过，已收到首帧设备数据。", "success")
        weather = self._state.get("weather")
        if weather:
            try:
                self._perform("weather", self._weather_values(weather))
            except (DeviceError, NoReply):
                pass

    def _read_sample(self):
        message = self._request(p.cmd_get(), lambda msg: isinstance(msg, p.SampleMessage))
        sample = message.sample
        stamp = dt.datetime.now().astimezone()
        with self._lock:
            index = self._state["samples"] + 1
            data = {
                "index": index, "received_at": stamp.isoformat(timespec="milliseconds"),
                "received_ms": int(stamp.timestamp() * 1000),
                "device_time": sample.device_time.isoformat(), "date": sample.date_text,
                "time": sample.time_text, "weekday": sample.weekday_cn,
                "temperature": sample.temp_c, "temp_valid": sample.temp_valid,
                "rtc_ok": sample.rtc_ok, "led": sample.led, "raw": sample.raw,
            }
            self._records.append(data)
            self._update(sample=data, samples=index)
        return sample

    def _read_alarm(self):
        """读取全部闹钟（新固件）/单组（旧固件），统一成 alarms 列表 + 首组摘要。"""
        try:
            message = self._request(
                p.cmd_alarm_get(),
                lambda msg: isinstance(msg, (p.AlarmMessage, p.AlarmListMessage)),
            )
        except (DeviceError, NoReply) as exc:
            self._update(alarm=None, alarms=[])
            if isinstance(exc, DeviceError) and "UNKNOWN_COMMAND" in str(exc):
                self._update(alarm_supported=False)
            return None
        if isinstance(message, p.AlarmListMessage):
            alarms = [asdict(a) for a in message.alarms]
        else:
            alarms = [asdict(message)]
        # 时钟表盘预览用：显示第一组已开启的闹钟，都没有就显示第一组
        first = next((a for a in alarms if a["enabled"]), alarms[0] if alarms else None)
        self._update(alarm=first, alarms=alarms, alarm_supported=True)
        return message

    def _read_face(self):
        if self._state["info"].get("FACE") != "1":
            return None
        browse = self._state["info"].get("BROWSE") == "1"
        try:
            message = self._request("FACE GET+" if browse else "FACE GET",
                                    lambda msg: isinstance(msg, p.OkMessage) and msg.kind == "FACE_STATE")
            face, interval, manual, *position = map(int, message.parts[1:])
            if face not in range(3) or interval not in (0, 5, 10, 20) or manual not in (0, 1):
                raise ValueError
            result = {"index": face, "seconds": interval, "manual": bool(manual)}
            if browse:
                alarm, day = position
                if alarm not in range(ALARM_COUNT) or day not in range(8):
                    raise ValueError
                result.update(alarm_index=alarm, forecast_day=day)
            elif position:
                raise ValueError
        except (DeviceError, NoReply, ValueError):
            self._update(face=None)
            return None
        self._update(face=result)
        return result

    def _read_control(self):
        if self._state["info"].get("CTL") != "1":
            return None
        try:
            control = self._request("STATUS", lambda msg: isinstance(msg, p.ControlStatus))
        except (DeviceError, NoReply):
            self._update(control=None, face=None)
            return None
        self._update(control=asdict(control))
        return control

    def _font_count(self):
        count = self._state["info"].get("FONTS")
        return int(count) if count in ("9", str(len(FONT_NAMES))) else 0

    def _read_font(self):
        count = self._font_count()
        if not count:
            return None
        try:
            message = self._request("FONT GET", lambda msg: isinstance(msg, p.OkMessage) and msg.kind == "FONT")
            index, = map(int, message.parts[1:])
            if index not in range(count):
                raise ValueError
        except (DeviceError, NoReply, ValueError):
            self._update(font=None)
            return None
        self._update(font=index)
        return index

    def _read_tone(self):
        if self._state["info"].get("TONES") != str(len(TONE_NAMES)):
            return None
        try:
            message = self._request("TONE GET", lambda msg: isinstance(msg, p.OkMessage) and msg.kind == "TONE")
            index, = map(int, message.parts[1:])
            if index not in range(len(TONE_NAMES)):
                raise ValueError
        except (DeviceError, NoReply, ValueError):
            self._update(tone=None)
            return None
        self._update(tone=index)
        return index

    def _read_dial(self):
        if self._state["info"].get("DIALS") != str(len(DIAL_NAMES)):
            return None
        try:
            message = self._request("DIAL GET", lambda value: isinstance(value, p.OkMessage) and value.kind == "DIAL")
            index, english = map(int, message.parts[1:])
            if index not in range(len(DIAL_NAMES)) or english not in (0, 1):
                return None
        except (DeviceError, NoReply, ValueError):
            return None
        self._update(dial=index, english=bool(english))
        return index

    def _poll(self):
        next_data = time.monotonic() + 1
        next_alarm = time.monotonic() + 2
        missed = 0
        while not self._stop.is_set():
            if not self._link.is_open:
                raise LinkError(self._link.last_error or "设备连接已关闭。")
            try:
                action, values = self._commands.get(timeout=0.12)
            except queue.Empty:
                pass
            else:
                try:
                    result = self._perform(action, values)
                except (DeviceError, NoReply, ValueError) as exc:
                    message = str(exc)
                    self._update(busy=None, result={"ok": False, "text": message, "action": action})
                    self._log(message, "error")
                else:
                    self._update(busy=None, result={"ok": True, "text": result, "action": action})
                    self._log(result, "success")
            if time.monotonic() >= next_data:
                try:
                    self._read_sample()
                except (DeviceError, NoReply) as exc:
                    missed += 1
                    if missed == 1:
                        self._update(hint="设备应答变慢，正在重新读取…", sample=None, control=None, face=None)
                    if missed >= 3:
                        raise NoReply(f"连续三次读取失败 · {exc}") from exc
                else:
                    if missed:
                        self._update(hint="数据已恢复，设备数据每秒刷新。")
                    missed = 0
                    self._read_control()
                    self._read_face()
                    self._read_dial()
                next_data = time.monotonic() + (0.35 if missed else 0.92)
            if time.monotonic() >= next_alarm and missed == 0:
                if self._state["alarm_supported"] is not False:
                    self._read_alarm()
                next_alarm = time.monotonic() + 3

    def _perform(self, action, values):
        if action == COURSE_ACTION:
            keys = values["keys"]
            if keys:
                sample = self._read_sample()
                if (not sample.rtc_ok or (self._state.get("face") or {}).get("manual")
                        or abs((sample.device_time - beijing_now()).total_seconds()) > 90):
                    raise DeviceError("请先将板卡校准为北京时间，再下载课表。")
            try:
                count = write_schedule(
                    keys, self._read_course_bytes,
                    lambda address: self._course_flash("E", address),
                    lambda address, data: self._course_flash("W", address, " " + data.hex()),
                )
            except OSError as exc:
                raise DeviceError(str(exc)) from exc
            self._update(course_count=count)
            return f"已下载并核对 {count} 个课表提醒。" if count else "板卡上的课表提醒已清除。"
        if action == "sync":
            target = dt.datetime.now().replace(microsecond=0)
            started = time.monotonic()
            self._ack(p.cmd_settime(target), "TIME_QUEUED")
            for _ in range(5):
                if self._stop.wait(0.23):
                    raise LinkError("正在断开连接。")
                sample = self._read_sample()
                expected = target + dt.timedelta(seconds=time.monotonic() - started)
                delta = abs((sample.device_time - expected).total_seconds())
                if sample.rtc_ok and delta <= 2:
                    return "校时成功，已回读板上时间。"
            raise DeviceError("板卡已接收校时请求，回读时间仍未对齐。")
        if action == "led":
            enabled = values["enabled"]
            self._ack(p.cmd_led(enabled), "LED", str(int(enabled)))
            if self._read_sample().led != enabled:
                raise DeviceError("LED2 手动状态回读与设置不一致。")
            if self._state["info"].get("CTL") == "1":
                control = self._read_control()
                if not control or control.led_manual != enabled:
                    raise DeviceError("已发送 LED2 设置，未确认引脚状态。")
                if control.ring:
                    return "LED2 手动状态已保存，本次提醒结束后生效。"
                if control.led_output != enabled:
                    raise DeviceError("LED2 的 PB10 电平与设置不一致。")
            return "LED2 已打开，回读一致。" if enabled else "LED2 已关闭，回读一致。"
        if action in ("set_alarm", "alarm_enabled"):
            index = int(values.get("index", 0) or 0)
            if not 0 <= index < ALARM_COUNT:
                raise DeviceError("闹钟序号越界。")
            if action == "set_alarm":
                hour, minute = values["hour"], values["minute"]
                enabled = True
                self._ack_alarm(p.cmd_alarm_set(hour, minute, index), f"{hour:02d}:{minute:02d}")
            else:
                hour = minute = None
                enabled = values["enabled"]
                command = p.cmd_alarm_on(index) if enabled else p.cmd_alarm_off(index)
                self._ack_alarm(command, str(int(enabled)))
            for _ in range(4):
                if self._stop.wait(0.15):
                    raise LinkError("正在断开连接。")
                self._read_alarm()
                alarms = self._state.get("alarms") or []
                alarm = alarms[index] if index < len(alarms) else None
                if alarm and alarm["enabled"] == enabled and (
                    hour is None or (alarm["hour"], alarm["minute"]) == (hour, minute)
                ):
                    tag = f"第 {index + 1} 组"
                    return (f"{tag}闹钟已设为 {alarm['hour']:02d}:{alarm['minute']:02d}，回读一致。"
                            if enabled else f"{tag}闹钟已关闭。")
            raise DeviceError("板卡已接收闹钟命令，回读状态仍未对齐。")

        if action == "stop_alarm":
            self._ack(p.cmd_alarm_stop(), "ALARM_STOP")
            if self._state["info"].get("CTL") == "1":
                control = self._read_control()
                if not control or control.ring:
                    raise DeviceError("板卡已接收停止命令，未确认停止。")
                return "已停止本次响铃。"
            return "板卡已接收停止响铃命令。"
        if action == "test_alarm":
            self._ack("ALARM TEST", "ALARM_TEST", "8")
            control = self._read_control()
            if not control or control.ring != 2:
                raise DeviceError("板卡已接收试响命令，未确认试响状态。")
            return "试响已启动，8 秒后自动结束。"
        if action == "alarm_flash":
            flash = values["flash"]
            self._ack(f"ALARM FLASH {flash}", "FLASH", str(flash))
            control = self._read_control()
            if not control or control.flash != flash:
                raise DeviceError("已发送闪灯模式，回读值未确认。")
            return "闪灯模式已更新，回读一致。"
        if action == "display_format":
            format_ = values["format"]
            self._ack(f"DISPLAY {format_}", "DISPLAY", str(format_))
            control = self._read_control()
            if not control or control.format != format_:
                raise DeviceError("已发送屏幕时制，回读值未确认。")
            return f"OLED 已切换为 {format_} 小时制，回读一致。"
        if action == "font_select":
            font = values["font"]
            self._ack(f"FONT SET {font}", "FONT", str(font))
            if self._read_font() != font:
                raise DeviceError("板卡已接收字体设置，尚未确认回读。")
            return f"OLED 字体已切换到 {FONT_NAMES[font]}。"
        if action == "tone_select":
            tone = values["tone"]
            self._ack(f"TONE SET {tone}", "TONE", str(tone))
            if self._read_tone() != tone:
                raise DeviceError("板卡已接收铃声设置，尚未确认回读。")
            return f"闹钟铃声已设为 {TONE_NAMES[tone]}。"
        if action == "dial_select":
            dial = values["dial"]
            self._request(f"DIAL SET {dial}", lambda msg: isinstance(msg, p.OkMessage) and msg.kind == "DIAL")
            if self._read_dial() != dial:
                raise DeviceError("主表盘切换尚未确认。")
            self._read_face()
            return f"已切换到{DIAL_NAMES[dial]}。"
        if action in FACE_ACTIONS:
            if action == "face_select":
                target, field = values["face"], "index"
                self._ack(f"FACE SET {target}", "FACE_SET", str(target))
            elif action == "face_auto":
                target, field = values["seconds"], "seconds"
                self._ack(f"FACE AUTO {target}", "FACE_AUTO", str(target))
            else:
                target, field = False, "manual"
                self._ack("TIME LIVE", "TIME_LIVE")
                self._read_sample()
            result = self._read_face()
            if result is None or result[field] != target:
                raise DeviceError("板卡已接收操作，尚未确认回读。")
            return {"face_select": "已切换表盘。", "face_auto": "已更新轮播间隔。",
                    "time_live": "已恢复板上 RTC 时间。"}[action]
        if action == "check_link":
            started = time.monotonic()
            self._ack(p.cmd_ping(), "PONG", p.PROTOCOL_NAME)
            elapsed_ms = round((time.monotonic() - started) * 1000)
            self._read_sample()
            checks = "PING、GET"
            if self._state["info"].get("CTL") == "1":
                if not self._read_control():
                    raise DeviceError("PING 和 GET 已通过，STATUS 未应答。")
                checks += "、STATUS"
            return f"{checks} 均已应答 · PING 往返约 {elapsed_ms} ms。"
        if action == "weather_refresh":
            self.refresh_weather()
            return "正在刷新室外天气…"
        if action == "weather":
            temperature, humidity = values["temperature"], values["humidity"]
            command = p.cmd_weather(temperature, humidity)
            stamp = values.get("fetched_at")
            age = 0
            if type(stamp) in (float, int) and 0 <= stamp <= time.time() + 60:
                age = min(1800, max(0, int(time.time() - stamp)))
            elif stamp is not None:
                age = 1800
            if self._state["info"].get("WX") == "1":
                command += f" {self._weather_kind(values.get('kind', 0))} {age}"
                aqi = values.get("aqi")
                if type(aqi) is int and 0 <= aqi <= 500:
                    command += f" {aqi}"
            elif age == 1800:
                return "天气缓存已过期。"
            self._ack(command, "WEATHER", str(temperature), str(humidity))
            if age != 1800:
                self._push_forecast(values.get("days"))
            return "天气缓存已过期，表盘已清除旧数据。" if age == 1800 else "室外天气已发到板卡。"
        if action == "keys":
            def is_keys(msg):
                return isinstance(msg, p.OkMessage) and msg.kind == "KEYS" and len(msg.parts) == 2
            message = self._request("KEYS", is_keys)
            mask = int(message.parts[1], 16)
            keys = "、".join(f"K{index + 1}" for index in range(6) if mask & (1 << index))
            return f"按键位图 {mask:02X} · {keys or '当前无按键按下'}"
        self._read_sample()
        return "已读到一帧设备数据。"
