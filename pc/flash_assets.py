"""Write and read the ClockLink W25Q16 asset bank via the firmware's USB serial adapter."""
import argparse
from pathlib import Path
import struct
import sys
from time import monotonic, sleep
import zlib

BASE = 0x2000
LIMIT = 0x154000 - BASE
CHUNK = 24


def extract(data):
    magic, version, count, length = struct.unpack_from("<4sHHI", data)
    if (magic, version) != (b"CLAF", 1) or length != len(data) or not 0 < count <= 15 or not 256 <= length <= LIMIT:
        raise ValueError("Invalid ClockLink asset header")
    result = {}
    for i in range(count):
        tag, offset, size, crc = struct.unpack_from("<4sIII", data, 12 + i * 16)
        if tag in result or offset < 256 or size > length - offset:
            raise ValueError("Invalid asset section")
        entry = data[offset:offset+size]
        if zlib.crc32(entry) != crc:
            raise ValueError(f"Asset CRC mismatch for {tag!r}")
        result[tag] = entry
    if len(result.get(b"UIAT", b"")) != 1584 or not result.get(b"PCAP"):
        raise ValueError("Missing board art or dashboard archive")
    return result


class Flash:
    def __init__(self, link):
        self.link = link

    def command(self, command, prefix):
        for attempt in range(5):
            self.link.write((command + "\n").encode("ascii"))
            end = monotonic() + 1.6
            while monotonic() < end:
                reply = self.link.readline(256).decode("ascii", errors="ignore").strip()
                if reply.startswith(prefix):
                    return reply[len(prefix):]
                if reply == "ERR,EXT_IO":
                    break
                if reply.startswith("ERR,"):
                    raise OSError(reply)
            sleep(0.04 * (attempt + 1))
        raise TimeoutError(command.split(" ", 3)[0:3])

    def read(self, offset, count):
        result = bytearray()
        while len(result) < count:
            n = min(CHUNK, count - len(result))
            value = bytes.fromhex(self.command(f"EXT R {BASE + offset + len(result):06X} {n:02X}", "OK,EXT,R,"))
            if len(value) != n:
                raise OSError("Short flash read")
            result.extend(value)
        return bytes(result)

    def write(self, data):
        extract(data)
        for offset in range(0, len(data), 4096):
            self.command(f"EXT E {BASE + offset:06X}", "OK,EXT,E")
        for offset in range(256, len(data), CHUNK):
            chunk = data[offset:offset+CHUNK]
            self.command(f"EXT W {BASE + offset:06X} {chunk.hex()}", "OK,EXT,W")
        if self.read(256, len(data) - 256) != data[256:]:
            raise OSError("W25Q16 body failed byte-for-byte verification")
        for offset in range(4, 256, CHUNK):
            chunk = data[offset:min(256, offset+CHUNK)]
            self.command(f"EXT W {BASE + offset:06X} {chunk.hex()}", "OK,EXT,W")
        if self.read(4, 252) != data[4:256]:
            raise OSError("W25Q16 index failed byte-for-byte verification")
        self.command(f"EXT W {BASE:06X} {data[:4].hex()}", "OK,EXT,W")
        if self.read(0, 4) != data[:4]:
            raise OSError("W25Q16 commit marker verification failed")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=["info", "write", "dump", "extract-pc"])
    ap.add_argument("file", type=Path, nargs="?")
    ap.add_argument("--port")
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    if args.action == "extract-pc":
        if not args.file or not args.output:
            ap.error("extract-pc needs the flash image and --output ZIP")
        args.output.write_bytes(extract(args.file.read_bytes())[b"PCAP"])
        return
    if not args.port or (args.action != "info" and not args.file):
        ap.error("supply --port COMx and an image for write/dump")
    if args.action == "write":
        data = args.file.read_bytes()
        extract(data)
    try:
        import serial
    except ImportError:
        sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor/pyserial-3.5-py2.py3-none-any.whl"))
        import serial
    with serial.Serial(args.port, 115200, timeout=0.25, write_timeout=1) as link:
        flash = Flash(link)
        device, atlas_loaded = flash.command("EXT INFO", "OK,EXT,").split(",")
        if device != "EF4015":
            raise OSError(f"Expected Winbond EF4015, got {device}")
        if args.action == "info":
            print(f"W25Q16BV EF4015 · 2 MiB · active atlas {atlas_loaded}")
        elif args.action == "write":
            flash.write(data)
            print(f"Verified {len(data)} bytes at 0x002000. Reset the STM32 to load the atlas into RAM.")
        else:
            header = flash.read(0, 256)
            magic, version, _, size = struct.unpack_from("<4sHHI", header)
            if (magic, version) != (b"CLAF", 1) or not 256 <= size <= LIMIT:
                raise ValueError("No committed ClockLink asset bank")
            data = header + flash.read(256, size - 256)
            extract(data)
            args.file.write_bytes(data)


if __name__ == "__main__":
    main()
