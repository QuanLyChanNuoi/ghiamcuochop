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


class DiffSpanTests(unittest.TestCase):
    def test_identical_and_append_only(self):
        from bienbanhop.ui_stability import diff_span
        self.assertEqual(diff_span("abc", "abc"), (3, 3, ""))
        start, end, repl = diff_span("Biên bản\n- câu 1\n",
                                     "Biên bản\n- câu 1\n- câu 2\n")
        self.assertEqual("Biên bản\n- câu 1\n"[:start] + repl
                         + "Biên bản\n- câu 1\n"[end:],
                         "Biên bản\n- câu 1\n- câu 2\n")
        # Chỉ đoạn cuối đổi, không thay toàn bộ ô biên bản.
        self.assertGreater(start, 10)

    def test_middle_change_is_minimal(self):
        from bienbanhop.ui_stability import diff_span
        old = "Thời gian: 00 giờ 05 phút\nNội dung giữ nguyên dài"
        new = "Thời gian: 00 giờ 06 phút\nNội dung giữ nguyên dài"
        start, end, repl = diff_span(old, new)
        self.assertEqual(old[:start] + repl + old[end:], new)
        self.assertLess(end - start, 5)


class TailTextTests(unittest.TestCase):
    def test_partial_keeps_only_tail_two_lines(self):
        from bienbanhop.ui_stability import tail_text
        long_text = "câu nói rất dài " * 40
        shown = tail_text(long_text, 220)
        self.assertLessEqual(len(shown), 220)
        self.assertTrue(shown.startswith("…"))
        self.assertTrue(long_text.endswith(shown[1:]))
        self.assertEqual(tail_text("ngắn", 220), "ngắn")


class LevelWarningTests(unittest.TestCase):
    def test_quiet_warning_does_not_flicker_at_threshold(self):
        from bienbanhop.ui_stability import LevelWarningState
        state = LevelWarningState(sustain=0.75)
        # Mức âm dao động quanh ngưỡng 0,008: không bật cảnh báo ngay.
        t = 0.0
        for level in (0.005, 0.012, 0.004, 0.015, 0.006):
            self.assertEqual(state.update(level, 0.05, t), "")
            t += 0.25
        # Nhỏ hẳn và giữ lâu: bật; nhích lên 0,015 vẫn giữ (vùng chết).
        self.assertEqual(state.update(0.05, 0.2, 1.25), "")
        self.assertEqual(state.update(0.004, 0.05, 2.0), "")
        self.assertEqual(state.update(0.004, 0.05, 2.8), "quiet")
        self.assertEqual(state.update(0.015, 0.05, 3.0), "quiet")
        self.assertEqual(state.update(0.05, 0.2, 3.2), "quiet")
        self.assertEqual(state.update(0.05, 0.2, 4.0), "")

    def test_loud_warning_sustained(self):
        from bienbanhop.ui_stability import LevelWarningState
        state = LevelWarningState(sustain=0.75)
        self.assertEqual(state.update(0.5, 0.99, 0.0), "")
        self.assertEqual(state.update(0.5, 0.99, 0.8), "loud")
        self.assertEqual(state.update(0.4, 0.95, 1.0), "loud")


class LayoutCounterTests(unittest.TestCase):
    def test_summary_per_minute(self):
        from bienbanhop.ui_stability import LayoutUpdateCounter
        counter = LayoutUpdateCounter(window=60.0)
        counter.record("label", 0.0)
        counter.record("label", 10.0)
        counter.record("minutes", 20.0)
        self.assertIsNone(counter.maybe_summary(30.0))
        line = counter.maybe_summary(61.0)
        self.assertIn("label=2", line)
        self.assertIn("minutes=1", line)
        # Cửa sổ mới bắt đầu lại từ 0.
        self.assertIsNone(counter.maybe_summary(90.0))
        self.assertIn("không có", counter.maybe_summary(122.0))


class FrameTimeTrackerTests(unittest.TestCase):
    def test_summary_reports_slow_frames(self):
        from bienbanhop.ui_stability import FrameTimeTracker
        tracker = FrameTimeTracker()
        for ms in (2.0, 4.0, 6.0, 80.0):
            tracker.record(ms)
        line = tracker.summary_and_reset()
        self.assertIn("n=4", line)
        self.assertIn("max=80.0ms", line)
        self.assertIn("vượt50ms=1", line)
        self.assertIn("chưa có mẫu", tracker.summary_and_reset())
