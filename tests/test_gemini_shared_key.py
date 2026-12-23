import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from bienbanhop import settings as settings_module
from bienbanhop.settings import Settings, resolve_shared_gemini_key


class SharedGeminiKeyTest(unittest.TestCase):
    def test_whichever_legacy_field_was_filled_wins(self):
        self.assertEqual(
            resolve_shared_gemini_key(
                {"gemini_live_api_key": " streaming-key "}),
            "streaming-key")
        self.assertEqual(
            resolve_shared_gemini_key(
                {"gemini_api_key": " rewrite-key "}),
            "rewrite-key")

    def test_conflicting_keys_prefer_currently_selected_feature(self):
        values = {
            "gemini_api_key": "rewrite-key",
            "gemini_live_api_key": "streaming-key",
        }
        self.assertEqual(
            resolve_shared_gemini_key(
                {**values, "online_source": "gemini_live"}),
            "streaming-key")
        self.assertEqual(
            resolve_shared_gemini_key(
                {**values, "online_source": "groq"}),
            "rewrite-key")

    def test_ai_enabled_is_derived_from_shared_key(self):
        self.assertTrue(Settings(gemini_api_key="k").ai_enabled)
        self.assertFalse(
            Settings(gemini_api_key="", ai_enabled=True).ai_enabled)

    def test_load_settings_migrates_legacy_streaming_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "settings.json").write_text(json.dumps({
                "online_source": "gemini_live",
                "gemini_live_api_key": "legacy-streaming-key",
                "ai_enabled": False,
            }), encoding="utf-8")
            with mock.patch.object(settings_module, "APP_HOME", tmp):
                loaded = settings_module.load_settings()
        self.assertEqual(loaded.gemini_api_key, "legacy-streaming-key")
        self.assertTrue(loaded.ai_enabled)

    def test_settings_dialog_has_one_gemini_key_field(self):
        ui_source = Path(
            os.path.dirname(__file__), "..", "bienbanhop", "ui.py"
        ).read_text(encoding="utf-8")
        self.assertEqual(
            ui_source.count('"Khóa API Gemini riêng của bạn"'), 1)
        self.assertNotIn("Bật Gemini (chỉ khi chọn Gemini ở trên)",
                         ui_source)
        self.assertNotIn("gemini_live_key_entry", ui_source)
        self.assertIn("Mỗi người dùng khóa Gemini riêng của mình",
                      ui_source)
        self.assertNotIn("dùng chung của Phòng", ui_source)
        self.assertIn("secret=True", ui_source)
        self.assertIn("👁 Hiện", ui_source)


if __name__ == "__main__":
    unittest.main()
