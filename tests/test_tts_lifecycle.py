import asyncio
import io
import threading
import time
import unittest
from unittest.mock import Mock, patch

import numpy as np
import sounddevice as sd
import soundfile as sf
from PySide6.QtWidgets import QApplication

from vocari.config.settings import AppConfig
from vocari.rendering.stage import Stage
from vocari.tts.tts_queue import TTSQueue
from vocari.tts.audio_player import AudioPlayer
from vocari.tts.silero_provider import SileroTTSProvider
from vocari.tts.synthesis_worker import SynthesisPart, SynthesisWorker


class PlaybackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["audio", "-platform", "offscreen"])

    def setUp(self):
        self.player = AudioPlayer()
        self.done = Mock()
        factory = patch.object(sd, "OutputStream")
        self.output = factory.start()
        self.addCleanup(factory.stop)
        self.addCleanup(self.player.stop)
        self.stream = self.output.return_value
        self.stream.latency = 0
        self.stream.active = True
        buf = io.BytesIO()
        sf.write(buf, np.full(5, 0.5), 48000, format="WAV")
        self.wav = buf.getvalue()

    def play(self):
        self.player.play(self.wav, 1, self.done, Mock(), Mock(), Mock())

    def test_partial_last_block_and_device_drain(self):
        self.play()
        callback = self.output.call_args.kwargs["callback"]
        data = np.empty((3, 1), dtype="float32")
        callback(data, 3, None, None)
        np.testing.assert_array_equal(data[:, 0], [0.5] * 3)
        with self.assertRaises(sd.CallbackStop):
            callback(data, 3, None, None)
        np.testing.assert_array_equal(data[:, 0], [0.5, 0.5, 0])
        self.player._start_time -= 1
        self.player._on_tick()
        self.done.assert_not_called()
        self.stream.active = False
        self.player._on_tick()
        self.player._on_tick()
        self.stream.close.assert_called_once()
        self.done.assert_called_once_with()

    def test_replace_stop_and_skip(self):
        self.play()
        self.play()
        self.player.stop()
        self.player.stop()
        self.done.assert_not_called()
        self.play()
        self.player.skip()
        self.assertEqual(self.stream.close.call_count, 3)
        self.done.assert_called_once_with()
        self.assertFalse(self.player._timer.isActive())

    def test_failed_start_releases_stream_and_advances(self):
        self.stream.start.side_effect = RuntimeError()
        with self.assertLogs("vocari", level="ERROR"):
            self.play()
        self.stream.close.assert_called_once()
        self.done.assert_called_once_with()

    def test_stalled_stream_has_bounded_drain_time(self):
        self.play()
        self.player._start_time -= 10
        with self.assertLogs("vocari", level="WARNING"):
            self.player._on_tick()
        self.stream.close.assert_called_once()
        self.done.assert_called_once_with()

    def test_skip_cancels_both_delayed_callbacks(self):
        stage = Stage(canvas_width=100)
        window = Mock(stage=stage)
        config = AppConfig()
        config.render.pre_speech_delay_ms = 1000
        config.render.post_speech_hold_ms = 1000
        queue = TTSQueue(config, {}, self.player, window)
        speaker = stage.add("test")
        queue._speaker_arrived_at = time.monotonic()
        queue._on_synthesized(speaker.id, self.wav, "")
        before, = queue._deferred_timers
        queue.skip_current()
        self.assertFalse(before.isActive())
        self.output.assert_not_called()
        queue._retire_after_hold(speaker.id)
        after, = queue._deferred_timers
        queue.skip_current()
        self.assertFalse(after.isActive())
        self.assertFalse(queue._deferred_timers)
        self.assertEqual(window.retire_speaker.call_count, 2)

    def test_close_failure_does_not_stall_queue(self):
        self.play()
        self.stream.active = False
        self.stream.close.side_effect = RuntimeError()
        with self.assertLogs("vocari", level="ERROR"):
            self.player._on_tick()
        self.done.assert_called_once_with()
        self.assertIsNone(self.player._stream)


class SynthesisTests(unittest.TestCase):
    def test_cancelled_worker_waits_for_native_call(self):
        entered, release, exited = threading.Event(), threading.Event(), threading.Event()

        def apply(**kwargs):
            entered.set()
            release.wait(5)
            exited.set()
            return Mock(numpy=lambda: np.zeros(16))

        provider = SileroTTSProvider()
        provider._models["ru"] = Mock(apply_tts=apply)
        worker = SynthesisWorker(provider, [SynthesisPart("a", "voice", "ru")], "", 1)
        thread = threading.Thread(target=worker.run)
        thread.start()
        try:
            self.assertTrue(entered.wait(3))
            worker.cancel()
            thread.join(0.1)
            self.assertTrue(thread.is_alive())
        finally:
            release.set()
            thread.join(5)
        self.assertTrue(exited.is_set())
        self.assertFalse(thread.is_alive())

    def test_skip_cannot_overlap_native_calls(self):
        entered, release, second = threading.Event(), threading.Event(), threading.Event()

        def apply(text, **kwargs):
            if text == "old":
                entered.set()
                release.wait(5)
            else:
                second.set()
            return Mock(numpy=lambda: np.zeros(16))

        provider = SileroTTSProvider()
        provider._models["ru"] = Mock(apply_tts=apply)

        async def run():
            old = asyncio.create_task(provider.synthesize("old", "voice", "ru"))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                old.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await old
                new = asyncio.create_task(provider.synthesize("new", "voice", "ru"))
                self.assertFalse(await asyncio.to_thread(second.wait, 0.1))
            finally:
                release.set()
            self.assertTrue((await new).audio)
            self.assertTrue(second.is_set())

        asyncio.run(run())
