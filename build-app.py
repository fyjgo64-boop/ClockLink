from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET

study = Path(__file__).resolve().parent
project = study / "device/MDK-ARM"
out = project / "StdPeriph"
root = project.parent
out.mkdir(exist_ok=True)
toolchain = Path(os.environ.get("CLOCKLINK_ARMCC_BIN", "D:/English Install/MDK/ARM/ARMCC/bin"))
template = study / "app.sct"
scatter = out / template.name
shutil.copyfile(template, scatter)
xml = ET.parse(project / "ClockLink-StdPeriph.uvprojx")
sources = [(project / Path(el.text)).resolve() for el in xml.findall(".//Groups/Group/Files/File/FilePath")]
sources = [(src, out / (src.stem.lower() + ".o")) for src in sources if src.suffix.lower() in (".s",".c")]
assert len(sources)>=46 and len({obj for _,obj in sources})==len(sources) and all(src.is_file() for src,_ in sources)
includes = [root / Path(s) for s in (
    "Core/Inc", "Libraries/STM32F10x_StdPeriph_Driver/inc", "Libraries/CMSIS",
    "Middlewares/Third_Party/FreeRTOS/Source/include", "Middlewares/Third_Party/FreeRTOS/Source/CMSIS_RTOS_V2",
    "Middlewares/Third_Party/FreeRTOS/Source/portable/RVDS/ARM_CM3")]
extra_defines = sys.argv[1:]

def call(tool,args):
    return subprocess.run([str(toolchain / (tool+".exe")),*map(str,args)], cwd=project,
                          capture_output=True,text=True,errors="replace")

def compile_one(pair):
    src,obj=pair
    if src.suffix.lower()==".s":
        result = call("armasm",["--cpu","Cortex-M3","-g","--apcs=interwork","--pd","__MICROLIB SETA 1",
                "--pd","__UVISION_VERSION SETA 536","--pd","STM32F10X_MD SETA 1","-I",root/"Libraries/CMSIS","-o",obj,src])
    else:
        incl = [item for directory in includes for item in ("-I",directory)]
        result = call("armcc",["--c99","-c","--cpu","Cortex-M3","-D__MICROLIB","-g","-O2","-Ospace",
                 "--apcs=interwork","--split_sections","-D__UVISION_VERSION=536","-DUSE_STDPERIPH_DRIVER",
                 "-DSTM32F10X_MD",*extra_defines,*incl,"-o",obj,src])
    return src.name,result

with ThreadPoolExecutor(max_workers=6) as executor:
    outcomes=list(executor.map(compile_one,sources))
for name,result in outcomes:
    if result.stdout or result.stderr:
        print(f"{name}: {result.stdout}{result.stderr}",end="")
assert all(result.returncode==0 for _,result in outcomes)
axf=out/"ClockLink-STM32.axf"
link_map=out/"ClockLink-STM32.map"

def checked(tool,args):
    result=call(tool,args)
    if result.stdout or result.stderr:
        print(result.stdout+result.stderr,end="")
    result.check_returncode()

checked("armlink",["--cpu","Cortex-M3",*(obj for _,obj in sources),"--library_type=microlib",
       "--strict","--scatter",scatter,"--map","--load_addr_map_info","--symbols","--xref",
       "--callgraph","--info=totals","--list",link_map,"-o",axf])
checked("fromelf",["--bin","--output",axf.with_suffix(".bin"),axf])
checked("fromelf",["--i32combined","--output",axf.with_suffix(".hex"),axf])
size = axf.with_suffix(".bin").stat().st_size
msp, reset=struct.unpack_from("<II", axf.with_suffix(".bin").read_bytes())
assert 0x20000000 < msp <= 0x20005000 and msp % 8==0 and (0x08002000 <= reset < 0x08010000) and reset&1
layout=link_map.read_text(encoding="ascii",errors="ignore")
rw=int(re.search(r"Execution Region RW_IRAM1 .*?Size: (0x[0-9a-f]+)",layout)[1],16)
print(f"ARM Compiler 5: {len(sources)} units, ROM image {size:,} B; static SRAM {rw:,} B, SRAM headroom {20480-rw:,} B; MSP={msp:#010x}, reset={reset:#010x}")
