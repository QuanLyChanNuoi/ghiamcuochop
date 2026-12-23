"""Chống kẹt hàng đợi: online treo/lỗi không được chặn hiển thị vô hạn.

Kịch bản lỗi v1.0.63: họp ~5 phút, "Đang chuyển 7 câu, câu cũ nhất đã
chờ 98 giây", không ra chữ nào. Chuỗi nguyên nhân: online treo 30 giây
-> cooldown 300 giây -> mọi câu dồn sang large-v3-turbo offline trên
máy yếu -> câu đầu chặn toàn bộ thứ tự hiển thị, lỗi thật bị che.
"""
import os
import tempfile
import time
import unittest

import numpy as np

from bienbanhop import online_ai, transcriber as tr
from bienbanhop.audio import Utterance
from bienbanhop.models import Segment
from bienbanhop.transcriber import StreamingTranscriber, cached_smaller_model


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
        "large-v3-turbo", "cpu", 3, "",
        online_config={"enabled": True, "api_key": "gsk_x",
                       "mode": "auto",
                       "source_label": "Groq (khóa cá nhân)",
                       "stt_model": "whisper-large-v3-turbo"})
    return transcriber


def wait_pending(transcriber, timeout=5.0):
    deadline = time.time() + timeout
    while transcriber.pending and time.time() < deadline:
        time.sleep(0.01)
    return transcriber.pending == 0


def utt(start, seconds=3.0):
    return Utterance(start, start + seconds,
                     np.zeros(int(16000 * seconds), dtype=np.float32), "A")


class TestTimeoutCooldown(unittest.TestCase):
    def test_constants(self):
        self.assertLessEqual(tr.ONLINE_TIMEOUT_SEC, 12.0)
        self.assertEqual(tr.ONLINE_TRANSIENT_COOLDOWN_SEC, 30.0)
        self.assertEqual(tr.ONLINE_QUOTA_COOLDOWN_SEC, 3600.0)
        self.assertEqual(tr.ONLINE_SHARED_BUSY_COOLDOWN_SEC, 600.0)
        self.assertLessEqual(tr.STUCK_JOB_SEC, 15.0)

    def test_cooldown_by_error_kind(self):
        transcriber = make_transcriber([])
        self.assertEqual(
            transcriber._cooldown_for(online_ai.OnlineAIError("mất mạng")),
            30.0)
        self.assertEqual(
            transcriber._cooldown_for(
                online_ai.OnlineAIError("hết hạn mức", status=429)),
            3600.0)
        self.assertEqual(
            transcriber._cooldown_for(
                online_ai.OnlineAIError("bận", status=409)),
            600.0)


