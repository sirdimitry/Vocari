"""One private llama-server and one buffered utterance at a time."""
import asyncio
from contextlib import contextmanager
import http.client
import io
import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import wave
from pathlib import Path

from vocari.logging_setup import get_logger
from vocari.tts import vox_assets as assets
from vocari.tts.base import SynthesisResult, TTSProvider

log = get_logger("tts.vox")
TIMEOUT = 240


def device(listing, engine):
    prefix = {"vulkan": "Vulkan", "cuda": "CUDA"}[engine]
    for line in listing.splitlines():
        match = re.match(r"\s*(" + prefix + r"\d+):\s*(.*)", line)
        if match and "nvidia" in match[2].lower():
            return match[1]
    raise RuntimeError("NVIDIA GPU unavailable")


class VoxProvider(TTSProvider):
    def __init__(self, config):
        self.config = config
        self.serial = threading.Lock()
        self.state = threading.RLock()
        self.proc = self.temp = self.active = None
        self.epoch = 0
        self.status = "Остановлен"

    def _stop(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.kill()
            self.proc.wait(timeout=5)
            self.proc = None
        self.status = "Остановлен"

    def stop(self):
        with self.state:
            self.epoch += 1
            if self.active:
                self.active.set()
            self._stop()
            if not self.active:
                self._clean()

    def _clean(self):
        if self.temp:
            self.temp.cleanup()
            self.temp = None

    def _abort(self, token):
        with self.state:
            token.set()
            if token is self.active:
                self._stop()

    @contextmanager
    def _request(self, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=2 if body is None else TIMEOUT)
        try:
            conn.request("GET" if body is None else "POST", path, body,
                         {"Authorization": "Bearer " + self.key, "Content-Type": "application/json"})
            with conn.getresponse() as response:
                yield response
        finally:
            conn.close()

    def _start(self, token, mode):
        if self.proc and self.proc.poll() is None and self.mode == mode:
            return
        started = time.monotonic()
        engine = "vulkan" if mode == "cpu" else mode
        with self.state:
            self._stop()
        self.status = "Проверка SHA-256 и запуск…"
        self._clean()
        self.temp = tempfile.TemporaryDirectory(dir=assets.ROOT, ignore_cleanup_errors=True)
        cwd = Path(self.temp.name)
        assets.prepare(engine, cwd, token.is_set)
        if token.is_set():
            raise InterruptedError
        exe = str(cwd / "llama-server.exe")
        system = Path(os.environ["SystemRoot"])
        env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "APPDATA")
               if k in os.environ}
        env["PATH"] = str(system / "System32")
        flags = subprocess.CREATE_NO_WINDOW
        args = [exe, "--host", "127.0.0.1", "--parallel", "1", "-c", "1024", "-t", "4", "--no-webui"]
        if mode == "cpu":
            args += ["-ngl", "0", "--no-mmproj-offload", "--device", "none"]
            backend = "cpu"
        else:
            with self.state:
                if token.is_set():
                    raise InterruptedError
                self.proc = probe = subprocess.Popen(
                    [exe, "--list-devices"], cwd=cwd, env=env, creationflags=flags,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                )
            listing, _ = probe.communicate(timeout=20)
            with self.state:
                self._stop()
                if token.is_set() or probe.returncode:
                    raise InterruptedError
                self.status = "Выбор NVIDIA…"
            backend = device(listing.decode(errors="replace"), engine)
            args += ["-ngl", "99", "--device", backend, "--mmproj-device", backend]
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        weights = assets.folder("weights")
        args += ["--port", str(self.port), "-m", str(weights / assets.MODEL),
                 "-mm", str(weights / assets.PROJECTOR)]
        self.key = secrets.token_hex(32)
        env["LLAMA_API_KEY"] = self.key
        with self.state:
            if token.is_set():
                raise InterruptedError
            self.mode = mode
            self.status = "Загрузка модели…"
            self.proc = proc = subprocess.Popen(args, cwd=cwd, env=env, creationflags=flags,
                                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL)
        while not token.wait(0.25) and proc.poll() is None:
            try:
                with self._request("/health") as response:
                    if response.status == 200 and proc.poll() is None:
                        self.backend = backend
                        log.info("backend=%s load=%.2fs", backend, time.monotonic() - started)
                        return
            except (OSError, http.client.HTTPException):
                pass
        raise RuntimeError("Server stopped")

    def _generate(self, text, voice, seed):
        payload = json.dumps({"input": f"({voice}){text}" if voice else text, "seed": seed,
                              "stream": True, "response_format": "pcm16", "n_predict": 512}).encode()
        start = time.monotonic()
        pcm = bytearray()
        with self._request("/tts", payload) as response:
            mime = response.getheader("Content-Type", "").replace(" ", "")
            if response.status != 200 or not mime.startswith("audio/pcm") or "rate=48000" not in mime:
                raise ValueError("Invalid PCM response")
            while chunk := response.read1(65536):
                if not pcm:
                    first = time.monotonic() - start
                pcm.extend(chunk)
                if len(pcm) > 96000 * 180:
                    raise ValueError("PCM limit")
        if not pcm or len(pcm) % 2:
            raise ValueError("Incomplete PCM")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as out:
            out.setparams((1, 2, 48000, 0, "NONE", ""))
            out.writeframes(pcm)
        duration = len(pcm) / 96000
        log.info("backend=%s first_audio=%.2fs duration=%.2fs RTF=%.2f",
                 self.backend, first, duration, (time.monotonic() - start) / duration)
        return SynthesisResult(buf.getvalue(), "wav")

    def _run(self, token, epoch, text):
        with self.serial:
            with self.state:
                if epoch != self.epoch or token.is_set() or not self.config.vox_enabled:
                    raise RuntimeError("VoxCPM2 выключен")
                self.active = token
            try:
                self._start(token, self.config.vox_backend)
                if token.is_set():
                    raise InterruptedError
                self.status = "Синтез…"
                result = self._generate(text, self.config.vox_description, self.config.vox_seed)
                if token.is_set():
                    raise InterruptedError
                self.status = "Готов • " + self.backend
                return result
            except Exception as error:
                cancelled = token.is_set()
                self._abort(token)
                if cancelled:
                    raise InterruptedError from None
                log.warning("VoxCPM2 error=%s", type(error).__name__)
                self.status = "Остановлен • проверьте файлы, драйвер и память GPU"
                raise RuntimeError("VoxCPM2: " + type(error).__name__) from None
            finally:
                with self.state:
                    self.active = None
                    if self.proc is None:
                        self._clean()

    async def synthesize(self, text, voice, lang, rate="+0%"):
        token = threading.Event()
        try:
            return await asyncio.wait_for(asyncio.to_thread(self._run, token, self.epoch, text), TIMEOUT)
        except asyncio.TimeoutError:
            self._abort(token)
            self.status = "Тайм-аут синтеза"
            raise
        except asyncio.CancelledError:
            self._abort(token)
            raise
