# ClockLink

ClockLink 课表时钟。此工程包含 STM32 APP 1.7.5、常驻 Bootloader 和 Windows 上位机 1.7.7。

- `device/` 包含 STM32 源码和 Keil 工程。
- `pc/` 包含 Windows 界面、Rust 核心和发布构建脚本。
- `release/` 包含首次预装用的工厂 HEX 和内置升级镜像。

首次预装、APP 构建和日常升级见 [固件升级说明](<README-固件升级.txt>)。上位机的天气地点设置和 Windows 发布版操作见 [发布版说明](<pc/发布版说明.md>)。

历史发布、板型变体和配套固件见 [版本索引](VERSIONS.md)。
