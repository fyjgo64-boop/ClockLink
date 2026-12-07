# ClockLink 电子钟仿真器

在 Windows 上解压整合包并双击 `ClockLink-Simulator.exe`。面板会查找已安装的 Keil µVision。可手动填入 `UV4.exe` 的完整路径后启动。随包提供的 `ClockLink_Interactive` AXF 可以直接调试，已在 Keil MDK 5.40 验证。修改 C 源码后，打开 `firmware/stm32/MDK-ARM/clock_sim.uvprojx` 构建 `ClockLink_Interactive` 目标，Debug 选用 **Use Simulator**。

面板上的 K1–K6 与实体键同样分两列三行。用鼠标或数字键 1–6 都能按住对应键，松手时释放。固件按实际按住时长判断长短按，也能接收同时按住的不同键。在经典页，K3 切换 OLED 中文，K4 切换 OLED 英文。短按 K1 依次进入小时、分钟、秒和保存，按住 K1 或数字 1 约一秒恢复 DS1302 时间。K2 切页或取消编辑。编辑时 K3/K4 点按加减 1，按住约半秒开始连调，松手停止。K5 返回上一字段并保留全部草稿。按住右下角 K6 或数字 6 看当前语言下的 OLED 帮助，松手回到当前显示状态。响铃时 K1–K5 均可止铃。时制和轮播可在侧栏直接选择。

从经典页按 K2 两次到闹钟列表。K3/K4 选组，短按「K1 设铃」进入小时，下一次短按进入分钟，最后短按「K1 保存」并启用。设铃时 K5 从分钟回到小时，保留已填数值。在列表时 K5 开关当前选中的闹钟。要观察闹钟触发，可设一组 07:30，再把 RTC 调到 07:29:58。面板也可装入七天预报样例、试铃和模拟重启。模拟重启后保留本次会话的 W25Q16 设置，结束面板进程后重新从样例开始。

侧栏「OLED 字体」立即把选择发送到 Keil。宋体是默认字体。宋体和等线 Light 的汉字与固定尺寸数字均来自 PCtoLCD2002 字符模式。汉字使用 12×12 正方形字格，字间留一列空像素。 [Keil 读回的中文界面](../../docs/ClockLink-Chinese-OLED.png) · [原工具与 Keil 截屏](../../docs/ClockLink-PCtoLCD2002-Screen-Compare.png)

七天预报以 28 像素高的数字显示单日高低温，每 5 秒自动播放下一天，到第七天接回第一天。K3／K4 手动选天后重新计时，K5 在当前天气与预报间切换。闹钟页以 25 像素高的时间显示选中的一组。卡片和位置标记同步滑动，顶栏时钟继续走时。[Keil 回读画面](../../docs/ClockLink-OLED-Large-Cards.png)

在侧栏将表盘轮播设为关闭。经典页停留满 5 秒后，两条信息带沿屏幕左右边缘滑动，每 5 秒交换上下位置，时钟与秒进度条持续更新。天气页标题独立于预报竖向翻页小幅横移。闹钟页横移时卷收并展开圆角反色底，文字和右侧选中位置始终可辨。

「主表盘样式」提供经典翻页、信息窗和三针石英。Keil 用同一个实时数字时间窗口过渡到新布局。脚本可发送 `{"op":"set_dial","dial":2}` 切换到三针石英，`dial` 取 0、1、2。返回的 `dial` 和 `english` 分别记录主表盘样式和语言状态。

编辑过程中，选中的字段上下各多露出 5 像素，邻位数字随圆柱透视收窄。用 K1 或 K5 切换字段后，新选中的视窗在约 140 毫秒内由模糊恢复清晰，实时钟和其余字段保持清晰。

