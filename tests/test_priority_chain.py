"""Chuỗi ưu tiên Gemini -> Groq -> Cloudflare + che khóa Gemini."""
import unittest
from types import SimpleNamespace

from bienbanhop import online_ai
from bienbanhop.settings import Settings


def make(**kw):
    base = dict(online_source="cloudflare", online_enabled=True,
                gemini_api_key="gemini-secret",
                groq_api_key="groq-secret", proxy_token="cf-secret",
                proxy_url="https://proxy.example",
                groq_stt_model="whisper-large-v3-turbo")
    base.update(kw)
    return SimpleNamespace(**base)


class PriorityChainTest(unittest.TestCase):
    def test_order_regardless_of_selected_source(self):
        for selected in ("cloudflare", "groq", "gemini_live"):
            chain = online_ai.priority_chain(make(online_source=selected))
            self.assertEqual([c["source"] for c in chain],
                             ["gemini_live", "groq", "cloudflare"])

    def test_missing_keys_skip_to_next(self):
        # Chưa có khóa Gemini riêng: ưu tiên 1 là Gemini dùng chung
        # của Phòng qua máy chủ trung gian (proxy_token điền sẵn).
        chain = online_ai.priority_chain(make(gemini_api_key=""))
        self.assertEqual([c["source"] for c in chain],
                         ["gemini_live", "groq", "cloudflare"])
        self.assertEqual(chain[0]["gemini_mode"], "shared")
        self.assertTrue(chain[0]["using_proxy"])
        chain = online_ai.priority_chain(
            make(gemini_api_key="", groq_api_key=""))
        self.assertEqual([c["source"] for c in chain],
                         ["gemini_live", "cloudflare"])
        # Không khóa riêng, không máy chủ chung: mới nhảy nguồn sau.
        chain = online_ai.priority_chain(make(
            gemini_api_key="", proxy_token=""))
        self.assertEqual([c["source"] for c in chain], ["groq"])
        chain = online_ai.priority_chain(make(
            gemini_api_key="", groq_api_key="", proxy_token=""))
        self.assertEqual(chain, [])

    def test_run_chain_falls_back_in_order(self):
        calls = []

        def fail(name):
            def fn():
                calls.append(name)
                raise online_ai.OnlineAIError("hết hạn mức", status=429)
            return fn

        def ok():
            calls.append("cloudflare")
            return "xong"

        text, source, failures = online_ai.run_priority_chain([
            ("gemini_live", "Gemini", fail("gemini_live")),
            ("groq", "Groq", fail("groq")),
            ("cloudflare", "Cloudflare", ok)])
        self.assertEqual((text, source), ("xong", "cloudflare"))
        self.assertEqual(calls, ["gemini_live", "groq", "cloudflare"])
        self.assertEqual([f[0] for f in failures],
                         ["gemini_live", "groq"])

    def test_run_chain_all_fail_raises_summary(self):
        def fail():
            raise RuntimeError("mất mạng")
        with self.assertRaises(online_ai.OnlineAIError) as ctx:
            online_ai.run_priority_chain([
                ("gemini_live", "Gemini", fail),
                ("groq", "Groq", fail),
                ("cloudflare", "Cloudflare", fail)])
        self.assertIn("Gemini -> Groq -> Cloudflare", str(ctx.exception))

    def test_badge_shows_actual_source_and_reason(self):
        usage = {"stt_requests": 3, "chat_requests": 1,
                 "gemini_live_seconds": 60}
        text = online_ai.badge_text(
            make(), "error", usage, actual_source="groq",
            fallback_reason="Gemini hết hạn mức miễn phí")
        self.assertIn("Groq whisper-large-v3-turbo", text)
        self.assertIn("dự phòng do Gemini hết hạn mức", text)
        self.assertNotIn("gemini-secret", text)

    def test_mask_secret_never_reveals(self):
        masked = online_ai.mask_secret("gemini-secret-123456")
        self.assertEqual(masked, "••••••••")
        self.assertNotIn("secret", masked)
        self.assertEqual(online_ai.mask_secret(""), "")

    def test_no_embedded_gemini_key_default(self):
        self.assertEqual(Settings().gemini_api_key, "")


if __name__ == "__main__":
    unittest.main()
