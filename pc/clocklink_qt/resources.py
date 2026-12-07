import sys
from pathlib import Path


def desktop_paths():
    resources = Path(__file__).resolve().parent.parent
    if getattr(sys, "frozen", False):
        return resources, Path(sys.executable).resolve().parent
    return resources, resources


def extension_directory():
    resources, runtime = desktop_paths()
    if getattr(sys, "frozen", False):
        return runtime / "Edge扩展"
    return resources / "ysu-course-extension"


def bundled_firmware_path():
    resources, _runtime = desktop_paths()
    if getattr(sys, "frozen", False):
        return resources / "firmware" / "ClockLink.clkfw"
    return resources.parent / "release" / "ClockLink-1.7.1.clkfw"
