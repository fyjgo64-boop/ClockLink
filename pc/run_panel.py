"""从源码启动仪表台，优先使用系统中的 pyserial。"""

import sys
from importlib.util import find_spec
from pathlib import Path

root = Path(__file__).resolve().parent
if str(root) not in sys.path:
    sys.path.insert(0, str(root))

if find_spec("serial") is None:
    wheel = root / "vendor" / "pyserial-3.5-py2.py3-none-any.whl"
    if wheel.is_file():
        sys.path.insert(0, str(wheel))

from clocklink.panel_server import main

if __name__ == "__main__":
    raise SystemExit(main())
