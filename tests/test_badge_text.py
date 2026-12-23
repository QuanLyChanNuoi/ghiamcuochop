"""Huy hiệu góc trên: luôn hiện mô hình + lượt dùng miễn phí."""
import unittest
from types import SimpleNamespace

from bienbanhop import online_ai

USAGE = {"stt_requests": 13, "stt_seconds": 600, "chat_requests": 2,
         "gemini_live_seconds": 750}


def settings(source, **kw):
    base = dict(online_source=source, online_enabled=True,
                groq_api_key="gsk-test", proxy_url="https://x.workers.dev",
                proxy_token="token", gemini_api_key="gem-test",
                groq_stt_model="whisper-large-v3-turbo",
                use_personal_api=False)
    base["gemini_api_key"] = "k" if source == "gemini_live" else ""
    if source == "cloudflare":
        base["groq_api_key"] = ""
    base.update(kw)
    return SimpleNamespace(**base)


class BadgeTextTest(unittest.TestCase):
    def test_cloudflare_ok_shows_model_and_usage(self):
        text = online_ai.badge_text(settings("cloudflare"), "ok", USAGE,
                                    actual_source="cloudflare")
        self.assertIn("ONLINE THÀNH CÔNG", text)
        self.assertIn("Cloudflare Workers AI (Whisper+Qwen)", text)
        self.assertIn("hôm nay chép 13/600, viết lại 2/300 lượt", text)
        self.assertIn("lỗi tự về offline", text)

    def test_groq_ok_shows_model_and_usage(self):
        text = online_ai.badge_text(settings("groq"), "ok", USAGE,
                                    actual_source="groq")
        self.assertIn("Groq whisper-large-v3-turbo", text)
        self.assertIn("chép 13/600", text)
        self.assertIn("viết lại 2/300 lượt", text)

    def test_gemini_live_shows_streaming_minutes_decimal_comma(self):
        text = online_ai.badge_text(settings("gemini_live"), "ok", USAGE)
        self.assertIn("Gemini (khóa riêng) streaming", text)
        self.assertIn("đã streaming 12,5 phút", text)
        self.assertIn("lỗi tự về đường dự phòng", text)

    def test_transient_states_keep_model_and_usage(self):
        for source in ("cloudflare", "groq", "gemini_live"):
            for state, label in (("sending", "ĐANG GỬI ONLINE"),
                                 ("checking", "ĐANG KIỂM TRA")):
                for phase in (True, False):
                    text = online_ai.badge_text(
                        settings(source), state, USAGE, phase=phase)
                    self.assertIn(label, text)
                    self.assertIn(
                        online_ai.badge_model_label(settings(source)), text)
                    self.assertIn(
                        online_ai.badge_usage_text(settings(source), USAGE),
                        text)

    def test_error_state_keeps_model_and_usage(self):
        text = online_ai.badge_text(settings("groq"), "error", USAGE,
                                    actual_source="groq")
        self.assertIn("ONLINE LỖI", text)
        self.assertIn("Groq whisper-large-v3-turbo", text)
        self.assertIn("chép 13/600", text)
        self.assertIn("dự phòng", text)

    def test_offline_states_still_show_source_and_usage(self):
        off = online_ai.badge_text(
            settings("groq", online_enabled=False), "idle", USAGE,
            actual_source="groq")
        self.assertIn("OFFLINE", off)
        self.assertIn("Groq whisper-large-v3-turbo", off)
        self.assertIn("chép 13/600", off)
        self.assertIn("chưa bật AI online", off)
        nokey = online_ai.badge_text(
            settings("gemini_live", gemini_api_key=""), "idle", USAGE)
        # Không khóa Gemini riêng: huy hiệu không hiện Gemini dùng
        # chung nữa mà hiện nguồn dự phòng kế tiếp (Groq).
        self.assertNotIn("dùng chung", nokey)
        self.assertNotIn("Gemini", nokey)
        self.assertIn("Groq", nokey)

    def test_idle_ready_and_usage_updates(self):
        text = online_ai.badge_text(settings("cloudflare"), "idle", USAGE,
                                    actual_source="cloudflare")
        self.assertIn("ONLINE MIỄN PHÍ", text)
        later = dict(USAGE, stt_requests=14, chat_requests=3)
        text2 = online_ai.badge_text(settings("cloudflare"), "ok", later,
                                     actual_source="cloudflare")
        self.assertIn("chép 14/600, viết lại 3/300 lượt", text2)

    def test_badge_not_too_long(self):
        for source in ("cloudflare", "groq", "gemini_live"):
            for state in ("idle", "ok", "sending", "checking", "error"):
                text = online_ai.badge_text(settings(source), state, USAGE)
                self.assertLessEqual(len(text), 125, text)


if __name__ == "__main__":
    unittest.main()
