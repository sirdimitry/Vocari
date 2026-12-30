"""Optional local voice design, using the normal playback queue."""
import threading

from PySide6.QtCore import QThread, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from vocari.runtime_deps import DownloadCancelled
from vocari.tts import vox_assets as assets

PRESETS = {
    "Глубокий мужской": "A deep male narrator, warm and calm",
    "Мягкий женский": "A gentle female voice, soft and friendly",
    "Энергичный": "An energetic cheerful voice, bright and expressive",
}


class PackageTask(QThread):
    progress = Signal(int)

    def __init__(self, parent, provider, pack, remove):
        super().__init__(parent)
        self.provider = provider
        self.pack = pack
        self.remove = remove
        self.cancel = threading.Event()
        self.result = ""

    def run(self):
        try:
            with self.provider.serial:
                if self.remove:
                    assets.remove(self.pack)
                    self.result = "Удалено"
                else:
                    assets.install(self.pack, lambda n, total: self.progress.emit(n * 100 // total),
                                   self.cancel.is_set)
                    self.result = "Загружено и проверено"
        except DownloadCancelled:
            self.result = "Загрузка отменена"
        except Exception as exc:
            self.result = f"Ошибка ({type(exc).__name__}). Проверьте сеть и место на диске."


class VoxTab(QWidget):
    def __init__(self, config, provider, combo, queue):
        super().__init__()
        self.config, self.provider, self.combo, self.queue = config, provider, combo, queue
        self.task = None
        cfg = config.tts
        root = QVBoxLayout(self)
        self.enabled = QCheckBox("Включить VoxCPM2 и выбрать для озвучки")
        self.enabled.setChecked(cfg.vox_enabled and cfg.provider == "vox")
        cfg.vox_enabled = self.enabled.isChecked()
        root.addWidget(self.enabled)
        hint = QLabel("Локальный режим • звук начнётся после генерации всей фразы. "
                      "После отключения выберите другой движок вручную на вкладке TTS.")
        hint.setWordWrap(True)
        root.addWidget(hint)
        group = QGroupBox("Модель и движок")
        root.addWidget(group)
        files = QFormLayout(group)
        self.backend = QComboBox()
        for title, key in (("Vulkan • NVIDIA автоматически", "vulkan"),
                           ("CUDA 12.4 • NVIDIA, экспериментально", "cuda"),
                           ("CPU • без ускорения, движок Vulkan", "cpu")):
            self.backend.addItem(title, key)
        self.backend.setCurrentIndex(max(0, self.backend.findData(cfg.vox_backend)))
        files.addRow("Вычисления", self.backend)
        self.rows = []
        for i, label in enumerate(("Модель RU / EN", "Движок")):
            row = QHBoxLayout()
            state = QLabel()
            state.setWordWrap(True)
            download = QPushButton("Скачать")
            delete = QPushButton("Удалить…")
            download.setAccessibleName("Скачать " + label)
            delete.setAccessibleName("Удалить " + label)
            download.clicked.connect(lambda _, index=i: self.start(index, False))
            delete.clicked.connect(lambda _, index=i: self.start(index, True))
            row.addWidget(state, 1)
            row.addWidget(download)
            row.addWidget(delete)
            files.addRow(label, row)
            self.rows.append((state, download, delete))
        self.progress = QProgressBar()
        self.cancel = QPushButton("Отменить")
        self.cancel.clicked.connect(self.cancel_download)
        files.addRow(self.cancel, self.progress)
        self.message = QLabel()
        self.message.setWordWrap(True)
        files.addRow(self.message)
        voice = QGroupBox("Общий голос для русского и английского")
        root.addWidget(voice)
        form = QFormLayout(voice)
        preset = QComboBox()
        preset.addItems(["Своё описание", *PRESETS])
        form.addRow("Вариант", preset)
        self.description = QLineEdit(cfg.vox_description)
        self.description.setMaxLength(200)
        preset.textActivated.connect(self.choose)
        form.addRow("Описание", self.description)
        self.seed = QSpinBox()
        self.seed.setRange(0, 2147483647)
        self.seed.setValue(cfg.vox_seed)
        form.addRow("Seed", self.seed)
        self.phrase = QLineEdit("Привет! Welcome to Vocari!")
        self.phrase.setMaxLength(250)
        form.addRow("Пробная фраза", self.phrase)
        actions = QHBoxLayout()
        save = QPushButton("Сохранить голос")
        save.clicked.connect(self.save)
        self.play = QPushButton("Сохранить и прослушать")
        self.play.clicked.connect(self.listen)
        actions.addWidget(save)
        actions.addWidget(self.play)
        form.addRow(actions)
        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        root.addStretch()
        self.enabled.toggled.connect(self.toggle)
        self.backend.currentIndexChanged.connect(self.change_backend)
        combo.currentIndexChanged.connect(self.provider_changed)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_status)
        self.timer.start(500)
        self.refresh()

    def update_status(self):
        self.status.setText(self.provider.status if self.enabled.isChecked() else "VoxCPM2 выключен")

    def packs(self):
        return ("weights", "cuda" if self.backend.currentData() == "cuda" else "vulkan")

    def refresh(self):
        busy = self.task is not None
        self.backend.setEnabled(not busy)
        self.enabled.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.cancel.setVisible(busy and not self.task.remove)
        for pack, (label, download, delete) in zip(self.packs(), self.rows):
            ready = assets.ready(pack)
            label.setText(f"{assets.size(pack):,} байт\n" + ("на диске" if ready else "нет / неполный"))
            download.setText("Заново" if ready else "Скачать")
            download.setEnabled(not busy)
            delete.setEnabled(not busy and (assets.ROOT / pack).exists())
        self.play.setEnabled(not busy and self.enabled.isChecked() and all(map(assets.ready, self.packs())))
        self.update_status()

    def toggle(self, checked):
        self.config.tts.vox_enabled = checked
        if checked:
            self.combo.setCurrentIndex(self.combo.findData("vox"))
        else:
            self.provider.stop()
            self.queue.stop_vox()
        self.config.save()
        self.refresh()

    def provider_changed(self):
        if self.combo.currentData() != "vox":
            self.enabled.setChecked(False)

    def change_backend(self):
        self.provider.stop()
        self.queue.stop_vox()
        self.config.tts.vox_backend = self.backend.currentData()
        self.config.save()
        self.refresh()

    def choose(self, title):
        self.description.setText(PRESETS.get(title, ""))

    def save(self):
        self.config.tts.vox_description = self.description.text().strip()
        self.config.tts.vox_seed = self.seed.value()
        self.config.save()
        self.message.setText("Описание и seed сохранены")

    def listen(self):
        text = self.phrase.text().strip()
        if text:
            self.save()
            ok = self.queue.enqueue(text[:self.config.tts.max_chars])
            self.message.setText("Пробная фраза в очереди" if ok else "Очередь заполнена")

    def start(self, index, remove):
        pack = self.packs()[index]
        if remove:
            name = "модель обоих языков" if not index else "движок " + pack
            answer = QMessageBox.question(self, "VoxCPM2", f"Остановить синтез и удалить {name}?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self.enabled.setChecked(False)
        self.provider.stop()
        self.task = PackageTask(self, self.provider, pack, remove)
        self.task.progress.connect(self.progress.setValue)
        self.task.finished.connect(self.finished)
        self.progress.setValue(0)
        self.message.setText("Удаление…" if remove else "Загрузка с проверкой SHA-256…")
        self.refresh()
        self.task.start()

    def cancel_download(self):
        if self.task:
            self.task.cancel.set()
            self.message.setText("Отмена загрузки…")

    @Slot()
    def finished(self):
        self.task.wait()
        self.message.setText(self.task.result)
        self.task.deleteLater()
        self.task = None
        self.refresh()

    def shutdown(self):
        self.timer.stop()
        self.provider.stop()
        if self.task:
            self.task.cancel.set()
            self.task.wait()
