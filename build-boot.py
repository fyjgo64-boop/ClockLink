from pathlib import Path
import os
import subprocess,struct
study=Path(__file__).resolve().parent
device=study/"device"
out=study/"boot-build"
out.mkdir(exist_ok=True)
toolchain=Path(os.environ.get("CLOCKLINK_ARMCC_BIN",r"D:\English Install\MDK\ARM\ARMCC\bin"))
def run(tool, *args):
    subprocess.run([str(toolchain/(tool+".exe")),*map(str,args)],cwd=out,check=True)
objects=[]
startup=device/"Libraries/CMSIS/startup_stm32f10x_md.s"
run("armasm","--cpu","Cortex-M3","--apcs=interwork","--pd","__MICROLIB SETA 1","-g","-o","startup.o",startup)
objects.append("startup.o")
for src in (device/"Boot/boot_main.c",device/"Boot/boot_platform.c",device/"Core/Src/fw_storage.c"):
    obj=src.stem+".o"
    run("armcc","--c99","-c","--cpu","Cortex-M3","-O2","-Ospace","--apcs=interwork","--split_sections","-g","-D__MICROLIB","-DSTM32F10X_MD","-I",device/"Core/Inc","-I",device/"Libraries/CMSIS","-I",device/"Boot","-o",obj,src)
    objects.append(obj)
scatter=(study/"app.sct").read_text().replace("0x08002000 0x0000e000","0x08000000 0x00002000")
(out/"boot.sct").write_text(scatter)
run("armlink","--cpu","Cortex-M3","--library_type=microlib","--strict","--map","--symbols","--list","ClockLink-Bootloader.map","--scatter","boot.sct","-o","ClockLink-Bootloader.axf",*objects)
run("fromelf","--bin","--output","ClockLink-Bootloader.bin","ClockLink-Bootloader.axf")
run("fromelf","--i32combined","--output","ClockLink-Bootloader.hex","ClockLink-Bootloader.axf")
image=(out/"ClockLink-Bootloader.bin").read_bytes()
msp,reset=struct.unpack_from("<II",image)
assert 0x20000000<msp<=0x20005000 and 0x08000000<reset<0x08002000 and len(image)<=8192
print(f"Bootloader: {len(image):,} B")
