"""Khởi động nhanh: bấm ghi là ghi ngay, chữ đầu trong vài giây.

Bao phủ: nhớ mô hình Gemini dùng được, hạn chót kết nối phiên đầu
chuyển dự phòng + phát lại âm thanh đệm, nạp Whisper từ đĩa không
chờ mạng, làm nóng nền một lần.
"""
import json
import os
import sys
import tempfile
import time
import types
import unittest

import numpy as np

from bienbanhop import gemini_live
from bienbanhop.transcriber import (
    ModelManager, StreamingTranscriber, model_is_cached)


def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class FakeWS:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail
        self._setup_sent = False

    def settimeout(self, _t):
        pass

    def send(self, message):
        self.sent.append(message)
        if '"setup"' in message:
            self._setup_sent = True

    def recv(self):
        if self.fail:
            raise RuntimeError("1008 policy")
        if self._setup_sent:
            self._setup_sent = False
            return json.dumps({"setupComplete": {}})
        time.sleep(0.05)
        raise TimeoutError("timed out")

    def close(self):
        pass


class ModelCacheTest(unittest.TestCase):
    def test_remember_and_read_back(self):
        with tempfile.TemporaryDirectory() as td:
            log = os.path.join(td, "d.log")
            self.assertEqual(gemini_live.cached_live_model(log), "")
            gemini_live.remember_live_model("gemini-4-live", log)
            self.assertEqual(
                gemini_live.cached_live_model(log), "gemini-4-live")
            gemini_live.remember_live_model("model-la", log)
            self.assertEqual(
                gemini_live.cached_live_model(log), "gemini-4-live")

    def test_preferred_model_tried_first(self):
        tried = []

        def factory(key, timeout):
            return FakeWS()

        orig = gemini_live._handshake

        def spy(ws, model, resumption_handle="", timeout=5.0):
            tried.append(model)
            return orig(ws, model, resumption_handle, timeout)

        with tempfile.TemporaryDirectory() as td:
            log = os.path.join(td, "d.log")
            gemini_live.remember_live_model("gemini-4-live", log)
            streamer = gemini_live.GeminiLiveStreamer(
                "fake-key", on_partial=lambda t, s: None,
                on_final=lambda t, s, e: None,
                on_status=lambda t: None,
                on_fallback=lambda r: None,
                clock=lambda: 0.0, connect_fn=factory, log_path=log)
            self.assertEqual(streamer.model, "gemini-4-live")
            gemini_live._handshake = spy
            try:
                streamer.start()
                self.assertTrue(wait_for(lambda: streamer.healthy))
            finally:
                gemini_live._handshake = orig
                streamer.stop()
            self.assertEqual(tried[0], "gemini-4-live")


class FirstConnectDeadlineTest(unittest.TestCase):
    def test_slow_connect_falls_back_within_deadline(self):
        fallbacks, sliced = [], []

        def slow_factory(key, timeout):
            time.sleep(min(timeout, 0.4))
            raise RuntimeError("mạng chậm")

        with tempfile.TemporaryDirectory() as td:
            streamer = gemini_live.GeminiLiveStreamer(
                "fake-key", on_partial=lambda t, s: None,
                on_final=lambda t, s, e: None,
                on_status=lambda t: None,
                on_fallback=lambda r: fallbacks.append(r),
                on_fallback_audio=lambda u: sliced.extend(u),
                clock=lambda: 2.0, connect_fn=slow_factory,
                log_path=os.path.join(td, "d.log"),
                first_connect_deadline=1.2)
            loud = (0.3 * np.sin(
                np.linspace(0, 80, 16000 * 2))).astype(np.float32)
            started = time.monotonic()
            streamer.start()
            streamer.feed(loud)
            self.assertTrue(wait_for(lambda: fallbacks, timeout=6))
            elapsed = time.monotonic() - started
            streamer.stop()
            # Trước đây đường này kéo dài nhiều phút; nay bị chặn
            # bởi hạn chót phiên đầu + một lượt kết nối đang dở.
            self.assertLess(elapsed, 4.0)
            self.assertTrue(sliced)  # âm thanh đệm được phát lại


class LocalFilesOnlyTest(unittest.TestCase):
    def test_cached_model_loads_without_network_check(self):
        calls = {}

        class FakeWhisper:
            def __init__(self, name, **kwargs):
                calls.update(kwargs)
                calls["name"] = name

        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisper
        old = sys.modules.get("faster_whisper")
        sys.modules["faster_whisper"] = fake_module
        try:
            with tempfile.TemporaryDirectory() as td:
                snap = os.path.join(
                    td, "models--Systran--faster-whisper-small",
                    "snapshots", "abc")
                os.makedirs(snap)
                with open(os.path.join(snap, "model.bin"), "wb") as fh:
                    fh.write(b"x")
                self.assertTrue(model_is_cached("small", [td]))
                self.assertFalse(model_is_cached("medium", [td]))
                os.environ["HF_HUB_CACHE"] = td
                try:
                    ModelManager().get("small", "cpu")
                finally:
                    del os.environ["HF_HUB_CACHE"]
        finally:
            if old is None:
                sys.modules.pop("faster_whisper", None)
            else:
                sys.modules["faster_whisper"] = old
        self.assertTrue(calls.get("local_files_only"))


class PrewarmTest(unittest.TestCase):
    def test_prewarm_runs_once(self):
        transcriber = StreamingTranscriber(
            models=ModelManager(),
            on_segment=lambda s: None, on_status=lambda t: None,
            on_error=lambda t: None, speaker_provider=lambda: "")
        preloads = []
        transcriber._preload = lambda: preloads.append(1)
        transcriber.prewarm()
        transcriber.prewarm()
        self.assertTrue(wait_for(lambda: preloads))
        time.sleep(0.1)
        self.assertEqual(len(preloads), 1)


if __name__ == "__main__":
    unittest.main()
