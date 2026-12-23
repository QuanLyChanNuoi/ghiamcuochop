"""Gemini dùng chung của Phòng qua Cloudflare Worker.

Khóa Gemini thật nằm ở secret GEMINI_API_KEY phía máy chủ; app chỉ
biết địa chỉ máy chủ + mã truy cập chung. Có khóa riêng thì khóa
riêng thắng và app gọi thẳng Google.
"""
import io
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace

from bienbanhop import ai_summary, gemini_live, gemini_models, online_ai
from bienbanhop.models import Meeting, Segment
from bienbanhop.settings import Settings

WORKER = Path(os.path.dirname(__file__), "..", "proxy-cloudflare",
              "worker.js").read_text(encoding="utf-8")


def make(**kw):
    base = dict(online_source="cloudflare", online_enabled=True,
                gemini_api_key="", groq_api_key="gsk_x",
                proxy_url="https://proxy.example", proxy_token="ma-chung",
                groq_stt_model="whisper-large-v3-turbo",
                client_id="may-1")
    base.update(kw)
    return SimpleNamespace(**base)


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class WorkerTest(unittest.TestCase):
    def test_worker_gemini_endpoints_and_secret(self):
        for needle in ('"/gemini/live"', '"/gemini/models"',
                       '"/gemini/rewrite"', "env.GEMINI_API_KEY",
                       "WebSocketPair", 'Upgrade: "websocket"',
                       "gemini_not_configured", "shared_busy",
                       "MAX_SHARED_CLIENTS = 5"):
            self.assertIn(needle, WORKER)
        # Khóa không bao giờ nằm trong mã nguồn/trả về app.
        self.assertNotRegex(WORKER, r"AIza[\\w-]{20,}")
        self.assertIn("x-goog-api-key", WORKER)

    def test_worker_auth_before_gemini(self):
        self.assertLess(WORKER.index("authorized(request, env)"),
                        WORKER.index("handleGeminiLive(request, env)"))


class ChainAndBadgeTest(unittest.TestCase):
    def test_shared_gemini_first_without_own_key(self):
        chain = online_ai.priority_chain(make())
        self.assertEqual([c["source"] for c in chain],
                         ["gemini_live", "groq", "cloudflare"])
        self.assertEqual(chain[0]["gemini_mode"], "shared")
        self.assertEqual(chain[0]["api_key"], "")
        self.assertEqual(chain[0]["proxy_token"], "ma-chung")
        self.assertEqual(online_ai.gemini_mode(make()), "shared")
        self.assertIn("Gemini (dùng chung)",
                      online_ai.badge_text(make(), "ok", {}))

    def test_own_key_overrides_shared(self):
        settings = make(gemini_api_key="khoa-rieng")
        chain = online_ai.priority_chain(settings)
        self.assertEqual(chain[0]["gemini_mode"], "own")
        self.assertFalse(chain[0]["using_proxy"])
        self.assertIn("Gemini (khóa riêng)",
                      online_ai.badge_text(settings, "ok", {}))
        self.assertNotIn("khoa-rieng",
                         online_ai.badge_text(settings, "ok", {}))

    def test_no_embedded_key_and_settings_text(self):
        self.assertEqual(Settings().gemini_api_key, "")
        ui = Path(os.path.dirname(__file__), "..", "bienbanhop",
                  "ui.py").read_text(encoding="utf-8")
        self.assertIn("Đang dùng Gemini dùng chung của Phòng; có ",
                      ui)
        self.assertIn("thì nhập vào đây để dùng khóa riêng",
                      ui)


class SharedRewriteTest(unittest.TestCase):
    def meeting(self):
        return Meeting(segments=[Segment(
            start=0, end=5, speaker="Người nói 1",
            text="Tổng đàn heo tăng.")])

    def test_rewrite_via_proxy_models_then_rewrite(self):
        calls = []

        def opener(request, timeout=90):
            calls.append((request.full_url, dict(request.headers)))
            if request.full_url.endswith("/gemini/models"):
                return FakeResponse({"models": [
                    {"name": "models/gemini-2.5-flash",
                     "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/gemini-3.6-flash",
                     "supportedGenerationMethods": ["generateContent"]},
                ]})
            body = json.loads(request.data.decode("utf-8"))
            self.assertEqual(body["model"], "gemini-3.6-flash")
            return FakeResponse({"text": "BIÊN BẢN DÙNG CHUNG",
                                 "model": body["model"]})

        used = []
        text = ai_summary.rewrite_minutes_with_gemini(
            self.meeting(), "CHI CỤC", "", "auto", opener=opener,
            on_model_used=used.append,
            proxy_url="https://proxy.example", proxy_token="ma-chung",
            client_id="may-1")
        self.assertEqual(text, "BIÊN BẢN DÙNG CHUNG")
        self.assertEqual(used, ["gemini-3.6-flash"])
        self.assertTrue(calls[0][0].endswith("/gemini/models"))
        self.assertTrue(calls[1][0].endswith("/gemini/rewrite"))
        for _url, headers in calls:
            self.assertEqual(headers.get("Authorization"),
                             "Bearer ma-chung")
            self.assertNotIn("x-goog-api-key",
                             {k.lower() for k in headers})

    def test_models_via_proxy_ranking(self):
        def opener(request, timeout=15):
            return FakeResponse({"models": [
                {"name": "models/gemini-2.5-flash-lite",
                 "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.5-flash",
                 "supportedGenerationMethods": ["generateContent"]},
            ]})
        candidates = gemini_models.resolve_candidates_via_proxy(
            "https://proxy.example", "ma-chung", "auto",
            opener=opener)
        self.assertEqual(candidates[0], "gemini-2.5-flash")


class SharedLiveTest(unittest.TestCase):
    def test_proxy_ws_url(self):
        self.assertEqual(
            gemini_live._proxy_ws_url("https://proxy.example/"),
            "wss://proxy.example/gemini/live")

    def test_check_live_via_proxy(self):
        class FakeWS:
            def __init__(self):
                self.sent = []

            def settimeout(self, timeout):
                pass

            def send(self, data):
                self.sent.append(data)

            def recv(self):
                return json.dumps({"setupComplete": {}})

            def close(self):
                pass

        model = gemini_live.check_gemini_live(
            "", proxy_url="https://proxy.example",
            proxy_token="ma-chung",
            connect_fn=lambda key, timeout: FakeWS())
        self.assertEqual(model, "gemini-transcribe-live-1")

    def test_streamer_shared_mode(self):
        streamer = gemini_live.GeminiLiveStreamer(
            "", on_partial=lambda *a: None, on_final=lambda *a: None,
            on_status=lambda *a: None, on_fallback=lambda *a: None,
            clock=lambda: 0.0,
            proxy_url="https://proxy.example",
            proxy_token="ma-chung", client_id="may-1",
            log_path=os.path.join(os.path.dirname(__file__),
                                  "tmp-live.log"))
        self.assertEqual(streamer.mode, "shared")


if __name__ == "__main__":
    unittest.main()
