# ClockLink · STM32 Smart Desk Clock

**一块 128×64 OLED，一套独立运行的桌面课表时钟。**  
An embedded desk clock project combining STM32 firmware, a monochrome OLED interface, and a companion Windows management application.

[Windows 1.7.7 发布与下载](https://github.com/fyjgo64-boop/ClockLink/releases/tag/v1.7.7) · [固件安装与升级](README-固件升级.txt) · [版本索引](VERSIONS.md) · [反馈问题](https://github.com/fyjgo64-boop/ClockLink/issues)

<img src="docs/showcase/clocklink-preview.gif" alt="ClockLink 后续开发版 OLED 原固件画面回放，非实体拍摄" width="760">

*展示为后续开发版本的原固件画面回放与产品渲染，不是实体拍摄，也不代表下列 v1.7.7 发布包包含全部后续动画。*

### Features / 项目亮点

- STM32F103C8T6 与 128×64 OLED，离线时钟、闹钟、课表与温度显示。
- Windows 配套管理端：时钟同步、参数与课表管理、固件升级。
- 设备端 APP 与独立 Bootloader，支持分区升级；源码、配置与相应版本说明可查看。
- 面向有限 Flash / RAM 的嵌入式显示与交互设计。

### Downloads / 下载

当前正式发布 **Windows 1.7.7 + STM32 APP 1.7.5**。

| 下载 | 内容 |
| --- | --- |
| [Windows x64 ZIP](https://github.com/fyjgo64-boop/ClockLink/releases/download/v1.7.7/ClockLink-1.7.7-Windows-x64.zip) | 配套 Windows 上位机（需相应硬件） |
| [完整源码 ZIP](https://github.com/fyjgo64-boop/ClockLink/releases/download/v1.7.7/ClockLink-1.7.7-Source.zip) | 固件与上位机源码 |
| [完整发布说明](https://github.com/fyjgo64-boop/ClockLink/releases/tag/v1.7.7) | 发布文件、固件及版本说明 |

首次烧录前请确认板型，看固件升级说明。上位机不是可独立替代硬件的电子钟应用。

[20 秒无声展示视频文件](docs/showcase/ClockLink-20s-preview.mp4) · [硬件和固件源码](device/) · [Windows 源码](pc/)

### Detailed documentation / 原工程说明


---

# ClockLink

ClockLink 课表时钟。此工程包含 STM32 APP 1.7.5、常驻 Bootloader 和 Windows 上位机 1.7.7。

- `device/` 包含 STM32 源码和 Keil 工程。
- `pc/` 包含 Windows 界面、Rust 核心和发布构建脚本。
- `release/` 包含首次预装用的工厂 HEX 和内置升级镜像。

首次预装、APP 构建和日常升级见 [固件升级说明](<README-固件升级.txt>)。上位机的天气地点设置和 Windows 发布版操作见 [发布版说明](<pc/发布版说明.md>)。

历史发布、板型变体和配套固件见 [版本索引](VERSIONS.md)。
