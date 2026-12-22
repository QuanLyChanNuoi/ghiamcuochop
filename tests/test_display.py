"""Kiểm thử cửa sổ khởi động nửa màn hình và co giãn giao diện."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.display import (
    column_min_widths,
    compute_ui_layout,
    compute_ui_scale,
    scaled_dialog_size,
)


class ComputeUiLayoutTest(unittest.TestCase):
    # (màn hình, cửa sổ khởi động kỳ vọng, tỷ lệ giao diện kỳ vọng).
    # Mục tiêu là 50% x 50% màn hình, nhưng cửa sổ tối thiểu
    # 1024x600 nên màn hình nhỏ hơn 2048x1200 sẽ lớn hơn 50%.
    CASES = [
        ((1024, 600), (1024, 600), 0.65),
        ((1093, 614), (1024, 600), 0.65),   # 1366x768 phóng 125%
        ((1280, 720), (1024, 600), 0.65),   # 13.3 inch HD
        ((1366, 768), (1024, 600), 0.65),   # laptop HD phổ biến
        ((1536, 864), (1024, 600), 0.65),   # 1920x1080 phóng 125%
        ((1920, 1080), (1024, 600), 0.65),  # Full HD
        ((2560, 1440), (1280, 720), 0.75),  # đúng 50% x 50%
        ((3840, 2160), (1920, 1080), 1.0),  # đúng 50% x 50%
    ]

    def test_launch_window_size_and_scale(self):
        for (sw, sh), (width, height), scale in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertEqual((layout.width, layout.height),
                                 (width, height))
                self.assertEqual(layout.scale, scale)

    def test_opens_centered_not_maximized(self):
        for (sw, sh), _, _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertFalse(layout.maximized)
                # Căn giữa (lệch tối đa 1px do làm tròn).
                self.assertLessEqual(
                    abs(2 * layout.x + layout.width - sw), 1)
                self.assertLessEqual(
                    abs(2 * layout.y + layout.height - sh), 1)

    def test_half_screen_when_above_minimum(self):
        for sw, sh in ((2560, 1440), (3840, 2160)):
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertEqual(layout.width, sw // 2)
                self.assertEqual(layout.height, sh // 2)

    def test_minimum_window_on_smaller_screens(self):
        # 1920x1080: đúng 50% sẽ là 960x540, quá chật cho 3 cột;
        # mức tối thiểu 1024x600 được ưu tiên.
        layout = compute_ui_layout(1920, 1080)
        self.assertEqual((layout.width, layout.height), (1024, 600))
        self.assertGreater(layout.width, 1920 // 2)
        self.assertGreater(layout.height, 1080 // 2)
        self.assertEqual((layout.min_width, layout.min_height),
                         (1024, 600))

        layout = compute_ui_layout(1366, 768)
        self.assertEqual((layout.width, layout.height), (1024, 600))

    def test_launch_window_fits_screen(self):
        for (sw, sh), _, _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertLessEqual(layout.width, sw)
                self.assertLessEqual(layout.height, sh)
                self.assertGreaterEqual(layout.x, 0)
                self.assertGreaterEqual(layout.y, 0)
                self.assertLessEqual(layout.x + layout.width, sw)
                self.assertLessEqual(layout.y + layout.height, sh)
                self.assertLessEqual(layout.min_width, layout.width)
                self.assertLessEqual(layout.min_height, layout.height)

    def test_three_columns_fit_launch_window(self):
        # Bề ngang tối thiểu 3 cột đã co theo tỷ lệ, cộng đệm ngoài
        # 28px và khoảng cách giữa các cột 20px, phải vừa cửa sổ.
        for (sw, sh), _, _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                columns = column_min_widths(layout.scale)
                self.assertLessEqual(sum(columns) + 48, layout.width)

    def test_scale_follows_window_when_maximized_manually(self):
        # Phóng to thủ công: tỷ lệ tăng theo cửa sổ; thu về kích
        # thước khởi động: tỷ lệ giảm lại.
        self.assertEqual(compute_ui_scale(1920, 1080), 1.0)
        self.assertEqual(compute_ui_scale(1366, 768), 0.80)
        self.assertEqual(compute_ui_scale(1280, 720), 0.75)
        self.assertEqual(compute_ui_scale(1024, 600), 0.65)
        # Sàn tỷ lệ cho cửa sổ rất thấp/hẹp.
        self.assertEqual(compute_ui_scale(800, 500), 0.55)

    def test_dialog_fits_small_screen(self):
        layout = compute_ui_layout(1024, 600)
        width, height = scaled_dialog_size(
            640, 720, layout.scale, 1024, 600)
        self.assertLessEqual(width, 1024)
        self.assertLessEqual(height, 600)


if __name__ == "__main__":
    unittest.main()
