"""ClockLink 上位机与虚拟设备。"""

from pathlib import Path
import sys

__version__ = "2.0.0"
__all__ = ["protocol", "ports", "link", "simulator"]

# The Windows portable runtime imports these pure-Python wheels directly.
for _wheel in sorted((Path(__file__).resolve().parent.parent / "vendor").glob("*.whl")):
    _wheel_path = str(_wheel)
    if _wheel_path not in sys.path:
        sys.path.append(_wheel_path)
