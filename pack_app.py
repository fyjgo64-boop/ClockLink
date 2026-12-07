"""Export a relocated ClockLink APP Intel HEX as a .clkfw update package."""

import argparse
from pathlib import Path
import tempfile
import zlib

from pc.clocklink_qt.firmware_image import load_app_hex, pack_firmware


def export(source, output):
    if output.suffix.lower() != ".clkfw":
        raise ValueError("输出文件扩展名应为 .clkfw。")
    image = load_app_hex(source)
    package = pack_firmware(image)
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=output.name + ".",
                                     suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        temporary.write_bytes(package)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)
    return len(image), zlib.crc32(image)


def main():
    parser = argparse.ArgumentParser(description="从 Keil 的 ClockLink APP HEX 导出客户用 .clkfw。")
    parser.add_argument("hex", type=Path, help="从 0x08002000 开始的 APP HEX")
    parser.add_argument("-o", "--output", type=Path, help="默认在 HEX 旁生成同名 .clkfw")
    args = parser.parse_args()
    output = args.output or args.hex.with_suffix(".clkfw")
    try:
        size, crc = export(args.hex, output)
    except (OSError, ValueError) as error:
        parser.exit(1, f"导出失败：{error}\n")
    print(f"已生成 {output.resolve()}\nAPP {size:,} 字节，CRC32 {crc:08X}")


if __name__ == "__main__":
    main()
