import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path

from bienbanhop import ai_summary, gemini_models
from bienbanhop.models import Meeting, Segment
from bienbanhop.settings import Settings


def entry(name, methods=("generateContent",)):
    return {"name": f"models/{name}",
            "supportedGenerationMethods": list(methods)}


FAKE_MODELS = [
    entry("gemini-2.5-flash"),
    entry("gemini-3.8-flash"),
    entry("gemini-3.8-flash-lite"),
    entry("gemini-3.6-flash"),
    entry("gemini-3.9-flash-preview"),
    entry("gemini-3.8-pro"),
    entry("gemini-3.8-flash-image"),
    entry("gemini-3.8-flash-tts"),
    entry("gemini-transcribe-live-1"),
    entry("gemini-embedding-001"),
    entry("gemini-3.8-flash", methods=("embedContent",)),
]


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def http_error(code, message):
    return urllib.error.HTTPError(
        "https://example.invalid", code, message, {},
        io.BytesIO(json.dumps(
            {"error": {"message": message}}).encode("utf-8")))


class RankingTest(unittest.TestCase):
    def test_flash_newest_first_preview_and_paid_excluded(self):
        ranked = gemini_models.rank_free_flash_models(FAKE_MODELS)
        self.assertEqual(ranked, [
            "gemini-3.8-flash",
            "gemini-3.6-flash",
            "gemini-2.5-flash",
            "gemini-3.8-flash-lite",
        ])

    def test_preview_used_only_when_no_stable(self):
        ranked = gemini_models.rank_free_flash_models(
            [entry("gemini-3.9-flash-preview")])
        self.assertEqual(ranked, ["gemini-3.9-flash-preview"])

    def test_latest_alias_ranks_first(self):
        ranked = gemini_models.rank_free_flash_models(
            ["gemini-3.8-flash", "gemini-flash-latest"])
        self.assertEqual(ranked[0], "gemini-flash-latest")


class ResolveCandidatesTest(unittest.TestCase):
    def test_manual_model_kept_as_is(self):
        self.assertEqual(
            gemini_models.resolve_candidates("key", "gemini-2.5-flash"),
            ["gemini-2.5-flash"])

    def test_auto_fetches_ranks_and_caches_per_key_day(self):
        calls = []

        def opener(request, timeout=15):
            calls.append(request.full_url)
            return FakeResponse({"models": FAKE_MODELS})

        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "cache.json")
            first = gemini_models.resolve_candidates(
                "key-1", "auto", opener=opener, cache_path=cache,
                today="2026-12-23")
            second = gemini_models.resolve_candidates(
                "key-1", "auto", opener=opener, cache_path=cache,
                today="2026-12-23")
            other_key = gemini_models.resolve_candidates(
                "key-2", "auto", opener=opener, cache_path=cache,
                today="2026-12-23")
        self.assertEqual(first[0], "gemini-3.8-flash")
        self.assertEqual(first, second)
        self.assertEqual(other_key, first)
        self.assertEqual(len(calls), 2)  # lần 2 cùng khóa/ngày dùng đệm

    def test_list_failure_falls_back_to_builtin(self):
        def opener(request, timeout=15):
            raise OSError("mất mạng")

        with tempfile.TemporaryDirectory() as tmp:
            candidates = gemini_models.resolve_candidates(
                "key", "auto", opener=opener,
                cache_path=os.path.join(tmp, "cache.json"))
        self.assertEqual(candidates, gemini_models.BUILTIN_CANDIDATES)

    def test_default_setting_is_auto_manual_preserved(self):
        self.assertEqual(Settings().gemini_model, "auto")
        self.assertEqual(
            Settings(gemini_model="gemini-2.5-flash").gemini_model,
            "gemini-2.5-flash")
        self.assertEqual(Settings(gemini_model="").gemini_model, "auto")

    def test_resolved_label(self):
        self.assertIn("(tự động)", gemini_models.resolved_label(Settings(
            gemini_model="auto", gemini_model_resolved="gemini-3.8-flash")))
        self.assertIn("(tự nhập)", gemini_models.resolved_label(Settings(
            gemini_model="gemini-2.5-flash")))


class RewriteFallbackTest(unittest.TestCase):
    def meeting(self):
        return Meeting(segments=[Segment(
            start=0, end=5, speaker="Người nói 1",
            text="Tổng đàn heo đạt một triệu ba trăm nghìn con.")])

    def test_model_not_found_falls_through_to_next(self):
        tried = []

        def opener(request, timeout=90):
            url = request.full_url
            if url.endswith("/models") or "/models?" in url:
                return FakeResponse({"models": FAKE_MODELS})
            tried.append(url)
            if "gemini-3.8-flash:" in url:
                raise http_error(404, "model not found")
            return FakeResponse({"candidates": [{"content": {"parts": [
                {"text": "BIÊN BẢN HOÀN CHỈNH"}]}}]})

        used = []
        with tempfile.TemporaryDirectory() as tmp:
            text = ai_summary.rewrite_minutes_with_gemini(
                self.meeting(), "CHI CỤC", "key", "auto",
                opener=opener, on_model_used=used.append,
                cache_path=os.path.join(tmp, "cache.json"))
        self.assertEqual(text, "BIÊN BẢN HOÀN CHỈNH")
        self.assertEqual(used, ["gemini-3.6-flash"])
        self.assertEqual(len(tried), 2)

    def test_quota_error_falls_through_and_all_fail_message(self):
        def opener(request, timeout=90):
            if "/models?" in request.full_url:
                return FakeResponse({"models": FAKE_MODELS})
            raise http_error(429, "quota exceeded")

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError) as ctx:
                ai_summary.rewrite_minutes_with_gemini(
                    self.meeting(), "CHI CỤC", "key", "auto",
                    opener=opener,
                    cache_path=os.path.join(tmp, "cache.json"))
        message = str(ctx.exception)
        self.assertIn("đã thử", message)
        self.assertIn("gemini-3.8-flash", message)
        self.assertIn("429", message)

    def test_manual_model_no_fallback(self):
        tried = []

        def opener(request, timeout=90):
            tried.append(request.full_url)
            raise http_error(404, "model not found")

        with self.assertRaises(ValueError):
            ai_summary.rewrite_minutes_with_gemini(
                self.meeting(), "CHI CỤC", "key", "gemini-2.5-flash",
                opener=opener)
        self.assertEqual(len(tried), 1)
        self.assertIn("gemini-2.5-flash:generateContent", tried[0])

    def test_settings_dialog_has_auto_mode(self):
        ui_source = Path(
            os.path.dirname(__file__), "..", "bienbanhop", "ui.py"
        ).read_text(encoding="utf-8")
        self.assertIn("Tự động (khuyên dùng)", ui_source)
        self.assertIn("gemini_models.resolved_label", ui_source)


if __name__ == "__main__":
    unittest.main()
