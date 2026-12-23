"""Gemini chỉ dùng khóa riêng của từng người trên máy của họ.

Không khóa Gemini trên Cloudflare, không Gemini dùng chung, không
gọi /gemini/* qua máy chủ trung gian. Chưa có khóa riêng thì bỏ
qua Gemini: Groq -> Cloudflare -> offline. Hộp nhắc nhập khóa chỉ
hiện một lần, bấm "Để sau" là không nhắc lại.
"""
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

from bienbanhop import ai_summary, gemini_live, online_ai
from bienbanhop.models import Meeting, Segment
from bienbanhop.settings import Settings, should_prompt_gemini_key

ROOT = Path(os.path.dirname(__file__), "..")
WORKER = (ROOT / "proxy-cloudflare" / "worker.js").read_text(
    encoding="utf-8")
README = (ROOT / "proxy-cloudflare" / "README.md").read_text(
    encoding="utf-8")
UI = (ROOT / "bienbanhop" / "ui.py").read_text(encoding="utf-8")


def make(**kw):
    base = dict(online_source="cloudflare", online_enabled=True,
                gemini_api_key="",
                proxy_url="https://proxy.example",
                groq_stt_model="whisper-large-v3-turbo",
                client_id="may-1")
    base["groq_api_key"] = "groq-key"
    base["proxy_token"] = "ma-chung"
    base.update(kw)
    return SimpleNamespace(**base)


class WorkerTest(unittest.TestCase):
    def test_worker_has_no_gemini_endpoints_or_secret(self):
        for needle in ("/gemini/live", "/gemini/models",
                       "/gemini/rewrite", "GEMINI_API_KEY",
                       "generativelanguage.googleapis.com"):
            self.assertNotIn(needle, WORKER)
            self.assertNotIn(needle, README)
        # Workers AI dự phòng giữ nguyên.
        for needle in ('"/v1/audio/transcriptions"',
                       '"/v1/chat/completions"', '"/v1/models"',
                       "shared_busy", "MAX_SHARED_CLIENTS = 5",
                       "whisper-large-v3-turbo", "env.APP_TOKEN",
                       "env.AI"):
            self.assertIn(needle, WORKER)

    def test_app_never_calls_gemini_via_proxy(self):
        for name in ("ui.py", "ai_summary.py", "gemini_live.py",
                     "gemini_models.py", "online_ai.py"):
            source = (ROOT / "bienbanhop" / name).read_text(
                encoding="utf-8")
            self.assertNotIn("/gemini/", source, name)
            self.assertNotIn("dùng chung của Phòng", source, name)


class ChainAndBadgeTest(unittest.TestCase):
    def test_no_own_key_skips_gemini(self):
        chain = online_ai.priority_chain(make())
        self.assertEqual([c["source"] for c in chain],
                         ["groq", "cloudflare"])
        self.assertEqual(online_ai.gemini_mode(make()), "")
        badge = online_ai.badge_text(make(), "ok", {})
        self.assertNotIn("Gemini", badge)
        self.assertNotIn("dùng chung", badge)

    def test_own_key_first_and_badge(self):
        settings = make(gemini_api_key="khoa-rieng")
        chain = online_ai.priority_chain(settings)
        self.assertEqual([c["source"] for c in chain],
                         ["gemini_live", "groq", "cloudflare"])
        self.assertEqual(chain[0]["gemini_mode"], "own")
        self.assertFalse(chain[0]["using_proxy"])
        self.assertEqual(chain[0]["base_url"], "")
        badge = online_ai.badge_text(settings, "ok", {})
        self.assertIn("Gemini (khóa riêng)", badge)
        self.assertNotIn("khoa-rieng", badge)

    def test_no_embedded_key_and_settings_text(self):
        self.assertEqual(Settings().gemini_api_key, "")
        self.assertIn("Mỗi người dùng khóa Gemini riêng của mình", UI)
        self.assertIn("Khóa API Gemini riêng của bạn", UI)
        self.assertIn("aistudio.google.com/apikey", UI)


class PromptOnceTest(unittest.TestCase):
    def test_prompt_only_once_without_key(self):
        self.assertTrue(should_prompt_gemini_key(Settings()))
        self.assertFalse(should_prompt_gemini_key(
            Settings(gemini_prompt_dismissed=True)))
        self.assertFalse(should_prompt_gemini_key(
            Settings(gemini_api_key="khoa-rieng")))
        self.assertFalse(should_prompt_gemini_key(
            Settings(online_enabled=False)))

    def test_prompt_dialog_text_and_dismiss(self):
        for needle in ("_maybe_show_gemini_key_prompt",
                       "https://aistudio.google.com/apikey",
                       "Để sau", "gemini_prompt_dismissed = True",
                       "Groq -> Cloudflare -> offline",
                       'show="•"'):
            self.assertIn(needle, UI)


class OwnKeyRewriteTest(unittest.TestCase):
    def meeting(self):
        return Meeting(segments=[Segment(
            start=0, end=5, speaker="Người nói 1",
            text="Tổng đàn heo tăng.")])

    def test_rewrite_without_own_key_raises(self):
        with self.assertRaises(ValueError) as ctx:
            ai_summary.rewrite_minutes_with_gemini(
                self.meeting(), "CHI CỤC", "", "auto")
        self.assertIn("khóa API Gemini riêng", str(ctx.exception))

    def test_check_live_without_own_key_raises(self):
        with self.assertRaises(gemini_live.GeminiLiveError) as ctx:
            gemini_live.check_gemini_live("")
        self.assertIn("khóa API Gemini riêng", str(ctx.exception))

    def test_streamer_own_mode(self):
        streamer = gemini_live.GeminiLiveStreamer(
            "khoa-rieng", on_partial=lambda *a: None,
            on_final=lambda *a: None, on_status=lambda *a: None,
            on_fallback=lambda *a: None, clock=lambda: 0.0,
            log_path=os.path.join(os.path.dirname(__file__),
                                  "tmp-live.log"))
        self.assertEqual(streamer.mode, "own")


if __name__ == "__main__":
    unittest.main()
