from pathlib import Path
import zlib
from hashlib import sha256
from pack_app import pack_firmware

base = Path(__file__).resolve().parent
out = base / "release"
out.mkdir(exist_ok=True)

def read_hex(path):
    memory, upper = {}, 0
    for line in path.read_text(encoding="ascii").splitlines():
        record = bytes.fromhex(line[1:])
        assert sum(record) % 256 == 0
        if record[3] == 4:
            upper = int.from_bytes(record[4:6],"big") << 16
        elif record[3] == 0:
            address = upper + int.from_bytes(record[1:3],"big")
            for i,value in enumerate(record[4:-1]):
                assert address+i not in memory
                memory[address+i] = value
        else:
            assert record[3] in (1,5)
    return memory

def write_line(offset, kind, payload):
    body = bytes([len(payload)]) + offset.to_bytes(2,"big") + bytes([kind]) + payload
    return ":" + (body + bytes([-sum(body)&255])).hex().upper()

boot = base/"boot-build/ClockLink-Bootloader"
initial = base/"factory-app/ClockLink-STM32"
candidate = base/"device/MDK-ARM/StdPeriph/ClockLink-STM32"
memory = {}
for component,low,high in ((boot,0x08000000,0x08002000),(initial,0x08002000,0x08010000)):
    part=read_hex(component.with_suffix(".hex"))
    assert min(part)==low and max(part)<high and not memory.keys() & part.keys()
    assert bytes(part[i] for i in sorted(part)) == component.with_suffix(".bin").read_bytes()
    memory.update(part)
lines=[write_line(0,4,b"\x08\x00")]
for address in sorted(memory):
    if address%16:
        continue
    chunk=bytearray()
    for delta in range(16):
        if address+delta not in memory:
            break
        chunk.append(memory[address+delta])
    lines.append(write_line(address & 0xffff,0,chunk))
lines.append(write_line(0,1,b""))
factory=out/"ClockLink-Factory.hex"
factory.write_text("\n".join(lines)+"\n",encoding="ascii")
assert read_hex(factory)==memory
image=candidate.with_suffix(".bin").read_bytes()
assert image!=initial.with_suffix(".bin").read_bytes() and len(image)<=57344
checksum=zlib.crc32(image)
(out/"ClockLink-1.7.1.clkfw").write_bytes(pack_firmware(image))
print(f"Factory image SHA256 {sha256(factory.read_bytes()).hexdigest()}")
print(f"Serial update package: {len(image)} bytes, CRC32={checksum:08X}")
