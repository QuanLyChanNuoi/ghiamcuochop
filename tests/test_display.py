"""Kiểm thử co giãn giao diện theo màn hình laptop 10-15 inch."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.display import compute_ui_layout, scaled_dialog_size


class ComputeUiLayoutTest(unittest.TestCase):
    # (màn hình, tỷ lệ kỳ vọng) — gồm cả trường hợp Windows phóng
    # 125-150% khiến vùng làm việc thực tế nhỏ hơn độ phân giải gốc.
    # Cửa sổ mở phóng to tối đa nên tỷ lệ suy ra từ toàn màn hình,
    # chặn trên 1.0.
    CASES = [
        ((1024, 600), 0.68),    # laptop 10 inch / phóng lớn
        ((1093, 614), 0.68),    # 1366x768 ở mức phóng 125%
        ((1280, 720), 0.75),    # 13.3 inch HD
        ((1366, 768), 0.80),    # 13.3-15.6 inch HD phổ biến
        ((1536, 864), 0.90),    # 1920x1080 ở mức phóng 125%
        ((1920, 1080), 1.0),    # Full HD: tỷ lệ gốc
        ((2560, 1440), 1.0),    # màn hình lớn: chặn ở 1.0
    ]

    def test_scale_per_screen(self):
        for (sw, sh), expected in self.CASES:
            with self.subTest(screen=(sw, sh)):
                self.assertEqual(compute_ui_layout(sw, sh).scale, expected)

    def test_opens_maximized(self):
        for (sw, sh), _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                self.assertTrue(compute_ui_layout(sw, sh).maximized)

    def test_restore_window_fits_screen(self):
        for (sw, sh), _ in self.CASES:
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

    def test_three_columns_fit_at_minimum(self):
        # 3 cột tối thiểu 310+560+400=1270px ở tỷ lệ 1.0 phải vừa
        # bề ngang tối thiểu của cửa sổ ở mọi kích thước màn hình.
        for (sw, sh), _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertLessEqual(1270 * layout.scale, layout.min_width)

    def test_restore_window_smaller_than_screen(self):
        # Thu nhỏ lại từ phóng to tối đa: cửa sổ khoảng 84%x86% màn
        # hình, căn giữa; màn hình lớn chặn ở 1440x900.
        expected = {
            (1920, 1080): (1440, 900),
            (1366, 768): (1147, 660),
            (1280, 720): (1075, 619),
        }
        for (sw, sh), (width, height) in expected.items():
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertEqual((layout.width, layout.height),
                                 (width, height))
                self.assertLessEqual(layout.width / sw, 0.85)
                self.assertLessEqual(layout.height / sh, 0.87)
                # Căn giữa (lệch tối đa 1px do làm tròn).
                self.assertLessEqual(abs(2 * layout.x + layout.width - sw), 1)
                self.assertLessEqual(abs(2 * layout.y + layout.height - sh), 1)
        layout = compute_ui_layout(2560, 1440)
        self.assertEqual((layout.width, layout.height), (1440, 900))

    def test_dialog_fits_small_screen(self):
        layout = compute_ui_layout(1024, 600)
        width, height = scaled_dialog_size(640, 720, layout.scale, 1024, 600)
        self.assertLessEqual(width, 1024)
        self.assertLessEqual(height, 600)


if __name__ == "__main__":
    unittest.main()
