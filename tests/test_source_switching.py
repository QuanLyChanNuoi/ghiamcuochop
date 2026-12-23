"""Chuyển nguồn API mượt: dính nguồn, trễ chuyển đổi, nối lại Gemini.

Kịch bản Nguyễn báo 23/12/2026: nhập API rồi chuyển qua lại không
mượt; Gemini bật ghi âm xong mất. Mô phỏng nguồn hỏng chập chờn,
đổi nguồn tay giữa buổi ghi, phiên Gemini rớt/nối lại.
"""
import json
import threading
import time
import unittest

import numpy as np

from bienbanhop import gemini_live, online_ai
from bienbanhop.audio import Utterance
from bienbanhop.models import Segment
from bienbanhop.source_router import SourceRouter
from bienbanhop.transcriber import StreamingTranscriber

LABELS = {"gemini_live": "Gemini", "groq": "Groq",
          "cloudflare": "Cloudflare"}


def wait_for(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class RouterHysteresisTest(unittest.TestCase):
    def test_transient_failure_needs_two_consecutive(self):
        router = SourceRouter(["gemini_live", "groq", "cloudflare"],
                              )
        now = 1000.0
        self.assertEqual(router.sticky, "gemini_live")
        demoted = router.record_failure(
            "gemini_live", "transient", "mất mạng", 30, now=now)
        self.assertFalse(demoted)          # một cú chập: chưa lùi
        self.assertEqual(router.sticky, "gemini_live")
        router.record_success("gemini_live", now=now + 5)
        router.record_failure("gemini_live", "transient",
                              "mất mạng", 30, now=now + 10)
        self.assertEqual(router.sticky, "gemini_live")
        demoted = router.record_failure(
            "gemini_live", "transient", "mất mạng", 30, now=now + 20)
        self.assertTrue(demoted)           # hỏng liên tiếp: lùi
        self.assertEqual(router.sticky, "groq")
        self.assertEqual(router.order(now=now + 21),
                         ["groq", "cloudflare"])

    def test_hard_error_demotes_immediately(self):
        for kind in ("quota", "auth", "shared_busy", "model_gone"):
            router = SourceRouter(["groq", "cloudflare"])
            demoted = router.record_failure(
                "groq", kind, "lỗi rõ", 600, now=100.0)
            self.assertTrue(demoted, kind)
            self.assertEqual(router.sticky, "cloudflare", kind)

    def test_recovery_only_after_dwell_and_probe(self):
        router = SourceRouter(["groq", "cloudflare"])
        router.record_failure("groq", "quota", "hết hạn mức", 30,
                              now=100.0)
        self.assertEqual(router.sticky, "cloudflare")
        # Chưa ở dự phòng đủ lâu / Groq chưa hết nghỉ: không xét.
        self.assertEqual(router.probe_candidate(now=120.0), "")
        self.assertEqual(router.probe_candidate(now=150.0), "")
        candidate = router.probe_candidate(now=200.0)
        self.assertEqual(candidate, "groq")
        # Kiểm tra hỏng: vẫn ở Cloudflare, không nhảy.
        router.record_probe("groq", False, "transient", "mất mạng",
                            60, now=200.0)
        self.assertEqual(router.sticky, "cloudflare")
        self.assertEqual(router.probe_candidate(now=230.0), "")
        candidate = router.probe_candidate(now=300.0)
        self.assertEqual(candidate, "groq")
        router.record_probe("groq", True, now=300.0)
        self.assertEqual(router.sticky, "groq")

    def test_manual_select_instant_and_status_text(self):
        router = SourceRouter(["gemini_live", "groq", "cloudflare"])
        router.record_failure("cloudflare", "quota", "hết", 3600,
                              now=100.0)
        self.assertTrue(router.manual_select("cloudflare", now=110.0))
        self.assertEqual(router.order(now=110.0)[0], "cloudflare")
        self.assertIn("Đang dùng Cloudflare · dự phòng Gemini sẵn sàng",
                      router.status_text(LABELS, now=110.0))

    def test_flapping_failures_do_not_flap_sticky(self):
        router = SourceRouter(["groq", "cloudflare"])
        now = 0.0
        seen = []
        for _ in range(6):
            now += 40  # quá thời gian nghỉ cũ 30 giây mỗi vòng
            order = router.order(now=now)
            seen.append(order[0])
            if order[0] == "groq":
                router.record_failure("groq", "transient",
                                      "mất mạng", 30, now=now)
                router.record_success("cloudflare", now=now)
            else:
                router.record_success("cloudflare", now=now)
        # Groq hỏng 2 lần liên tiếp rồi Cloudflare dính hẳn, không
        # còn vòng groq->cloudflare->groq mỗi 30 giây.
        self.assertEqual(seen[:2], ["groq", "groq"])
        self.assertTrue(all(s == "cloudflare" for s in seen[2:]))


def make_transcriber(emitted, statuses, sources):
    transcriber = StreamingTranscriber(
        models=None, on_segment=emitted.append,
        on_status=statuses.append, on_error=lambda _t: None,
        speaker_provider=lambda: "A",
        on_source=lambda src, reason: sources.append(src))
    chain = [
        {"source": "groq", "label": "Groq", "api_key": "g",
         "base_url": "https://groq.example/v1"},
        {"source": "cloudflare", "label": "Cloudflare",
         "api_key": "c", "base_url": "https://cf.example/v1"},
    ]
    transcriber.configure(
        "large-v3-turbo", "cpu", 3, "",
        online_config={"enabled": True, "mode": "auto",
                       "stt_model": "whisper-large-v3-turbo",
                       "chain": chain,
                       "all_sources": ["groq", "cloudflare"]})
    return transcriber


def utt(start):
    return Utterance(start, start + 3.0,
                     np.zeros(16000 * 3, dtype=np.float32), "A")


class TranscriberSwitchingTest(unittest.TestCase):
    def setUp(self):
        self.original = online_ai.transcribe_groq

    def tearDown(self):
        online_ai.transcribe_groq = self.original

    def test_flapping_source_settles_on_backup(self):
        calls = []

        def fake(audio, **kwargs):
            source = "groq" if "groq" in kwargs["base_url"] \
                else "cloudflare"
            calls.append(source)
            if source == "groq":
                raise online_ai.OnlineAIError("mất mạng tạm thời")
            return [{"start": 0.0, "end": 3.0,
                     "text": f"câu qua {source}", "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted, statuses, sources = [], [], []
        transcriber = make_transcriber(emitted, statuses, sources)
        for i in range(5):
            transcriber.submit(utt(i * 3.0))
            self.assertTrue(wait_for(
                lambda: transcriber.pending == 0))
        self.assertEqual(len(emitted), 5)          # không mất câu
        self.assertEqual(calls.count("groq"), 2)   # hỏng 2 lần rồi thôi
        self.assertEqual(transcriber.router.sticky, "cloudflare")
        # Huy hiệu chỉ đổi một lần sang Cloudflare, không nhảy.
        self.assertEqual(sources, ["cloudflare"])

    def test_manual_switch_mid_recording_queue_preserved(self):
        gate = threading.Event()
        calls = []

        def fake(audio, **kwargs):
            source = "groq" if "groq" in kwargs["base_url"] \
                else "cloudflare"
            calls.append(source)
            if source == "groq":
                gate.wait(5)  # câu đang chép dở bằng nguồn cũ
            return [{"start": 0.0, "end": 3.0,
                     "text": f"câu qua {source}", "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted, statuses, sources = [], [], []
        transcriber = make_transcriber(emitted, statuses, sources)
        transcriber.submit(utt(0.0))
        self.assertTrue(wait_for(lambda: calls == ["groq"]))
        # Người dùng đổi nguồn giữa buổi: áp dụng ngay câu kế tiếp,
        # câu đang chép vẫn xong bằng Groq, không mất/trùng câu.
        chain = transcriber._chain()
        transcriber.update_online_config({
            "enabled": True, "mode": "auto",
            "stt_model": "whisper-large-v3-turbo", "chain": chain,
            "all_sources": ["groq", "cloudflare"],
            "preferred_source": "cloudflare"})
        transcriber.submit(utt(3.0))
        gate.set()
        self.assertTrue(wait_for(lambda: transcriber.pending == 0))
        self.assertEqual([s.text for s in emitted],
                         ["câu qua groq", "câu qua cloudflare"])
        self.assertEqual(transcriber.router.sticky, "cloudflare")


class DropWS:
    """Phiên Gemini giả: rớt kết nối sau tin đầu, phiên sau tốt."""

    def __init__(self, messages=(), drop_after_setup=False,
                 go_away=False):
        self.sent = []
        self._inbox = list(messages)
        self.drop_after_setup = drop_after_setup
        self.go_away = go_away
        self.closed = False
        self._setup_done = False
        self._lock = threading.Lock()
        self.timeout = None

    def settimeout(self, timeout):
        self.timeout = timeout

    def send(self, data):
        with self._lock:
            self.sent.append(json.loads(data))
        if self.closed:
            raise ConnectionError("closed")

    def recv(self):
        deadline = time.time() + 2
        while time.time() < deadline:
            with self._lock:
                sent_setup = any("setup" in m for m in self.sent)
                if sent_setup and not self._setup_done:
                    self._setup_done = True
                    return json.dumps({"setupComplete": {}})
                if self._setup_done and self.go_away:
                    self.go_away = False
                    return json.dumps({"goAway": {"timeLeft": "5s"}})
                if self._inbox:
                    return self._inbox.pop(0)
            if self.closed:
                raise ConnectionError("closed")
            if self.drop_after_setup and self._setup_done:
                raise ConnectionError("connection reset")
            time.sleep(0.01)
        raise TimeoutError("recv timeout")

    def close(self):
        self.closed = True


class GeminiReconnectTest(unittest.TestCase):
    def _streamer(self, factory):
        self.partials, self.finals = [], []
        self.statuses, self.fallbacks = [], []
        return gemini_live.GeminiLiveStreamer(
            "fake-key",
            on_partial=lambda t, s: self.partials.append(t),
            on_final=lambda t, s, e: self.finals.append(t),
            on_status=self.statuses.append,
            on_fallback=self.fallbacks.append,
            clock=lambda: 3.0, connect_fn=factory)

    def test_drop_reconnects_preserving_buffer_and_partial(self):
        final = json.dumps({"serverContent": {
            "inputTranscription": {"text": "Tổng đàn heo tăng"},
            "generationComplete": True}})
        interim = json.dumps({"serverContent": {
            "interimInputTranscription": {"text": "Tổng đàn heo"}}})
        sockets = []

        def factory(key, timeout):
            if not sockets:
                ws = DropWS(messages=[interim], drop_after_setup=True)
            else:
                ws = DropWS(messages=[final])
            sockets.append(ws)
            return ws

        streamer = self._streamer(factory)
        streamer.start()
        for _ in range(30):
            streamer.feed(np.full(1600, 0.2, dtype=np.float32))
            time.sleep(0.02)
            if self.finals:
                break
        self.assertTrue(wait_for(lambda: self.finals))
        streamer.stop()
        self.assertGreaterEqual(len(sockets), 2)   # đã nối lại
        self.assertEqual(self.finals, ["Tổng đàn heo tăng"])
        self.assertFalse(self.fallbacks)           # không mất Gemini
        self.assertTrue(any("nối lại" in s for s in self.statuses))
        # Âm thanh đệm được gửi ở phiên mới.
        self.assertTrue(any("realtimeInput" in m
                            for m in sockets[1].sent))

    def test_go_away_rotates_without_fallback(self):
        final = json.dumps({"serverContent": {
            "inputTranscription": {"text": "Ý kiến thứ nhất"},
            "generationComplete": True}})
        sockets = []

        def factory(key, timeout):
            ws = DropWS(messages=[final] if sockets else [],
                        go_away=not sockets)
            sockets.append(ws)
            return ws

        streamer = self._streamer(factory)
        streamer.start()
        for _ in range(30):
            streamer.feed(np.full(1600, 0.2, dtype=np.float32))
            time.sleep(0.02)
            if self.finals:
                break
        self.assertTrue(wait_for(lambda: self.finals))
        streamer.stop()
        self.assertGreaterEqual(len(sockets), 2)
        self.assertFalse(self.fallbacks)

    def test_repeated_drops_without_text_fall_back_once(self):
        sockets = []

        def factory(key, timeout):
            ws = DropWS(drop_after_setup=True)
            sockets.append(ws)
            return ws

        streamer = self._streamer(factory)
        streamer.start()
        streamer.feed(np.full(16000, 0.2, dtype=np.float32))
        self.assertTrue(wait_for(lambda: self.fallbacks, timeout=15))
        streamer.stop()
        self.assertEqual(len(self.fallbacks), 1)
        self.assertIn("dự phòng", self.fallbacks[0])

    def test_recv_timeout_does_not_kill_receiver(self):
        # Timeout recv lúc im lặng là bình thường; trước đây luồng
        # nhận chết lặng sau ~10 giây và Gemini biến mất.
        final = json.dumps({"serverContent": {
            "inputTranscription": {"text": "Câu sau khoảng lặng"},
            "generationComplete": True}})
        ws = DropWS(messages=[final])
        streamer = self._streamer(lambda key, timeout: ws)
        streamer.start()
        streamer.feed(np.full(16000, 0.2, dtype=np.float32))
        self.assertTrue(wait_for(lambda: self.finals))
        streamer.stop()
        self.assertFalse(self.fallbacks)
        # Sau bắt tay timeout được hạ xuống 1 giây cho vòng nhận.
        self.assertEqual(ws.timeout, 1.0)


if __name__ == "__main__":
    unittest.main()
