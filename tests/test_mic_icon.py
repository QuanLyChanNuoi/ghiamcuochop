"""Icon micro vàng VIP: không emoji/ô vuông, đủ 3 trạng thái."""
import unittest
from pathlib import Path

UI = (Path(__file__).resolve().parent.parent
      / "bienbanhop" / "ui.py").read_text(encoding="utf-8")


class MicIconTest(unittest.TestCase):
    def test_sys_imported_for_window_icon(self):
        # Thiếu import sys làm _set_window_icon lỗi âm thầm,
        # cửa sổ rơi về icon vuông xanh mặc định.
        self.assertIn("\nimport sys\n", UI)

    def test_no_mic_emoji_or_glyph_button(self):
        self.assertNotIn("🎙", UI)
        self.assertIn('_mic_image("idle"', UI)
        self.assertIn('_mic_image("recording"', UI)
        self.assertIn('_mic_image("paused"', UI)

    def test_draw_mic_states(self):
        from bienbanhop.icon_art import draw_mic
        colors = set()
        for state in ("idle", "recording", "paused"):
            image = draw_mic(128, state)
            self.assertEqual(image.size, (128, 128))
            colors.add(image.getpixel((64, 40))[:3])
        self.assertEqual(len(colors), 3)


if __name__ == "__main__":
    unittest.main()
