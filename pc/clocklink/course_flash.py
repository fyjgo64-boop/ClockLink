"""Dated alarm records in the two reserved W25Q16 sectors."""

import struct

SECTOR_SIZE = 4096
SLOT_ADDRESSES = (0x1FE000, 0x1FF000)
HEADER = struct.Struct("<4sHHI")
MAGIC = b"CRS1"
CAPACITY = (SECTOR_SIZE - HEADER.size) // 4
CHUNK = 24  # The firmware accepts at most 24 bytes per serial command.


def minute_key(when):
    if not 2000 <= when.year <= 2099:
        raise ValueError("课表日期必须在 2000–2099 年之间。")
    return ((when.year - 2000) << 20 | when.month << 16 | when.day << 11
            | (when.hour * 60 + when.minute))


def slot_header(data):
    magic, count, generation, inverse = HEADER.unpack(data)
    if magic == MAGIC and count <= CAPACITY and inverse == (~(generation << 16 | count) & 0xFFFFFFFF):
        return count, generation
    return None


def active_slot(read):
    active = None
    for address in SLOT_ADDRESSES:
        header = slot_header(read(address, HEADER.size))
        if header is not None:
            count, generation = header
            if active is None or 0 < ((generation - active[2]) & 0xFFFF) < 0x8000:
                active = address, count, generation
    return active


def write_schedule(keys, read, erase, program):
    """Publish a schedule after verification, leaving the last commit usable on failure."""
    active = active_slot(read)
    if not keys and (active is None or active[1] == 0):
        return 0
    address = SLOT_ADDRESSES[1] if active and active[0] == SLOT_ADDRESSES[0] else SLOT_ADDRESSES[0]
    generation = (active[2] + 1) & 0xFFFF if active else 1
    count = len(keys)
    if count > CAPACITY:
        raise ValueError(f"板卡最多保存 {CAPACITY} 个提醒时间。")
    inverse = ~(generation << 16 | count) & 0xFFFFFFFF
    header = HEADER.pack(MAGIC, count, generation, inverse)
    body = header[4:] + struct.pack(f"<{count}I", *keys)
    erase(address)
    if read(address, HEADER.size) != b"\xff" * HEADER.size:
        raise OSError("板卡课表区擦除回读失败。")
    for offset in range(0, len(body), CHUNK):
        chunk = body[offset:offset + CHUNK]
        program(address + 4 + offset, chunk)
    for offset in range(0, len(body), CHUNK):
        chunk = body[offset:offset + CHUNK]
        if chunk != read(address + 4 + offset, len(chunk)):
            raise OSError("板卡课表回读不一致，请重试。")
    program(address, MAGIC)
    if active_slot(read) != (address, count, generation):
        raise OSError("板卡课表提交回读失败，请重试。")
    return count