class TestRetryAfterCooldown(unittest.TestCase):
    def setUp(self):
        self.original = online_ai.transcribe_groq

    def tearDown(self):
        online_ai.transcribe_groq = self.original

    def test_next_utterance_retries_online_after_cooldown(self):
        calls = {"n": 0}

        def fake(audio, **kwargs):
            calls["n"] += 1
            self.assertLessEqual(kwargs["timeout"], 12.0)
            if calls["n"] == 1:
                raise online_ai.OnlineAIError(
                    "Kết nối online bị từ chối (HTTP 403)", status=403)
            return [{"start": 0.0, "end": 3.0, "text": "online lại được",
                     "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted, statuses = [], []
        transcriber = make_transcriber(emitted, statuses)
        fast_flags = []
        transcriber._transcribe_local = lambda u, fast=False: (
            fast_flags.append(fast)
            or [Segment(u.start, u.end, u.speaker, "dự phòng offline")])
        transcriber.submit(utt(0.0))
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual([s.text for s in emitted], ["dự phòng offline"])
        self.assertEqual(fast_flags, [True])  # dự phòng nhanh beam 1
        # Đang cooldown: chẩn đoán hiện lỗi thật + thời gian thử lại.
        diagnostic = transcriber.online_diagnostic()
        self.assertIn("Groq", diagnostic)
        self.assertIn("khóa/mã truy cập không đúng", diagnostic)
        self.assertNotIn("403", diagnostic)
        self.assertIn("thử lại chuỗi Gemini -> Groq -> Cloudflare sau", diagnostic)
        self.assertTrue(any("Gemini -> Groq -> Cloudflare" in s for s in statuses))
        # Hết thời gian nghỉ + kiểm tra nhẹ thành công (giả lập tua
        # nhanh): câu sau mới quay lại online, không tự thử lại
        # nguồn hỏng ở mọi câu như trước.
        transcriber._online_cooldown_until = time.monotonic() - 1
        transcriber._source_cooldown_until = {}
        transcriber.router.clear_down("groq")
        transcriber.router.manual_select("groq")
        transcriber.submit(utt(3.0))
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual(calls["n"], 2)
        self.assertEqual(emitted[-1].text, "online lại được")
        self.assertEqual(transcriber.online_diagnostic(), "")


class TestStuckJobUnblocks(unittest.TestCase):
    def setUp(self):
        self.original = online_ai.transcribe_groq
        self.original_stuck = tr.STUCK_JOB_SEC

    def tearDown(self):
        online_ai.transcribe_groq = self.original
        tr.STUCK_JOB_SEC = self.original_stuck

    def test_stuck_first_job_placeholder_lets_later_display(self):
        # Rút ngưỡng kẹt xuống 0,3 giây để kiểm thử nhanh; logic như 15s.
        tr.STUCK_JOB_SEC = 0.3
        gate = __import__("threading").Event()

        def fake(audio, **kwargs):
            if len(audio) / 16000 == 3.0:
                gate.wait(5)  # câu đầu treo
                return [{"start": 0.0, "end": 3.0, "text": "đến muộn",
                         "avg_logprob": None}]
            return [{"start": 0.0, "end": 4.0, "text": "câu sau hiện được",
                     "avg_logprob": None}]

        online_ai.transcribe_groq = fake
        emitted = []
        transcriber = make_transcriber(emitted)
        transcriber.submit(utt(0.0, 3.0))
        transcriber.submit(utt(3.0, 4.0))
        self.assertTrue(wait_pending(transcriber))
        self.assertEqual([s.text for s in emitted],
                         [tr.PLACEHOLDER_TEXT, "câu sau hiện được"])
        # Kết quả treo đến muộn bị bỏ qua, không hiện trùng/lệch thứ tự.
        gate.set()
        time.sleep(0.3)
        self.assertEqual([s.text for s in emitted],
                         [tr.PLACEHOLDER_TEXT, "câu sau hiện được"])


class TestHintAndDiagnostic(unittest.TestCase):
    def test_hint_when_online_failing_names_error_not_enable_online(self):
        statuses = []
        transcriber = make_transcriber([], statuses)
        transcriber.note_online_failure(
            online_ai.OnlineAIError("HTTP 403 error code: 1010", status=403))
        transcriber._backlog_hint_at = -1e9
        transcriber._maybe_backlog_hint(7)
        self.assertEqual(len(statuses), 1)
        self.assertIn("khóa/mã truy cập không đúng", statuses[0])
        self.assertNotIn("1010", statuses[0])
        self.assertIn("Gemini -> Groq -> Cloudflare", statuses[0])
        self.assertNotIn("Hãy bật AI online", statuses[0])

    def test_self_test_failure_sets_diagnostic_and_cooldown(self):
        original = online_ai.check_online
        online_ai.check_online = lambda *a, **k: (_ for _ in ()).throw(
            online_ai.OnlineAIError("mất mạng"))
        try:
            transcriber = make_transcriber([])
            ok, message = transcriber.run_online_self_test(timeout=5.0)
        finally:
            online_ai.check_online = original
        self.assertFalse(ok)
        self.assertIn("Groq", message)
        self.assertIn("Groq -> Cloudflare", message)
        self.assertFalse(transcriber._online_usable())
        self.assertIn("mất mạng", transcriber.online_diagnostic())


class TestCachedSmallerModel(unittest.TestCase):
    def test_only_when_downloaded_and_selected_turbo(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsNone(
                cached_smaller_model("large-v3-turbo", [root]))
            snap = os.path.join(
                root, "models--Systran--faster-whisper-small",
                "snapshots", "abc")
            os.makedirs(snap)
            open(os.path.join(snap, "model.bin"), "wb").close()
            self.assertEqual(
                cached_smaller_model("large-v3-turbo", [root]), "small")
            # Đang chọn medium thì không tự đổi mô hình.
            self.assertIsNone(cached_smaller_model("medium", [root]))


if __name__ == "__main__":
    unittest.main()
