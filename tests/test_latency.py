"""Độ trễ chép lời: gửi ngay từng câu, song song đúng thứ tự, cắt câu dài."""
import threading
import time
import unittest

import numpy as np

from bienbanhop import online_ai
from bienbanhop.audio import Utterance, UtteranceSegmenter
from bienbanhop.models import Segment
from bienbanhop.transcriber import (
    ONLINE_CONCURRENCY,
    StreamingTranscriber,
    split_utterance,
)


def make_transcriber(emitted, statuses=None):
    transcriber = StreamingTranscriber(
        models=None,
        on_segment=emitted.append,
        on_status=(statuses.append if statuses is not None
                   else lambda _t: None),
        on_error=lambda _t: None,
        speaker_provider=lambda: "A",
    )
    transcriber.configure(
        "medium", "cpu", 5, "",
        online_config={"enabled": True, "api_key": "gsk_x",
                       "mode": "auto",
                       "stt_model": "whisper-large-v3-turbo"})
    return transcriber


def wait_pending(transcriber, timeout=5.0):
    deadline = time.time() + timeout
    while transcriber.pending and time.time() < deadline:
        time.sleep(0.01)
    return transcriber.pending == 0


class TestSplitUtterance(unittest.TestCase):
    def test_short_utterance_unchanged(self):
        utt = Utterance(10.0, 20.0, np.zeros(16000 * 10, dtype=np.float32), "A")
        self.assertEqual(split_utterance(utt), [utt])

    def test_long_utterance_split_at_quiet_point(self):
        audio = np.full(16000 * 40, 0.5, dtype=np.float32)
        # Khoảng lặng quanh giây 9 (mốc cắt mới) để điểm cắt rơi vào đó.
        audio[16000 * 8:16000 * 10] = 0.0
        utt = Utterance(100.0, 140.0, audio, "Người nói 1")
        chunks = split_utterance(utt)
        self.assertGreaterEqual(len(chunks), 3)
        for chunk in chunks:
            self.assertLessEqual(chunk.end - chunk.start, 12.1)
            self.assertEqual(chunk.speaker, "Người nói 1")
        # Không mất/không lặp âm thanh, mốc thời gian nối tiếp nhau.
        self.assertAlmostEqual(chunks[0].start, 100.0)
        self.assertAlmostEqual(chunks[-1].end, 140.0)
        for prev, nxt in zip(chunks, chunks[1:]):
            self.assertAlmostEqual(prev.end, nxt.start, places=3)
        self.assertEqual(sum(len(c.audio) for c in chunks), len(audio))
        # Điểm cắt đầu tiên nằm trong khoảng lặng 8-10 giây.
        self.assertTrue(108.0 <= chunks[0].end <= 110.1)


class TestVadHangover(unittest.TestCase):
    def test_defaults_close_promptly(self):
        segmenter = UtteranceSegmenter()
        # Đóng câu sau ~0,65 giây lặng, cắt cứng ở 15 giây.
        self.assertAlmostEqual(segmenter.silence_frames * 0.03, 0.65,
                               delta=0.03)
        self.assertAlmostEqual(segmenter.max_frames * 0.03, 15.0,
                               delta=0.03)


class TestImmediateOnline(unittest.TestCase):
    def setUp(self):
        self.original = online_ai.transcribe_groq

    def tearDown(self):
        online_ai.transcribe_groq = self.original

    def test_utterance_sent_immediately_not_batched(self):
        calls = []

        def fake(audio, **kwargs):
            calls.append(len(audio) / 16000)
            return [{"start": 0.0, "end": len(audio) / 16000,
                     "text": "câu online", "avg_logprob": -0.1}]

        online_ai.transcribe_groq = fake
        emitted = []
        transcriber = make_transcriber(emitted)
        started = time.time()
        transcriber.submit(Utterance(
            0.0, 4.0, np.zeros(16000 * 4, dtype=np.float32), "A"))
        self.assertTrue(wait_pending(transcriber))
        # Một câu 4 giây được gửi ngay, không chờ gom 45 giây/25 giây.
        self.assertLess(time.time() - started, 2.0)
        self.assertEqual(calls, [4.0])
        self.assertEqual([s.text for s in emitted], ["câu online"])

    def test_concurrent_completion_keeps_order(self):
        # Câu 1 trả về chậm hơn câu 2 nhưng phải hiển thị trước.
        delays = {3.0: 0.35, 4.0: 0.05}
        lock = threading.Lock()
        active = {"now": 0, "max": 0}

        def fake(audio, **kwargs):
            seconds = len(audio) / 16000
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(delays.get(seconds, 0.05))
            with lock:
                active["now"] -= 1
            return [{"start": 0.0, "end": seconds,
                     "text": f"câu {seconds:.0f}s", "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted = []
        transcriber = make_transcriber(emitted)
        transcriber.submit(Utterance(
            0.0, 3.0, np.zeros(16000 * 3, dtype=np.float32), "A"))
        transcriber.submit(Utterance(
            3.0, 7.0, np.zeros(16000 * 4, dtype=np.float32), "B"))
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual([s.text for s in emitted], ["câu 3s", "câu 4s"])
        self.assertLessEqual(active["max"], ONLINE_CONCURRENCY)
        self.assertEqual(active["max"], 2)  # thật sự chạy song song

    def test_online_failure_falls_back_without_blocking_next(self):
        def fake(audio, **kwargs):
            if len(audio) / 16000 == 3.0:
                raise online_ai.OnlineAIError("mất mạng")
            return [{"start": 0.0, "end": 4.0, "text": "câu sau online",
                     "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted = []
        transcriber = make_transcriber(emitted)
        transcriber._transcribe_local = lambda u, fast=False: [
            Segment(u.start, u.end, u.speaker, "câu đầu offline")]
        transcriber.submit(Utterance(
            0.0, 3.0, np.zeros(16000 * 3, dtype=np.float32), "A"))
        # Sau lỗi, cooldown bật nên câu sau đi offline; vẫn đúng thứ tự
        # và không mất câu nào.
        transcriber.submit(Utterance(
            3.0, 7.0, np.zeros(16000 * 4, dtype=np.float32), "B"))
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[0].text, "câu đầu offline")

    def test_offline_mode_never_calls_online(self):
        calls = []
        online_ai.transcribe_groq = lambda *a, **k: calls.append(1)
        emitted = []
        transcriber = make_transcriber(emitted)
        transcriber.online_config["mode"] = "offline"
        transcriber._transcribe_local = lambda u, fast=False: [
            Segment(u.start, u.end, u.speaker, "offline")]
        transcriber.submit(Utterance(
            0.0, 3.0, np.zeros(16000 * 3, dtype=np.float32), "A"))
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual(calls, [])
        self.assertEqual([s.text for s in emitted], ["offline"])

    def test_queue_status_reports_oldest_wait(self):
        gate = threading.Event()

        def fake(audio, **kwargs):
            gate.wait(5)
            return [{"start": 0.0, "end": 3.0, "text": "xong",
                     "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted = []
        transcriber = make_transcriber(emitted)
        transcriber.submit(Utterance(
            0.0, 3.0, np.zeros(16000 * 3, dtype=np.float32), "A"))
        time.sleep(0.15)
        pending, oldest_wait = transcriber.queue_status()
        self.assertEqual(pending, 1)
        self.assertGreaterEqual(oldest_wait, 0.1)
        gate.set()
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual(transcriber.queue_status(), (0, 0.0))


if __name__ == "__main__":
    unittest.main()
