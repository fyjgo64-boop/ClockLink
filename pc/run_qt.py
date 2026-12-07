import argparse
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QMessageBox

from clocklink_qt import VERSION
from clocklink_qt.brand import app_icon
from clocklink_qt.resources import desktop_paths
from clocklink_qt.style import apply_style
from clocklink_qt.taskbar import configure_taskbar
from clocklink_qt.window import MainWindow


def main():
    folder, runtime = desktop_paths()
    name = "clocklink-core.exe" if sys.platform == "win32" else "clocklink-core"
    backend = folder / name if getattr(sys, "frozen", False) else folder / "rust-core" / "target" / "release" / name
    parser = argparse.ArgumentParser(description="ClockLink PySide6 桌面上位机")
    parser.add_argument("--backend", type=Path, default=backend)
    parser.add_argument("--data", type=Path, default=runtime / "data")
    parser.add_argument("--port", default="")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--guide", action="store_true")
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("ClockLink")
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("ClockLink")
    icon = app_icon()
    app.setWindowIcon(icon)
    translator = QTranslator(app)
    if translator.load(QLocale(QLocale.Language.Chinese, QLocale.Country.China), "qtbase", "_",
                       QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    apply_style(app)
    if not args.backend.is_file():
        QMessageBox.critical(None, "无法启动 ClockLink", "找不到 Rust 核心。请先编译，或用 --backend 指定可执行文件。")
        return 1
    window = MainWindow(args.backend.resolve(), args.data.resolve(),
                        demo=args.demo, port=args.port, guide=args.guide)
    window.setWindowIcon(icon)
    screen = QGuiApplication.primaryScreen()
    if screen:
        geometry = screen.availableGeometry()
        window.resize(min(window.width(), geometry.width() - 24), min(window.height(), geometry.height() - 30))
        window.move(geometry.center() - window.rect().center())
    window.show()
    configure_taskbar(window)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
