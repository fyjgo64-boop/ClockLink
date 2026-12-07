"""Export a relocated ClockLink APP Intel HEX as a .clkfw update package."""

import argparse
from pathlib import Path
import struct
import tempfile
import zlib


APP_BASE = 0x08002000
APP_LIMIT = 0x08010000
BOARD = 0x103C8
HEADER = struct.Struct("<8sIIII")


def load_app_hex(path):
    """Apply Intel HEX address records, accepting data only in the APP region."""
    image = bytearray(b"\xff" * (APP_LIMIT - APP_BASE))
    written = bytearray(len(image))
    base, end = 0, 0
    eof = False
    with path.open(encoding="utf-8-sig") as source:
        for line_number, raw in enumerate(source, 1):
            line = raw.strip()
            if not line:
                continue
            if eof or not line.startswith(":"):
                raise ValueError(f"第 {line_number} 行不是有效的 HEX 记录。")
            try:
                row = bytes.fromhex(line[1:])
            except ValueError:
                raise ValueError(f"第 {line_number} 行包含无效的十六进制数据。") from None
            if len(row) < 5 or len(row) != row[0] + 5 or sum(row) % 256:
                raise ValueError(f"第 {line_number} 行的 HEX 长度或校验和有误。")
            address = int.from_bytes(row[1:3], "big")
            kind, data = row[3], row[4:-1]
            if kind == 0:
                if not data:
                    continue
                start, stop = base + address, base + address + len(data)
                if not APP_BASE <= start < stop <= APP_LIMIT:
                    raise ValueError(
                        f"发现 APP 分区以外的地址 {start:#010x}。"
                        "请选用链接到 0x08002000 的 ClockLink APP HEX。"
                    )
                if address + len(data) > 0x10000:
                    raise ValueError(f"第 {line_number} 行的数据跨越了 HEX 地址段。")
                left, right = start - APP_BASE, stop - APP_BASE
                if any(written[left:right]):
                    raise ValueError(f"第 {line_number} 行重复写入了 HEX 地址。")
                image[left:right] = data
                written[left:right] = b"\x01" * len(data)
                end = max(end, right)
            elif kind in (2, 4) and not address and len(data) == 2:
                base = int.from_bytes(data, "big") << (4 if kind == 2 else 16)
            elif kind in (3, 5) and not address and len(data) == 4:
                # The actual reset address comes from the vector table.
                continue
            elif kind == 1 and not address and not data:
                eof = True
            else:
                raise ValueError(f"第 {line_number} 行的 HEX 记录类型或长度有误。")
    if not eof or not all(written[:8]):
        raise ValueError("HEX 缺少结束记录或 APP 起始地址的向量表。")
    return bytes(image[:end])


def pack_firmware(image):
    if not 8 <= len(image) <= APP_LIMIT - APP_BASE:
        raise ValueError("APP 大小必须在 8 字节到 56 KiB 之间。")
    sp, entry = struct.unpack_from("<II", image)
    entry_addr = entry & ~1
    if (not 0x20000000 < sp <= 0x20005000 or sp % 8 or not entry & 1
            or not APP_BASE <= entry_addr <= APP_BASE + len(image) - 2):
        raise ValueError("APP 向量表不符合 STM32F103C8T6 的升级布局。")
    return HEADER.pack(b"CLKFW1\0\0", BOARD, APP_BASE, len(image), zlib.crc32(image)) + image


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
