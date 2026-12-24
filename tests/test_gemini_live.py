"""Test Gemini Transcribe Live streaming bằng WebSocket giả.

Không có khóa API thật trong môi trường test: mọi kiểm chứng đều qua
fake socket, không khẳng định đã kiểm chứng trực tiếp với Google.
"""
import base64
import json
import threading
import time
import unittest

import numpy as np

from bienbanhop import gemini_live, online_ai
from bienbanhop.settings import Settings


class FakeWS:
    """WebSocket giả: ghi tin gửi, phát tin máy chủ theo kịch bản."""

    def __init__(self, server_messages=(), fail_handshake=False):
        self.sent = []
        self._inbox = list(server_messages)
        self.fail_handshake = fail_handshake
        self.closed = False
        self._setup_done = False
        self._lock = threading.Lock()

    def settimeout(self, timeout):
        pass

    def send(self, data):
        with self._lock:
            self.sent.append(json.loads(data))
        if self.fail_handshake and "setup" in json.loads(data):
            self._inbox.append(json.dumps(
                {"error": {"code": 403, "message": "API key not valid"}}))

    def recv(self):
        # Chờ setup rồi trả setupComplete như máy chủ thật.
        deadline = time.time() + 2
        while time.time() < deadline:
            with self._lock:
                sent_setup = any("setup" in m for m in self.sent)
                if sent_setup and not self._setup_done \
                        and not self.fail_handshake:
                    self._setup_done = True
                    return json.dumps({"setupComplete": {}})
                if self._inbox:
                    return self._inbox.pop(0)
            if self.closed:
                raise ConnectionError("closed")
            time.sleep(0.01)
        raise TimeoutError("fake recv timeout")

    def close(self):
        self.closed = True


