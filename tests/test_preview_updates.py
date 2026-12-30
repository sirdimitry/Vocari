import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from vocari import updates
from vocari.ui.about_dialog import AboutDialog


def entry(version, tag=None, **extra):
    tag = tag or "v" + version
    return dict({"tag_name": tag, "html_url": updates.BASE + tag, "draft": False,
                 "name": "Vocari " + version,
                 "assets": [{"name": "VocariSetup-" + version + ".exe"}]}, **extra)


class Releases(unittest.TestCase):
    def test_precedence(self):
        ordered = ["0.28.9", "0.29.0-preview.1", "0.29.0-preview.2", "0.29.0-preview.10",
                   "0.29.0", "0.30.0-alpha", "1.0.0"]
        self.assertEqual(sorted(reversed(ordered), key=updates.version_key), ordered)
        self.assertEqual(updates.version_key("1.0.0+build"), updates.version_key("1.0.0"))
        self.assertIsNone(updates.newest([entry("0.28.2", "latest"), entry("0.29.0-preview.1")],
                                         "0.29.0-preview.1"))
        self.assertEqual(updates.newest([entry("0.29.0"), entry("0.29.0-preview.10", prerelease=True)],
                                        "0.29.0-preview.1")[0], "0.29.0")

    def test_preview_asset_and_legacy_title(self):
        item = entry("0.30.0-preview.2", prerelease=True,
                     assets=[{"name": "VocariVoxCPM2PreviewSetup-0.30.0-preview.2.exe"}])
        self.assertEqual(updates.newest([item, entry("0.29.0", "latest")], "0.29.0-preview.1")[0],
                         "0.30.0-preview.2")
        self.assertEqual(updates.newest([entry("0.31.1", name=None, assets=[])], "0.30.0")[0], "0.31.1")
        self.assertEqual(updates.newest([entry("0.31.0", "latest", assets=[])], "0.30.0"),
                         ("0.31.0", "latest"))

    def test_filter(self):
        rows = [None, {}, entry("1.0.0", draft=True), entry("1.0.0", "runtime-deps-foo"),
                entry("1.0.0", assets=[{"name": "torch.zip"}]),
                entry("1.0.0", assets=[{"name": "vocari-bin.pkg.tar.zst"}]),
                entry("1.0.0", html_url=updates.BASE + "wrong"),
                entry("1.0.0", html_url="https://github.com.evil.example/tag/v1.0.0"),
                entry("1.0.0", "../malicious"), entry("0.40.0-preview.01"),
                entry("bad", assets=[{}]), entry("1.0.0", assets=None)]
        self.assertIsNone(updates.newest(rows, "0.28.0"))

    def test_http(self):
        with patch.object(updates.http.client, "HTTPSConnection") as factory:
            conn = factory.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps([entry("2.0.0")]).encode()
            self.assertEqual(updates.fetch(threading.Event())[0], "2.0.0")
            self.assertEqual(factory.call_args.args[0], "api.github.com")
            self.assertEqual(set(conn.request.call_args.kwargs["headers"]), {"User-Agent", "Accept"})
            for bad in (b"{}", b"invalid"):
                response.read.return_value = bad
                with self.assertRaises(ValueError):
                    updates.fetch(threading.Event())
            response.status = 403
            with self.assertRaises(OSError):
                updates.fetch(threading.Event())
            conn.request.side_effect = TimeoutError
            with self.assertRaises(TimeoutError):
                updates.fetch(threading.Event())


class UpdateUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["updates", "-platform", "offscreen"])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(updates, "app_root", return_value=Path(temp.name)))
        self.service = updates.Updates()
        self.addCleanup(self.service.shutdown)
        self.dialog = AboutDialog(updates=self.service)
        self.addCleanup(self.dialog.close)

    def complete(self):
        end = time.monotonic() + 2
        while self.service.busy and time.monotonic() < end:
            self.service._receive()
            time.sleep(.005)
        self.assertFalse(self.service.busy)

    def test_notify_once_then_manual_browser_only(self):
        events = []
        self.service.available.connect(events.append)
        with patch.object(updates, "fetch", return_value=("1.0.0", "v1.0.0")), \
                patch.object(updates.QDesktopServices, "openUrl") as browser:
            for _ in range(2):
                self.service.check()
                self.complete()
            self.assertEqual(events, ["1.0.0"])
            self.dialog.check_button.click()
            self.complete()
            browser.assert_not_called()
            self.dialog.update_button.click()
            self.assertEqual(browser.call_args.args[0].toString(), updates.BASE + "v1.0.0")

    def test_error_and_shutdown(self):
        with patch.object(updates, "fetch", side_effect=TimeoutError):
            self.service.check()
            self.complete()
            self.assertFalse(self.service.message)
            self.dialog.check_button.click()
            self.complete()
            self.assertIn("Не удалось", self.dialog.update_status.text())
        with patch.object(updates, "fetch", side_effect=lambda event: event.wait(1)):
            self.service.check()
            self.service.shutdown()
            self.assertTrue(self.service.cancel.is_set())
            self.assertFalse(self.service.poll.isActive())
            self.assertFalse(self.service.startup.isActive())
