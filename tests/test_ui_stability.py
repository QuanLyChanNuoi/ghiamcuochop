"""Chống nhấp nháy/nhảy giao diện khi chép lời dài (ui_stability)."""
import unittest

from bienbanhop.ui_stability import (
    RateLimiter,
    TextGate,
    changed_bar_indexes,
    is_at_bottom,
    waveform_bars,
)


class RateLimiterTests(unittest.TestCase):
    def test_caps_redraw_rate(self):
        limiter = RateLimiter(0.08)  # ~12 khung/giây cho sóng âm
        self.assertTrue(limiter.allow(0.0))
        self.assertFalse(limiter.allow(0.03))
        self.assertFalse(limiter.allow(0.07))
        self.assertTrue(limiter.allow(0.08))
        self.assertTrue(limiter.allow(0.09, force=True))


class TextGateTests(unittest.TestCase):
    def test_partial_updates_throttled_and_coalesced(self):
        gate = TextGate(min_interval=0.25)
        self.assertEqual(gate.offer("xin", 0.0), "xin")
        # Chữ tạm đến dày hơn 4 lần/giây: gộp, chỉ giữ bản mới nhất.
        self.assertIsNone(gate.offer("xin chào", 0.05))
        self.assertIsNone(gate.offer("xin chào các", 0.10))
        self.assertIsNone(gate.flush(0.20))
        self.assertEqual(gate.flush(0.26), "xin chào các")
        self.assertIsNone(gate.flush(1.0))

    def test_unchanged_text_never_redraws(self):
        gate = TextGate(min_interval=0.25)
        self.assertEqual(gate.offer("Đang nghe", 0.0), "Đang nghe")
        self.assertIsNone(gate.offer("Đang nghe", 10.0))
        self.assertIsNone(gate.flush(10.0))

    def test_clear_shows_immediately(self):
        gate = TextGate(min_interval=0.25)
        gate.offer("🎧 Đang nghe: một câu dài", 0.0)
        self.assertEqual(gate.offer("", 0.05, force=True), "")

    def test_status_gate_one_per_second_keeps_latest(self):
        gate = TextGate(min_interval=1.0)
        self.assertEqual(gate.offer("Đã lưu · 8 câu", 0.0),
                         "Đã lưu · 8 câu")
        self.assertIsNone(gate.offer("Đã lưu · 9 câu", 0.4))
        self.assertIsNone(gate.offer("Đã lưu · 10 câu", 0.8))
        self.assertEqual(gate.flush(1.01), "Đã lưu · 10 câu")


class ScrollTests(unittest.TestCase):
    def test_only_autoscroll_when_at_bottom(self):
        self.assertTrue(is_at_bottom((0.9, 1.0)))
        self.assertTrue(is_at_bottom((0.0, 1.0)))   # nội dung ngắn
        self.assertFalse(is_at_bottom((0.2, 0.55)))  # đang đọc lại
        self.assertTrue(is_at_bottom(None))          # lỗi: mặc định cuộn


class WaveformTests(unittest.TestCase):
    def test_identical_frames_need_no_redraw(self):
        levels = [(0.0, "#7C5CFC")] * 72
        first = waveform_bars(levels, 600, 74)
        second = waveform_bars(list(levels), 600, 74)
        self.assertEqual(changed_bar_indexes(first, second), [])

    def test_only_changed_bars_redraw(self):
        quiet = [(0.0, "#7C5CFC")] * 72
        speaking = quiet[:-1] + [(0.3, "#2DD4BF")]
        changed = changed_bar_indexes(
            waveform_bars(quiet, 600, 74),
            waveform_bars(speaking, 600, 74))
        self.assertEqual(changed, [71])

    def test_loud_bar_is_red_and_resize_redraws_all(self):
        bars = waveform_bars([(0.9, "#2DD4BF")], 600, 74)
        self.assertEqual(bars[0][4], "#F04452")
        self.assertEqual(
            changed_bar_indexes(bars, waveform_bars(
                [(0.0, "#000000")] * 3, 600, 74)), [0, 1, 2])


if __name__ == "__main__":
    unittest.main()
