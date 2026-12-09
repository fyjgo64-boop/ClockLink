ClockLink 1.7.5 固件与 1.7.7 上位机源码

升级到 1.7.4 时，上位机会检查 W25Q16 的数字字体。如果主资源区没有完整字体，上位机在 0x152000–0x153FFF 内写入配套字体并回读。出厂烧录后可通过上位机安装一次内置固件以配置字库。

客户用 Type-C 连接已预装 ClockLink Bootloader 的设备，进入顶部「固件升级」页面，可安装内置固件或直接选择 Keil 生成的 APP HEX。

交付方通过板载 SWD 烧录 release/ClockLink-Factory.hex 来完成首次预装。Bootloader 从 0x08000000 启动，APP 链接到 0x08002000。应用自检成功后确认，连续两次看门狗试启动均未确认时，Bootloader 从 W25Q16 恢复先前应用。

应用暂存、备份及升级状态占用 W25Q16 的 0x154000–0x175FFF。课表分区是 0x176000–0x1FFFFF。

开发时在 device/MDK-ARM 打开 ClockLink-StdPeriph.uvprojx，按 F7 生成 APP HEX。可拖放到 Export-clkfw.cmd 导出同名固件包。build-device.ps1 构建完整固件，可用 -ArmCompilerBin 指定 ARM Compiler 5 的 bin 目录。

发布新版 Windows 上位机时，可在工程根目录运行下面的命令。构建脚本会将 APP HEX 转换成固件包并放入上位机的运行库目录。

.\pc\build_release.ps1 -FirmwarePackage .\device\MDK-ARM\StdPeriph\ClockLink-STM32.hex

构建上位机依赖 pc/requirements-release.txt 中的 Python 包及 Rust 工具链，也可用 -CoreExecutable 指定预编译的 Windows x64 Rust 核心。

构建时可用 -FirmwareLabel 指定内置固件的显示名称，默认取固件源文件名。