时钟逻辑由 Keil 的 Cortex-M3 模拟器执行，使用同一份生产 C 代码处理按键、时钟、闹钟、W25Q16 记录和 OLED 渲染。Rust 面板通过本机 UVSOCK 提供时间与键位，读取合成后由 SSD1306 模型接收的帧。交互目标为 GPIO、RTC、存储、PWM 和 SSD1306 建模。烧录目标的真实 HAL、I²C 与 DMA 验证见 [固件说明](../../OLED-3D-DMA-说明.md)。 [Keil 命令行](https://www.keil.com/support/man/docs/uv4/uv4_commandline.asp) · [Keil UVSOCK](https://www.keil.com/appnotes/files/apnt_198_uvsock.zip)

Keil 与烧录固件共用同一套重绘条件。Keil 会保留最近八个已提交的 OLED 帧及其时间戳。面板批量读回这些帧，用约 210 毫秒缓冲按时间戳播放，动画期间按固件的 28 毫秒节拍前进。帮助页进出时直接显示 Keil 最新提交的帧。短暂延迟后按顺序追帧，长时间挂起后恢复到近期画面。使用同一个整合包里的面板和 Keil 交互 AXF。模拟 W25Q16 保存区覆盖两份设置记录所在的首页。

## DSH

在整合包根目录运行脚本。可选参数 `--uv4` 指定 Keil 的安装位置，`--project` 指定交互工程的完整路径。

```powershell
$run = Start-Process -Wait -PassThru -FilePath '.\ClockLink-Simulator.exe' -ArgumentList @(
  '--script','pc\simulator\interaction-example.json','--output','trace.json'
)
if ($run.ExitCode -ne 0) { Get-Content -Encoding UTF8 trace.json }
```

脚本依次支持 `advance`（`ms`）、`key`（`key` 和可选的 `hold_ms`）、`buttons`（`mask`、`ms`）、`set_time`（`hour`、`minute`、`second`）、`set_format`（`hours` 取 12 或 24）、`set_auto`（`seconds` 取 0、5、10 或 20）、`weather`、`test_ring` 和 `reboot`。`buttons` 设置六键的按住状态，位 0 到 5 对应 K1 到 K6。要读回帮助页，先发送 `{"op":"buttons","mask":32,"ms":120}`，然后发送 `{"op":"buttons","mask":0,"ms":120}` 模拟松手。每步返回 Keil 状态和 OLED 帧，其中 `buttons` 是 Keil 收到的键位图，`help` 标记帮助是否显示。`mode` 为 6 时正在调秒，`draft_second` 为待保存秒数。`pages_hex` 为 SSD1306 竖向页序的 1,024 字节，每字节的位 0 对应该页最上面一行。

发送 `{"op":"set_font","font":7}` 选择等线 Light，`font:8` 选择宋体，`font:9` 选择七段数码管。读回的 `font` 为当前编号。烧录目标在 USB 串口使用 `FONT SET 7`、`FONT SET 8`、`FONT SET 9` 和 `FONT GET`。 [标准字体编号](../../firmware/stm32/ui/standard/families/README.md)

发送 `{"op":"set_tone","tone":1}` 选择柔和双音。编号 0 为经典急促，2 为清晨三音。`test_ring` 触发试铃。`tone` 为当前铃声编号，`buzzer_period` 为 1 MHz 定时器下的 PWM 周期，静音时为 0。

## 构建 Rust 面板

```powershell
cargo build --release --locked --manifest-path pc/simulator/Cargo.toml
```

将生成的 `clocklink-simulator.exe` 放在整合包根目录即可自动定位工程。使用 Windows x64、Rust 1.88 或更新版本和 MSVC C++ 工具链。面板使用 eframe/egui，锁定的组件见 Cargo.lock。

本机安装 Keil 且交互 AXF 就绪时，可运行按键回归。它用 Rust 面板的鼠标和键盘输入验证调秒、连调、组合键、恢复 RTC、松开帮助，以及设置闹钟后重启回读。

```powershell
cargo test --release --locked --manifest-path pc/simulator/Cargo.toml keil_button_hold_and_chord -- --ignored
```
