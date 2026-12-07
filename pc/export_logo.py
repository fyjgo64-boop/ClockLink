import argparse
import struct
from pathlib import Path

from PySide6.QtCore import QByteArray, QBuffer, QIODevice

from clocklink_qt.brand import mark_image


def png(size):
    data = QByteArray()
    stream = QBuffer(data)
    stream.open(QIODevice.OpenModeFlag.WriteOnly)
    if not mark_image(size).save(stream, "PNG"):
        raise RuntimeError(f"Could not generate the {size}px ClockLink mark.")
    return bytes(data)


def write_ico(path, sizes):
    frames = [png(size) for size in sizes]
    offset = 6 + 16 * len(sizes)
    index = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    for size, data in zip(sizes, frames):
        index += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(index + b"".join(frames))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate the ClockLink program and Edge icons.")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--extension", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    (args.directory / "ClockLink.png").write_bytes(png(512))
    write_ico(args.directory / "ClockLink.ico", (16, 24, 32, 48, 64, 128, 256))
    if args.extension:
        icons = args.extension / "icons"
        icons.mkdir(parents=True, exist_ok=True)
        for size in (16, 32, 48, 128):
            (icons / f"icon-{size}.png").write_bytes(png(size))
