"""Read public GitHub release metadata only. Never fetch an asset or follow redirects."""
import http.client
import json
import re
import threading
import time
from queue import Empty, SimpleQueue

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices

from vocari.__version__ import __version__
from vocari.paths import app_root

BASE = "https://github.com/sirdimitry/Vocari/releases/tag/"
API = "/repos/sirdimitry/Vocari/releases"
VERSION = (r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
           r"(?:-[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*)?(?:\+[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*)?")
INSTALLER = re.compile(r"Vocari(?:VoxCPM2Preview)?Setup-(" + VERSION + r")\.exe", re.I)


def version_key(value):
    """SemVer precedence, ignoring build metadata."""
    if len(value) > 100 or not re.fullmatch(VERSION, value):
        raise ValueError("Invalid version")
    core, _, pre = value.split("+")[0].partition("-")
    parts = []
    for field in pre.split(".") if pre else ():
        if field.isdigit() and len(field) > 1 and field.startswith("0"):
            raise ValueError("Invalid numeric identifier")
        parts.append((0, int(field)) if field.isdigit() else (1, field))
    return tuple(map(int, core.split("."))), not pre, parts


def release_version(row):
    if not isinstance(row, dict) or row.get("draft") is not False:
        return None
    tag = row.get("tag_name")
    if (not isinstance(tag, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,127}", tag)
            or tag.lower().startswith("runtime-deps") or row.get("html_url") != BASE + tag):
        return None
    assets = row.get("assets", [])
    if not isinstance(assets, list):
        return None
    versions = []
    for asset in assets:
        if isinstance(asset, dict) and isinstance(asset.get("name"), str):
            match = INSTALLER.fullmatch(asset["name"])
            if match:
                versions.append(match[1])
    if versions:
        return max(versions, key=version_key)
    if assets:
        return None
    title = row.get("name")
    if title is None:
        title = ""
    if not isinstance(title, str) or re.search(r"\b(?:linux|arch|endeavouros|runtime)\b", title, re.I):
        return None
    if re.fullmatch("v?" + VERSION, tag):
        return tag.removeprefix("v")
    match = re.match(r"^Vocari(?: VoxCPM2 Preview)?\s+v?(" + VERSION + r")(?=\s|$)", title, re.I)
    if match:
        return match[1]
    return None


def newest(rows, current=__version__):
    best = version_key(current)
    result = None
    for row in rows:
        try:
            candidate = release_version(row)
            if candidate and version_key(candidate) > best:
                best = version_key(candidate)
                result = candidate, row["tag_name"]
        except ValueError:
            continue
    return result


def fetch(cancel):
    deadline = time.monotonic() + 12
    rows = []
    for page in range(1, 11):
        if cancel.is_set() or time.monotonic() >= deadline:
            raise TimeoutError
        conn = http.client.HTTPSConnection("api.github.com", timeout=5)
        try:
            conn.request("GET", f"{API}?per_page=100&page={page}",
                         headers={"User-Agent": "Vocari-UpdateCheck", "Accept": "application/vnd.github+json"})
            with conn.getresponse() as response:
                if response.status != 200:
                    raise OSError("GitHub API unavailable")
                data = json.loads(response.read(4 << 20))
                if not isinstance(data, list):
                    raise ValueError("Expected release list")
                rows.extend(data)
                if len(data) < 100:
                    return newest(rows)
        finally:
            conn.close()
    raise ValueError("Too many releases")


def _worker(cancel, results):
    # No QObject references in the worker, even during interpreter shutdown.
    try:
        results.put((True, fetch(cancel)))
    except Exception:
        results.put((False, None))


class Updates(QObject):
    changed = Signal()
    available = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.release = None
        self.message = ""
        self.busy = False
        self.closed = False
        self.seen = set()
        self.poll = QTimer(self)
        self.poll.timeout.connect(self._receive)
        self.startup = QTimer(self)
        self.startup.setSingleShot(True)
        self.startup.timeout.connect(self.check)
        self.startup.start(3000)

    def check(self, manual=False):
        if self.closed:
            return
        self.startup.stop()
        if self.busy:
            self.manual |= manual
            return
        self.busy = True
        self.manual = manual
        self.message = "Проверка обновлений…"
        self.results = SimpleQueue()
        self.cancel = threading.Event()
        self.deadline = time.monotonic() + 15
        self.poll.start(150)
        threading.Thread(target=_worker, args=(self.cancel, self.results), daemon=True).start()
        self.changed.emit()

    def _receive(self):
        if self.closed or not self.busy:
            return
        try:
            ok, release = self.results.get_nowait()
        except Empty:
            if time.monotonic() < self.deadline:
                return
            self.cancel.set()
            ok, release = False, None
        self.poll.stop()
        self.busy = False
        self.release = release
        if not ok:
            self.message = "Не удалось проверить обновления. Повторите позже." if self.manual else ""
        elif release:
            version, _ = release
            self.message = f"Доступна версия {version}"
            marker = app_root() / ".last-update-notice"
            try:
                if marker.exists():
                    self.seen.update(marker.read_text("ascii").splitlines())
            except (OSError, UnicodeError):
                pass
            if version not in self.seen:
                self.seen.add(version)
                if not self.manual:
                    self.available.emit(version)
                try:
                    with marker.open("a", encoding="ascii") as output:
                        output.write(version + "\n")
                except OSError:
                    pass
        else:
            self.message = "Более новых версий нет."
        self.changed.emit()

    def open_release(self):
        if self.release and not self.closed:
            QDesktopServices.openUrl(QUrl(BASE + self.release[1]))

    def shutdown(self):
        self.closed = True
        self.startup.stop()
        self.poll.stop()
        if self.busy:
            self.cancel.set()
            self.busy = False
