"""Lỗi Workers AI 5006, lỗi thô không lọt UI, backoff, màn hình 13.3"."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.auto_rewrite import BACKOFF_MAX_SEC, AutoRewriteState
from bienbanhop.display import column_min_widths, compute_ui_layout, is_compact
from bienbanhop.online_ai import badge_text, classify_online_error
from bienbanhop.settings import Settings
from bienbanhop.transcriber import StreamingTranscriber


class ClassifyErrorTest(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(
            classify_online_error('Workers AI: 5006: Error: required '
                                  'properties at /audio', 500),
            "lỗi máy chủ AI")
        self.assertEqual(classify_online_error("quota", 429),
                         "hết hạn mức miễn phí")
        self.assertEqual(classify_online_error("timed out"),
                         "mất mạng/không kết nối được")
        self.assertEqual(classify_online_error("x", 401),
                         "khóa/mã truy cập không đúng")

    def test_gemini_http_code_in_message(self):
        # Mã HTTP nằm trong nội dung lỗi Gemini, không ở tham số
        # status: trước đây bị báo "lỗi không xác định".
        self.assertEqual(
            classify_online_error(
                "Không viết lại được bằng Gemini. Lỗi gần nhất: "
                "gemini-3.8-flash: HTTP 429: quota exceeded"),
            "hết hạn mức miễn phí")
        self.assertEqual(
            classify_online_error("HTTP 403: API key not valid"),
            "khóa/mã truy cập không đúng")
        self.assertEqual(
            classify_online_error("HTTP 404: model not found"),
            "mô hình AI không còn dùng được")
        self.assertEqual(
            classify_online_error("HTTP 503: overloaded"),
            "lỗi máy chủ AI")
        self.assertEqual(
            classify_online_error("getaddrinfo failed"),
            "mất mạng/không kết nối được")
        self.assertEqual(
            classify_online_error(
                "Gemini không trả về nội dung biên bản."),
            "AI không trả nội dung (bị chặn hoặc trả trống)")

    def test_diagnostic_never_contains_raw_error(self):
        tr = StreamingTranscriber.__new__(StreamingTranscriber)
        tr._last_online_error = ('Workers AI: 5006: Error: required '
                                 'properties at /audio')
        tr._online_cooldown_until = 0
        tr.online_config = {"proxy_url": "https://example.invalid"}
        text = tr.online_diagnostic()
        self.assertNotIn("5006", text)
        self.assertNotIn("required properties", text)
        self.assertIn("lỗi máy chủ AI", text)


class WorkerPayloadTest(unittest.TestCase):
    def test_worker_sends_base64_audio(self):
        path = os.path.join(os.path.dirname(__file__), "..",
                            "proxy-cloudflare", "worker.js")
        with open(path, encoding="utf-8") as handle:
            worker = handle.read()
        self.assertIn("audio: bytesToBase64(bytes)", worker)
        self.assertIn("btoa(parts.join", worker)
        self.assertNotIn("audio: Array.from(bytes)", worker)
        self.assertIn('task: "transcribe"', worker)
        # Tối ưu độ trễ: beam 1, không VAD lại, nhận raw body.
        self.assertIn("beam_size: 1", worker)
        self.assertIn("vad_filter: false", worker)
        self.assertIn("request.arrayBuffer()", worker)


class BackoffCapTest(unittest.TestCase):
    def test_backoff_capped_at_60s(self):
        state = AutoRewriteState()
        waits = [state.mark_failure(float(i * 1000)) for i in range(6)]
        self.assertEqual(waits[:3], [20.0, 40.0, 60.0])
        self.assertLessEqual(max(waits), BACKOFF_MAX_SEC)
        self.assertEqual(BACKOFF_MAX_SEC, 60.0)


class SmallScreenLayoutTest(unittest.TestCase):
    SCREENS = [(1366, 768), (1536, 864), (1280, 720)]

    def test_columns_fit_and_compact(self):
        for sw, sh in self.SCREENS:
            layout = compute_ui_layout(sw, sh)
            self.assertLessEqual(
                sum(column_min_widths(layout.scale)) + 48, layout.width,
                f"{sw}x{sh}")
            self.assertTrue(is_compact(layout.width, layout.scale))

    def test_compact_badge_short_but_complete(self):
        settings = Settings(online_enabled=True, proxy_token="x")
        text = badge_text(settings, "ok", usage={
            "stt_requests": 3, "chat_requests": 1}, compact=True,
            actual_source="cloudflare")
        self.assertIn("Cloudflare AI", text)
        self.assertIn("chép 3/600", text)
        self.assertLess(len(text), 70)


if __name__ == "__main__":
    unittest.main()
