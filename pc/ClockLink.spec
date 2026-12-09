import os
import runpy
from pathlib import Path

from PyInstaller.utils.hooks import get_package_paths
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)


pc = Path(SPECPATH)
core = Path(os.environ["CLOCKLINK_RELEASE_CORE"])
icon = Path(os.environ["CLOCKLINK_RELEASE_ICON"])
firmware = Path(os.environ["CLOCKLINK_RELEASE_FIRMWARE"])
pyside = Path(get_package_paths("PySide6")[1])
version = runpy.run_path(str(pc / "clocklink_qt" / "__init__.py"))["VERSION"]
version_parts = (*map(int, version.split(".")), 0)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=version_parts, prodvers=version_parts, mask=0x3F,
                      flags=0, OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[
        StringFileInfo([StringTable("040904b0", [
            StringStruct("CompanyName", "ClockLink"),
            StringStruct("FileDescription", "ClockLink 桌面上位机"),
            StringStruct("FileVersion", version),
            StringStruct("InternalName", "ClockLink"),
            StringStruct("OriginalFilename", "ClockLink.exe"),
            StringStruct("ProductName", "ClockLink"),
            StringStruct("ProductVersion", version),
        ])]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

a = Analysis(
    [str(pc / "run_qt.py")],
    pathex=[str(pc)],
    hookspath=[str(pc / "packaging" / "hooks")],
    binaries=[(str(core), ".")],
    datas=[
        (str(pc / "clocklink" / "panel"), "clocklink/panel"),
        (str(pc / "clocklink_qt" / "help_assets"), "clocklink_qt/help_assets"),
        (str(pc / "weather_data"), "weather_data"),
        (str(pyside / "translations" / "qtbase_zh_CN.qm"), "PySide6/translations"),
        (str(firmware), "firmware"),
        (str(firmware.with_name("firmware-name.txt")), "firmware"),
    ],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ClockLink", console=False,
          icon=str(icon), version=version_info, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="ClockLink", upx=False)
