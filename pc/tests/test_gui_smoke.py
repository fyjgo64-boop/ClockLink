"""GUI 冒烟测试：真正创建 Tk 窗口（隐藏），连内置模拟器跑几秒。

目的不是像素级验证，而是确保：
- 布局代码没有 TclError；
- 连接、握手、DATA 渲染、计时器、关闭流程都能实际跑通。
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import tkinter as tk
except Exception:  # pragma: no cover
    tk = None


@unittest.skipIf(tk is None, "没有 tkinter")
class GuiSmokeTest(unittest.TestCase):
    def test_demo_mode_renders(self):
        try:
            root = tk.Tk()
        except Exception as exc:  # 无桌面/无显示
            self.skipTest(f"Tk 无法初始化：{exc}")
        root.withdraw()
        from clocklink.gui import ClockLinkApp

        app = ClockLinkApp(root, demo=False)
        try:
            app.start_demo()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and len(app.samples) < 2:
                root.update()
                time.sleep(0.03)
            root.update()
            self.assertTrue(app.connected, "模拟器没有连上")
            self.assertGreaterEqual(len(app.samples), 2, "没有收到足够的 DATA")
            self.assertNotEqual(app.big_time.cget("text"), "--:--:--")
            self.assertIn("℃", app.temp_label.cget("text"))
            self.assertTrue(app.records)
            self.assertTrue(app.simulated)
            self.assertIn("模拟", app.banner_label.cget("text"))

            # 闹钟窗口：设置/关闭
            app.open_alarm_dialog()
            root.update()
            app.alarm_var.set("07:30")
            app._alarm_save()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not (app.alarm and app.alarm.enabled):
                root.update()
                time.sleep(0.03)
            self.assertTrue(app.alarm and app.alarm.enabled, "GUI 设置闹钟没有回读")
            self.assertEqual(app.alarm.time_text, "07:30")

            app._alarm_off()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and (app.alarm is None or app.alarm.enabled):
                root.update()
                time.sleep(0.03)
            self.assertFalse(app.alarm is not None and app.alarm.enabled, "GUI 关闭闹钟没有生效")
            app._close_alarm_dialog()

            # 校时 + 回读
            app.sync_time()
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and "成功" not in app.sync_chip.cget("text"):
                root.update()
                time.sleep(0.03)
            self.assertIn("成功", app.sync_chip.cget("text"), "校时没有回读成功")

            # LED 控制，等下一帧确认
            app.toggle_led()
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline and not (app.last_sample and app.last_sample.led):
                root.update()
                time.sleep(0.03)
            self.assertTrue(app.last_sample and app.last_sample.led, "LED 状态没有回读")
            self.assertNotIn("界面处理异常", app.log_text.get("1.0", "end"))
        finally:
            app.on_close()


if __name__ == "__main__":
    unittest.main()
