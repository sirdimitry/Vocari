"""Tray -> "О программе...": the app icon, name/version, and a credit line —
nothing configurable here, it's a static info popup."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from vocari.__version__ import __version__
from vocari.branding import app_icon

REPO_URL = "https://github.com/sirdimitry/Vocari"


class AboutDialog(QDialog):
    def __init__(self, parent=None, *, updates=None):
        super().__init__(parent)
        self.setWindowTitle("О программе")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(420, 400)

        root = QVBoxLayout(self)
        root.setSpacing(12)
        root.addStretch()

        icon_label = QLabel()
        icon_label.setPixmap(app_icon().pixmap(96, 96))
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(icon_label)

        name_label = QLabel("Vocari VoxCPM2 Preview")
        name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name_font = name_label.font()
        name_font.setPointSize(name_font.pointSize() + 8)
        name_font.setBold(True)
        name_label.setFont(name_font)
        root.addWidget(name_label)

        version_label = QLabel(f"версия {__version__}")
        version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version_label.setStyleSheet("color: gray;")
        root.addWidget(version_label)

        credit_label = QLabel('<a href="https://github.com/sirdimitry">@sirdimitry</a>')
        credit_label.setOpenExternalLinks(True)
        credit_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(credit_label)

        link_label = QLabel(f'<a href="{REPO_URL}">{REPO_URL.removeprefix("https://")}</a>')
        link_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        link_label.setOpenExternalLinks(True)
        root.addWidget(link_label)
        for url, title in (
            ("https://github.com/OpenBMB/VoxCPM", "OpenBMB/VoxCPM · Apache-2.0"),
            ("https://github.com/ggml-org/llama.cpp", "ggml-org/llama.cpp · MIT"),
            ("https://huggingface.co/ggml-org/VoxCPM2-GGUF", "ggml-org/VoxCPM2-GGUF · Apache-2.0"),
        ):
            link = QLabel(f'<a href="{url}">{title}</a>')
            link.setAlignment(Qt.AlignmentFlag.AlignCenter)
            link.setOpenExternalLinks(True)
            root.addWidget(link)

        root.addStretch()

        if updates is not None:
            self.updates = updates
            self.update_status = QLabel()
            self.update_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.update_status.setWordWrap(True)
            root.addWidget(self.update_status)
            actions = QHBoxLayout()
            self.check_button = QPushButton("Проверить обновления")
            self.check_button.clicked.connect(lambda: updates.check(manual=True))
            self.update_button = QPushButton("Обновить")
            self.update_button.setToolTip("Открыть страницу релиза на GitHub в браузере")
            self.update_button.clicked.connect(updates.open_release)
            actions.addWidget(self.check_button)
            actions.addWidget(self.update_button)
            root.addLayout(actions)
            updates.changed.connect(self.refresh_update)
            self.refresh_update()

        button_row = QHBoxLayout()
        button_row.addStretch()
        close_button = QPushButton("Закрыть")
        close_button.clicked.connect(self.close)
        button_row.addWidget(close_button)
        button_row.addStretch()
        root.addLayout(button_row)

    def refresh_update(self):
        self.update_status.setText(self.updates.message)
        self.check_button.setEnabled(not self.updates.busy)
        self.update_button.setVisible(bool(self.updates.release) and not self.updates.busy)
