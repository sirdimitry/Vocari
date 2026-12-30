import asyncio
import hashlib
import io
import json
import tempfile
import threading
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QMessageBox

from vocari.config.settings import AppConfig
from vocari.rendering.stage import Stage
from vocari.runtime_deps import DownloadCancelled
from vocari.tts import vox_assets as assets
from vocari.tts.tts_queue import TTSQueue
from vocari.tts.vox_provider import VoxProvider, device
from vocari.ui.tts_tab import TTSTab
from vocari.ui.vox_tab import VoxTab


class VoxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["vox", "-platform", "offscreen"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "packs"
        self.enterContext(patch.object(assets, "ROOT", self.root))
        self.config = AppConfig()
        self.provider = VoxProvider(self.config.tts)
        self.addCleanup(self.provider.stop)

    def test_roundtrip(self):
        self.assertFalse(self.config.tts.vox_enabled)
        self.assertEqual(self.config.tts.provider, "edge")
        self.config.tts.vox_seed = 103
        self.config.tts.vox_description = "Тёплый голос"
        self.config.tts.vox_enabled = True
        path = self.root.parent / "test.json"
        self.config.save(path)
        self.assertEqual(AppConfig.load(path).tts, self.config.tts)

    def test_cancel_during_download_cleans_staging(self):
        cancel = threading.Event()
        class Response(io.BytesIO):
            headers = {}
            def read(self, n):
                cancel.set()
                return super().read(n)
        with patch("urllib.request.urlopen", return_value=Response(b"fragment")):
            with self.assertRaises(DownloadCancelled):
                assets.install("weights", Mock(), cancel.is_set)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_modified_runtime_before_execution(self):
        folder = assets.folder("vulkan")
        folder.mkdir(parents=True)
        (folder / "test.zip").write_bytes(b"evil")
        with patch.dict(assets.PACKS, {"weights": [], "vulkan": [("test.zip", 4, "0" * 64)]}):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                assets.prepare("vulkan", self.root, lambda: False)

    def test_serial_and_cancelled_waiter(self):
        p = self.provider
        p.config.vox_enabled = True
        started = threading.Event()
        release = threading.Event()
        def render(text, *_):
            started.set()
            release.wait(5)
            return text

        async def run():
            first = asyncio.create_task(p.synthesize("one", "", ""))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                second = asyncio.create_task(p.synthesize("two", "", ""))
                await asyncio.sleep(.05)
                second.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await second
                self.assertFalse(p.active.is_set())
            finally:
                release.set()
            self.assertEqual(await first, "one")

        p.backend = "Vulkan1"
        with patch.object(p, "_start"), patch.object(p, "_generate", side_effect=render) as gen:
            asyncio.run(run())
            gen.assert_called_once()

    def test_device(self):
        self.assertEqual(device("Vulkan0: Intel\n Vulkan1: NVIDIA GeForce", "vulkan"), "Vulkan1")
        self.assertEqual(device("CUDA0: NVIDIA GeForce", "cuda"), "CUDA0")
        with self.assertRaises(RuntimeError):
            device("Vulkan0: Intel", "vulkan")

    def test_zip(self):
        for name in ("../escape.dll", "dir\\x", "C:/bad", "bad:stream", "/root", "nul"):
            with self.subTest(name=name):
                data = io.BytesIO()
                with zipfile.ZipFile(data, "w") as archive:
                    archive.writestr(name, b"x")
                with self.assertRaises(ValueError):
                    assets.unpack(data, self.root.parent)

    def test_repair_failures_leave_previous_files(self):
        digest = hashlib.sha256(b"good").hexdigest()
        pack = [("https://example.invalid/a", 4, digest), ("https://example.invalid/b", 4, digest)]
        def response(data):
            obj = io.BytesIO(data)
            obj.headers = {"Content-Length": "4"}
            return obj

        with patch.dict(assets.PACKS, {"weights": pack}), patch("urllib.request.urlopen") as get:
            get.side_effect = [response(b"good"), response(b"good")]
            assets.install("weights", Mock(), lambda: False)
            for problem in (response(b"evil"), response(b"ab"), OSError()):
                get.side_effect = [response(b"good"), problem]
                with self.assertRaises((ValueError, OSError)), self.assertLogs("vocari", level="ERROR"):
                    assets.install("weights", Mock(), lambda: False)
                self.assertEqual((self.root / "weights/b").read_bytes(), b"good")
            with self.assertRaises(DownloadCancelled):
                assets.install("weights", Mock(), lambda: True)
            self.assertEqual(list(self.root.iterdir()), [self.root / "weights"])
            self.assertFalse(list(self.root.rglob("*.part")))

    def test_offscreen_controls(self):
        self.config.save = Mock()
        tts = TTSTab(self.config)
        tab = VoxTab(self.config, self.provider, tts.provider_combo, Mock())
        self.addCleanup(tab.shutdown)
        tab.enabled.click()
        self.assertTrue(self.config.tts.vox_enabled)
        self.assertEqual(self.config.tts.provider, "vox")
        self.assertFalse(tts.voice_en_combo.isEnabled())
        self.assertFalse(tab.play.isEnabled())
        self.provider.proc = proc = Mock()
        proc.poll.return_value = None
        tab.enabled.click()
        proc.kill.assert_called_once()
        proc.wait.assert_called_once()
        self.assertEqual(self.config.tts.provider, "vox")
        with self.assertRaises(RuntimeError):
            asyncio.run(self.provider.synthesize("test", "", ""))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            tab.start(0, True)
        self.assertIsNone(tab.task)

    def test_local_queue_cannot_switch_to_cloud(self):
        cfg = self.config
        cfg.tts.provider = "vox"
        cfg.tts.vox_enabled = True
        cfg.tts.max_backlog_messages = 1
        stage = Stage(canvas_width=100)
        window = SimpleNamespace(stage=stage, add_speaker=stage.add, retire_speaker=Mock(),
                                 has_bubble_preview=lambda: False)
        queue = TTSQueue(cfg, {"vox": self.provider, "edge": Mock()}, Mock(), window)
        for _ in range(8):
            self.assertTrue(queue.enqueue("Привет World"))
        self.assertFalse(queue.enqueue("full"))
        inst = stage.instances[0]
        self.assertEqual(len(queue._synthesis_parts(inst)), 1)
        cfg.tts.provider = "edge"
        queue._start_synthesis(inst.id)
        window.retire_speaker.assert_called_once_with(inst.id)
        self.assertFalse(queue._synthesis_jobs)

    def test_json_and_metrics(self):
        p = self.provider
        p.backend = "Vulkan1"
        text = 'private " & | $(cmd) \n Привет'
        @contextmanager
        def reply(path, data):
            self.assertEqual(path, "/tts")
            self.assertEqual(json.loads(data)["input"], "(soft)" + text)
            yield SimpleNamespace(status=200, getheader=lambda *_: "audio/pcm;rate=48000;bits=16",
                                  read1=Mock(side_effect=[b"\x03\x01" * 100, b""]))
        with patch.object(p, "_request", reply), self.assertLogs("vocari", level="INFO") as logs:
            self.assertTrue(p._generate(text, "soft", 123).audio.startswith(b"RIFF"))
        self.assertNotIn("private", str(logs.output))

    def test_timeout_stops_owned_process(self):
        p = self.provider
        p.config.vox_enabled = True
        p.proc = proc = Mock()
        proc.poll.return_value = None
        def block(*args):
            p.active.wait(2)
            raise InterruptedError
        with patch.object(p, "_start"), patch.object(p, "_generate", block), \
                patch("vocari.tts.vox_provider.TIMEOUT", 0.1), self.assertRaises(TimeoutError):
            asyncio.run(p.synthesize("test", "", ""))
        proc.kill.assert_called_once()
        self.assertIsNone(p.proc)

    def test_confirmed_remove_joins_generation(self):
        self.config.save = Mock()
        tts = TTSTab(self.config)
        p = self.provider
        tab = VoxTab(self.config, p, tts.provider_combo, Mock())
        self.addCleanup(tab.shutdown)
        tab.enabled.click()
        assets.folder("weights").mkdir(parents=True)
        started = threading.Event()
        def render(*args):
            started.set()
            p.active.wait(5)
            raise InterruptedError
        def run():
            try:
                asyncio.run(p.synthesize("test", "", ""))
            except (RuntimeError, InterruptedError):
                pass
        with patch.object(p, "_start"), patch.object(p, "_generate", render), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(started.wait(3))
            tab.start(0, True)
            self.assertTrue(tab.task.wait(5000))
            worker.join(3)
            self.assertFalse(worker.is_alive())
            self.app.processEvents()
            self.assertFalse(assets.folder("weights").exists())