def wait_for(predicate, timeout=3.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class ProtocolShapeTest(unittest.TestCase):
    def test_setup_message_shape(self):
        msg = gemini_live.build_setup_message("gemini-transcribe-live-1")
        setup = msg["setup"]
        self.assertEqual(setup["model"],
                         "models/gemini-transcribe-live-1")
        self.assertEqual(setup["generationConfig"]["responseModalities"],
                         ["TEXT"])
        self.assertEqual(
            setup["inputAudioTranscription"]["languageCodes"], ["vi-VN"])
        self.assertIn("sessionResumption", setup)
        self.assertEqual(
            setup["inputAudioTranscription"]["mode"], "VERBATIM")
        self.assertNotIn("realtimeInputConfig", setup)

    def test_setup_with_resumption_handle(self):
        msg = gemini_live.build_setup_message(
            "gemini-transcribe-live-1", resumption_handle="abc")
        self.assertEqual(msg["setup"]["sessionResumption"],
                         {"handle": "abc"})

    def test_audio_chunk_framing(self):
        pcm = gemini_live.float_to_pcm16(np.zeros(1600, dtype=np.float32))
        self.assertEqual(len(pcm), 3200)  # 100 ms PCM16 16 kHz
        msg = gemini_live.build_audio_message(pcm)
        audio = msg["realtimeInput"]["audio"]
        self.assertEqual(audio["mimeType"], "audio/pcm;rate=16000")
        self.assertEqual(base64.b64decode(audio["data"]), pcm)

    def test_parse_partial_final_turn_complete(self):
        # Chữ tạm thật của Live API: interimInputTranscription.
        events = gemini_live.parse_server_message(
            {"serverContent": {
                "interimInputTranscription": {"text": "Xin chào"}}})
        self.assertEqual(events, [("interim", "Xin chào")])
        events = gemini_live.parse_server_message(
            {"server_content": {
                "interim_input_transcription": {"text": "Xin chào"}}})
        self.assertEqual(events, [("interim", "Xin chào")])
        # Chữ chốt cả câu + generationComplete (không phải turnComplete).
        events = gemini_live.parse_server_message(
            {"serverContent": {
                "inputTranscription": {"text": "Xin chào các đồng chí"},
                "generationComplete": True}})
        self.assertIn(("final", "Xin chào các đồng chí"), events)
        self.assertIn(("turn_complete", None), events)

    def test_parse_interim_nested_and_parts(self):
        # Interim lồng sâu / cấp cao nhất / dạng parts đều phải đọc
        # được (v1.0.77: nhận 120 tin, chốt 8 câu, chữ tạm vẫn 0).
        events = gemini_live.parse_server_message(
            {"serverContent": {"x": {
                "interimInputTranscription": {"text": "Tổng đàn"}}}})
        self.assertEqual(events, [("interim", "Tổng đàn")])
        events = gemini_live.parse_server_message(
            {"interim_input_transcription": {
                "parts": [{"text": "heo "}, {"text": "tăng"}]}})
        self.assertEqual(events, [("interim", "heo tăng")])

    def test_parse_resumption_and_go_away(self):
        events = gemini_live.parse_server_message(
            {"sessionResumptionUpdate": {"newHandle": "h1"},
             "goAway": {"timeLeft": "5s"}})
        self.assertIn(("resumption", "h1"), events)
        self.assertTrue(any(k == "go_away" for k, _ in events))


class CheckConnectionTest(unittest.TestCase):
    def test_check_success_returns_model(self):
        model = gemini_live.check_gemini_live(
            "fake-key", connect_fn=lambda key, timeout: FakeWS())
        self.assertEqual(model, "gemini-transcribe-live-1")

    def test_check_auth_error_vietnamese(self):
        with self.assertRaises(gemini_live.GeminiLiveError) as ctx:
            gemini_live.check_gemini_live(
                "bad-key",
                connect_fn=lambda key, timeout: FakeWS(
                    fail_handshake=True))
        self.assertIn("từ chối khóa", str(ctx.exception))

    def test_check_empty_key(self):
        with self.assertRaises(gemini_live.GeminiLiveError):
            gemini_live.check_gemini_live("  ")


class StreamerTest(unittest.TestCase):
    def _streamer(self, ws_factory, rotate_sec=600):
        self.partials, self.finals, self.fallbacks = [], [], []
        streamer = gemini_live.GeminiLiveStreamer(
            "fake-key",
            on_partial=lambda t, s: self.partials.append(t),
            on_final=lambda t, s, e: self.finals.append(t),
            on_status=lambda t: None,
            on_fallback=lambda r: self.fallbacks.append(r),
            clock=lambda: 12.0,
            connect_fn=ws_factory,
            rotate_sec=rotate_sec)
        return streamer

    def test_partial_then_final_commit(self):
        messages = [
            json.dumps({"serverContent": {
                "interimInputTranscription": {"text": "Tổng đàn heo"}}}),
            json.dumps({"serverContent": {
                "inputTranscription": {"text": "Tổng đàn heo tăng"},
                "generationComplete": True}}),
        ]
        ws = FakeWS(server_messages=messages)
        streamer = self._streamer(lambda key, timeout: ws)
        streamer.start()
        streamer.feed(np.zeros(16000, dtype=np.float32))
        self.assertTrue(wait_for(lambda: self.finals))
        streamer.stop()
        self.assertEqual(self.finals, ["Tổng đàn heo tăng"])
        self.assertIn("Tổng đàn heo", self.partials)
        # Âm thanh đã được gửi theo đoạn realtimeInput.
        self.assertTrue(any("realtimeInput" in m for m in ws.sent))

    def test_auth_failure_falls_back(self):
        streamer = self._streamer(
            lambda key, timeout: FakeWS(fail_handshake=True))
        streamer.start()
        self.assertTrue(wait_for(lambda: self.fallbacks))
        streamer.stop()
        self.assertIn("từ chối khóa", self.fallbacks[0])

    def test_reconnect_buffer_and_rotation(self):
        sockets = []

        def factory(key, timeout):
            ws = FakeWS()
            sockets.append(ws)
            return ws

        streamer = self._streamer(factory, rotate_sec=0.3)
        streamer.start()
        self.assertTrue(wait_for(lambda: len(sockets) >= 1))
        # Đệm âm thanh trong lúc xoay phiên: feed liên tục, phiên mới
        # phải mở và nhận được đoạn âm thanh đã đệm.
        for _ in range(20):
            streamer.feed(np.zeros(1600, dtype=np.float32))
            time.sleep(0.05)
        self.assertTrue(wait_for(lambda: len(sockets) >= 2))
        self.assertTrue(wait_for(lambda: any(
            "realtimeInput" in m for ws in sockets for m in ws.sent)))
        streamer.stop()


class SourceIntegrationTest(unittest.TestCase):
    def test_third_source_fields_and_label(self):
        self.assertIn("gemini_live", online_ai.ONLINE_SOURCES)
        visible = online_ai.source_fields_visible("gemini_live")
        self.assertEqual(visible, {"groq": False, "cloudflare": False,
                                   "gemini_live": True})
        settings = Settings(online_source="gemini_live",
                            gemini_api_key="k")
        self.assertEqual(online_ai.online_source_of(settings),
                         "gemini_live")
        self.assertIn("streaming thật",
                      online_ai.online_source_label(settings))
        key, _base, _proxy = online_ai.resolve_endpoint(settings)
        self.assertEqual(key, "k")

    def test_usage_summary_gemini_live(self):
        text = online_ai.format_usage_summary(
            {"gemini_live_seconds": 600}, source="gemini_live")
        self.assertIn("10 phút", text)
        self.assertIn("cải thiện sản phẩm", text)


class GainCountersWatchdogTest(unittest.TestCase):
    def _make(self, tmp, **kw):
        self.partials, self.finals, self.fallbacks = [], [], []
        self.sliced = []
        return gemini_live.GeminiLiveStreamer(
            "fake-key",
            on_partial=lambda t, s: self.partials.append(t),
            on_final=lambda t, s, e: self.finals.append(t),
            on_status=lambda t: None,
            on_fallback=lambda r: self.fallbacks.append(r),
            on_fallback_audio=lambda u: self.sliced.extend(u),
            clock=lambda: 5.0,
            connect_fn=lambda key, timeout: FakeWS(),
            log_path=tmp, **kw)

    def test_quiet_mic_gain_and_counters(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as td:
            log = os.path.join(td, "debug.log")
            streamer = self._make(log)
            quiet = (0.01 * np.sin(
                np.linspace(0, 40, 16000))).astype(np.float32)
            for _ in range(10):
                streamer.feed(quiet)
            stats = streamer.stats()
            self.assertGreater(stats["gain"], 5)
            self.assertGreater(stats["peak"], 0.15)
            self.assertIn("gửi", streamer.status_text())
            self.assertIn("chữ tạm", streamer.status_text())
            self.assertIn("nhận", streamer.status_text())
            content = open(log, encoding="utf-8").read()
            self.assertIn("session_start", content)
            self.assertNotIn("fake-key", content)

    def test_watchdog_slices_buffered_audio(self):
        import os, tempfile
        with tempfile.TemporaryDirectory() as td:
            streamer = self._make(os.path.join(td, "d.log"))
            loud = (0.3 * np.sin(
                np.linspace(0, 80, 16000 * 2))).astype(np.float32)
            streamer.feed(loud)
            # Tiếng nói đã gửi trong phiên này, phiên mở đã lâu:
            # lần đầu nối lại phiên mới, lần hai mới dự phòng hẳn.
            streamer._session_speech_sent = 2.0
            streamer._session_started = time.monotonic() - 9
            self.assertEqual(streamer._check_no_text_watchdog(),
                             "no_text_reconnect")
            self.assertFalse(self.fallbacks)
            streamer._session_speech_sent = 2.0
            streamer._session_started = time.monotonic() - 9
            self.assertEqual(streamer._check_no_text_watchdog(),
                             "fallback")
            self.assertTrue(self.fallbacks)
            self.assertTrue(self.sliced)
            audio, start, end = self.sliced[0]
            self.assertGreater(end, start)
            self.assertGreater(len(audio), 0)

    def test_slice_speech_utterances_energy(self):
        audio = np.zeros(16000 * 3, dtype=np.float32)
        audio[16000:32000] = 0.3
        spans = gemini_live.slice_speech_utterances(audio, 10.0)
        self.assertEqual(len(spans), 1)
        self.assertAlmostEqual(spans[0][1], 11.0, places=1)


if __name__ == "__main__":
    unittest.main()
