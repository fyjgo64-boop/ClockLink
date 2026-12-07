from PyInstaller.utils.hooks.qt import add_qt6_dependencies


# The OLED preview only uses QtQml's QJSEngine.
hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
