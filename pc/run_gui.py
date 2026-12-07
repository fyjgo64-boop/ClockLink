"""ClockLink 上位机启动器。

直接运行::

    python run_gui.py
    python run_gui.py --demo
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from clocklink.gui import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
