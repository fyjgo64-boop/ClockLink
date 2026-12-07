from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QLineEdit, QWidget

from .artwork import Glass
from .dashboard_parts import box
from .firmware_image import load_app_hex, pack_firmware
from .resources import bundled_firmware_name, bundled_firmware_path
from .style import button, label


class FirmwarePage(QWidget):
    def __init__(self, motion, on_install):
        super().__init__()
        self.on_install = on_install
        self.can_install = False
        self.bundled_path = bundled_firmware_path()
        self.bundled_name = bundled_firmware_name(self.bundled_path)
        self.local_update = None

        layout = box(self, 0, 13)
        summary = Glass(motion, "link")
        status = QHBoxLayout(summary)
        status.setContentsMargins(18, 12, 18, 12)
        status.addWidget(label("设备当前固件", "heading"))
        status.addStretch()
        self.current = label("连接设备后读取版本", "accent")
        status.addWidget(self.current)
        layout.addWidget(summary)

        options = QHBoxLayout()
        options.setSpacing(13)
        embedded = Glass(motion)
        embedded_layout = box(embedded)
        embedded_layout.addWidget(label("内置固件", "heading"))
        name = self.bundled_name if self.bundled_path.is_file() else "内置固件文件缺失"
        embedded_layout.addWidget(label(name, "accent"))
        embedded_layout.addStretch()
        self.install_bundled = button("安装内置固件", self.use_bundled, primary=True)
        embedded_action = QHBoxLayout()
        embedded_action.addWidget(self.install_bundled)
        embedded_action.addStretch()
        embedded_layout.addLayout(embedded_action)
        options.addWidget(embedded, 1)

        local = Glass(motion)
        local_layout = box(local)
        local_layout.addWidget(label("本地固件", "heading"))
        file_row = QHBoxLayout()
        self.filename = QLineEdit()
        self.filename.setReadOnly(True)
        self.filename.setPlaceholderText("Keil 生成的 APP HEX")
        self.filename.setAccessibleName("所选 HEX 文件")
        file_row.addWidget(self.filename, 1)
        self.browse = button("选择 HEX…", self.choose_hex)
        file_row.addWidget(self.browse)
        local_layout.addLayout(file_row)
        self.file_error = label(role="ring")
        self.file_error.setWordWrap(True)
        self.file_error.hide()
        local_layout.addWidget(self.file_error)
        local_layout.addStretch()
        self.install_hex = button("安装所选 HEX", self.use_hex, primary=True)
        local_action = QHBoxLayout()
        local_action.addWidget(self.install_hex)
        local_action.addStretch()
        local_layout.addLayout(local_action)
        options.addWidget(local, 1)
        layout.addLayout(options)
        layout.addStretch()
        self.set_device(None, False)

    def set_device(self, board, can_install):
        self.can_install = can_install
        if board is None:
            status = "连接设备后读取版本"
        elif board["simulated"]:
            status = "模拟设备"
        else:
            status = f"{board['info'].get('FW', '—')} · {board['port']}"
            if board["info"].get("IAP") != "1":
                status += " · 需预装 Bootloader"
        self.current.setText(status)
        self.install_bundled.setEnabled(can_install and self.bundled_path.is_file())
        self.install_hex.setEnabled(can_install and self.local_update is not None)

    def choose_hex(self):
        selected, _ = QFileDialog.getOpenFileName(self, "选择 Keil APP HEX", "", "Keil APP HEX (*.hex)")
        if not selected:
            return
        path = Path(selected)
        self.filename.setText(path.name)
        self.filename.setToolTip(str(path))
        self.local_update = None
        try:
            if path.suffix.lower() != ".hex":
                raise ValueError("请选择 Keil 生成的 APP .hex 文件。")
            self.local_update = (path, pack_firmware(load_app_hex(path)))
        except UnicodeError:
            self.file_error.setText("文件内容无法读取为 Intel HEX。")
        except OSError:
            self.file_error.setText("无法读取选中的 HEX 文件。")
        except ValueError as error:
            self.file_error.setText(str(error))
        self.file_error.setVisible(self.local_update is None)
        self.install_hex.setEnabled(self.can_install and self.local_update is not None)

    def use_bundled(self):
        self.on_install(self.bundled_path, self.bundled_name)

    def use_hex(self):
        if self.local_update is not None:
            path, package = self.local_update
            self.on_install(path, path.name, package)
