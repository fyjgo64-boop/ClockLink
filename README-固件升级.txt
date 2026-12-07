ClockLink Bootloader 与 1.7 固件

日常升级在 Windows 上位机的「联调记录 → 固件升级」中选择 ClockLink-1.7.clkfw，使用现有 Type‑C 数据线。安装后的新应用自检并提交确认。两次看门狗试启动均未确认时，Bootloader 恢复之前保存在 W25Q16 的应用。

出厂或迁移首装使用 release/ClockLink-Factory.hex，经板载 SWD 写入 STM32F103C8T6 片内 Flash。Bootloader 入口在 0x08000000，APP 入口在 0x08002000。首次迁移前回读确认 W25Q16 的 0x154000–0x175FFF 可用于升级，并备份原片内 Flash。

W25Q16 以 0x154000 为资源写入上限，固件暂存、旧应用备份及升级状态在 0x154000–0x175FFF，已有课表继续使用 0x176000–0x1FFFFF。

开发时可在 device/MDK-ARM 打开 ClockLink-StdPeriph.uvprojx 编译应用。完整构建运行 build-device.ps1，ARM Compiler 5 的 bin 目录可通过 -ArmCompilerBin 指定。上位机源码在 pc。

Keil 生成 device/MDK-ARM/StdPeriph/ClockLink-STM32.hex 后，把该文件拖到 Export-clkfw.cmd 上。导出工具使用 Python 3.8 或更新版本，在 HEX 同目录生成 ClockLink-STM32.clkfw。
