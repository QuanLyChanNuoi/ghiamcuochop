import json
import unittest

from bienbanhop import online_ai


class SourceFieldsVisibleTest(unittest.TestCase):
    def test_cloudflare_hides_groq(self):
        self.assertEqual(
            online_ai.source_fields_visible("cloudflare"),
            {"groq": False, "cloudflare": True, "gemini_live": False})

    def test_groq_hides_cloudflare(self):
        self.assertEqual(
            online_ai.source_fields_visible("groq"),
            {"groq": True, "cloudflare": False, "gemini_live": False})

    def test_unknown_defaults_cloudflare(self):
        self.assertTrue(
            online_ai.source_fields_visible("")["cloudflare"])


class UsageSummaryTest(unittest.TestCase):
    USAGE = {"stt_requests": 12, "stt_seconds": 180, "chat_requests": 2}

    def test_used_vs_allowed_and_honest_label(self):
        text = online_ai.format_usage_summary(self.USAGE, "groq")
        self.assertIn("12/600 lượt (3/360 phút âm thanh)", text)
        self.assertIn("2/300 lượt", text)
        self.assertIn("app tự đếm", text)
        self.assertIn("app tự đặt theo gói Free", text)

    def test_cloudflare_notes_shared_server(self):
        text = online_ai.format_usage_summary(self.USAGE, "cloudflare")
        self.assertIn("Máy chủ chung còn phục vụ máy khác", text)

    def test_groq_rate_limit_headers_shown(self):
        rate = online_ai.parse_rate_limit_headers({
            "x-ratelimit-limit-requests": "1000",
            "x-ratelimit-remaining-requests": "987",
            "x-ratelimit-limit-tokens": "100000",
            "x-ratelimit-remaining-tokens": "54321",
            "content-type": "application/json",
        })
        text = online_ai.format_usage_summary(self.USAGE, "groq", rate)
        self.assertIn("Groq báo còn lại", text)
        self.assertIn("987/1000 yêu cầu", text)
        self.assertIn("54321/100000 token", text)

    def test_no_headers_no_fabricated_numbers(self):
        self.assertEqual(online_ai.parse_rate_limit_headers(None), {})
        self.assertEqual(
            online_ai.parse_rate_limit_headers({"x-other": "1"}), {})
        text = online_ai.format_usage_summary(self.USAGE, "groq", {})
        self.assertNotIn("Groq báo còn lại", text)

    def test_check_online_captures_headers(self):
        class FakeResponse:
            headers = {"X-RateLimit-Remaining-Requests": "42"}

            def read(self):
                return json.dumps(
                    {"data": [{"id": "whisper-large-v3-turbo"}]}).encode()

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        models, rate = online_ai.check_online(
            "gsk_test", opener=lambda req, timeout=None: FakeResponse())
        self.assertEqual(models, ["whisper-large-v3-turbo"])
        self.assertEqual(rate, {"remaining_requests": 42})


if __name__ == "__main__":
    unittest.main()
