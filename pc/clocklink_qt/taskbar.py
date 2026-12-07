import subprocess
import sys
from pathlib import Path


def configure_taskbar(window):
    if sys.platform != "win32":
        return
    try:
        from pythoncom import VT_LPWSTR, com_error
        from win32com.propsys import propsys, pscon
    except ImportError:
        # Source runs can use the Qt window icon without the Windows packaging dependencies.
        return

    executable = Path(sys.executable).resolve()
    command = [str(executable), *sys.argv[1:]]
    if getattr(sys, "frozen", False):
        icon = executable
    else:
        command.insert(1, str(Path(sys.argv[0]).resolve()))
        icon = Path(__file__).resolve().parent / "branding" / "ClockLink.ico"

    try:
        store = propsys.SHGetPropertyStoreForWindow(int(window.winId()))
        for key, value in (
            (pscon.PKEY_AppUserModel_RelaunchCommand, subprocess.list2cmdline(command)),
            (pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, "ClockLink"),
            (pscon.PKEY_AppUserModel_RelaunchIconResource, f"{icon},0"),
            # Explorer reads the relaunch properties when the window joins this group.
            (pscon.PKEY_AppUserModel_ID, "ClockLink.ClockLink"),
        ):
            store.SetValue(key, propsys.PROPVARIANTType(value, VT_LPWSTR))
    except com_error:
        window.report("Windows 任务栏图标配置失败。")
