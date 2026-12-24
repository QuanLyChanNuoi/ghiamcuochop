"""Kiểm thử bố cục thích ứng màn hình 10 -> 32 inch."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.display import (
    FONT_SIZE_BONUS,
    UI_SCALE_PRESETS,
    WORK_AREA_RESERVE_HEIGHT,
    clamp_user_ui_scale,
    column_min_widths,
    compute_ui_layout,
    compute_ui_scale,
    content_fits_height,
    effective_font_size,
    fixed_height_total,
    font_design_size,
    responsive_metrics,
    scaled_dialog_size,
    tk_font_size,
)
from bienbanhop.settings import Settings


class ComputeUiLayoutTest(unittest.TestCase):
    # (màn hình, cửa sổ khởi động kỳ vọng, tỷ lệ giao diện kỳ vọng).
    # Mục tiêu là 75% x 78% màn hình, nhưng cửa sổ tối thiểu
    # 1024x600 nên màn hình nhỏ sẽ lớn hơn tỷ lệ mục tiêu.
    # Màn hình nhỏ 13.3 inch: chiều cao tính trên vùng làm việc đã
    # trừ thanh tác vụ + thanh tiêu đề (80px), tỷ lệ chặn 0.60-0.65
    # để chân giao diện không bị che và giao diện không quá to.
    CASES = [
        ((1024, 600), (1024, 520), 0.55),   # 10 inch
        ((1280, 800), (1203, 698), 0.60),   # 10 inch
        ((1280, 720), (1203, 620), 0.60),   # 13.3 inch phóng 150%
        ((1366, 768), (1284, 667), 0.60),   # laptop 13.3 inch HD
        ((1536, 864), (1443, 760), 0.66),   # Full HD phóng 125%
        ((1920, 1080), (1440, 842), 0.90),  # 15.6-24 inch Full HD
        ((2560, 1440), (1920, 1123), 1.14),  # 24-32 inch 2K
        ((3840, 2160), (2400, 1350), 1.24),  # 32 inch 4K, chặn cửa sổ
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
                # Căn giữa bề ngang (lệch tối đa 1px do làm tròn).
                self.assertLessEqual(
                    abs(2 * layout.x + layout.width - sw), 1)
                # Căn giữa trong vùng làm việc (trừ thanh tác vụ +
                # thanh tiêu đề), đáy không trượt xuống dưới.
                work = sh - WORK_AREA_RESERVE_HEIGHT
                self.assertLessEqual(
                    abs(2 * layout.y + layout.height - work), 1)

    def test_target_fraction_when_above_minimum(self):
        for sw, sh in ((1920, 1080), (2560, 1440)):
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertEqual(layout.width, int(sw * 0.75))
                self.assertEqual(layout.height, int(sh * 0.78))

    def test_minimum_window_on_smaller_screens(self):
        # Màn hình nhỏ: mức tối thiểu 1024x600 được ưu tiên hơn
        # tỷ lệ mục tiêu để 3 cột còn thao tác được.
        layout = compute_ui_layout(1280, 720)
        self.assertEqual((layout.width, layout.height), (1203, 620))
        self.assertGreater(layout.width, int(1280 * 0.75))
        self.assertEqual((layout.min_width, layout.min_height),
                         (1024, 600))

        layout = compute_ui_layout(1366, 768)
        self.assertEqual((layout.width, layout.height), (1284, 667))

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
        self.assertEqual(compute_ui_scale(1920, 1080), 1.00)
        # Phóng to tối đa trên màn hình 13.3 inch: tỷ lệ vẫn bị chặn
        # trần theo màn hình, giao diện không phình trở lại.
        self.assertEqual(compute_ui_scale(1366, 768, 1366), 0.60)
        self.assertEqual(compute_ui_scale(1536, 864, 1536), 0.66)
        self.assertEqual(compute_ui_scale(1280, 720, 1280), 0.60)
        self.assertEqual(compute_ui_scale(1024, 600, 1024), 0.55)
        # Sàn tỷ lệ cho cửa sổ rất thấp/hẹp.
        self.assertEqual(compute_ui_scale(800, 500), 0.55)

    def test_responsive_metrics_fit_small_screens(self):
        # 10-13.3 inch: mọi cỡ logic <=1536px đều ở chế độ gọn.
        for (sw, sh), _, _ in self.CASES[:5]:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                metrics = responsive_metrics(layout.width, layout.height, sw)
                self.assertTrue(metrics.compact)
                self.assertEqual(metrics.speaker_columns, 3)
                # Tổng bề ngang tối thiểu 3 cột + đệm + khe vừa cửa sổ,
                # còn dư cho cột giữa/phải giãn ra.
                self.assertLess(metrics.columns_total, layout.width)
                self.assertGreater(
                    layout.width - metrics.columns_total, 120)
                # Cột trái gọn hẹp hơn bản thường ở cùng tỷ lệ.
                self.assertLess(
                    metrics.column_mins[0],
                    column_min_widths(metrics.scale)[0])

    def test_bottom_fits_work_area_small_screens(self):
        # Đáy cửa sổ + thanh tiêu đề (~32px) phải nằm trên thanh tác
        # vụ (~48px): chân giao diện không bị che như v1.0.81.
        for (sw, sh), _, _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertLessEqual(
                    layout.y + layout.height + 32, sh - 48)
                self.assertLessEqual(
                    layout.height,
                    sh - WORK_AREA_RESERVE_HEIGHT)

    def test_fixed_heights_plus_footer_fit_window(self):
        # Tổng chiều cao cố định (header, thẻ ghi, người nói, phần
        # cố định thẻ chép lời, chân) + khung chép lời tối thiểu
        # phải vừa chiều cao cửa sổ ở mọi cỡ màn hình nhỏ.
        for (sw, sh), _, _ in self.CASES:
            with self.subTest(screen=(sw, sh)):
                layout = compute_ui_layout(sw, sh)
                self.assertTrue(
                    content_fits_height(layout.height, layout.scale))
                self.assertLess(
                    fixed_height_total(layout.scale), layout.height)

    def test_scale_curve_monotonic_across_sizes(self):
        scales = [compute_ui_layout(sw, sh).scale
                  for (sw, sh), _, _ in self.CASES]
        self.assertEqual(scales, sorted(scales))
        self.assertEqual(scales[0], 0.55)   # 10 inch
        self.assertEqual(scales[-1], 1.24)  # 32 inch 4K

    def test_font_two_sizes_larger_everywhere(self):
        # Chữ mặc định lớn hơn 2 size ở mọi màn hình: cỡ thiết kế
        # +2, chữ thật tăng theo tỷ lệ; hàng chép lời Tk thuần có
        # sàn 9pt nên trên 13.3 inch vẫn to hơn bản cũ (8pt).
        self.assertEqual(FONT_SIZE_BONUS, 2)
        self.assertEqual(font_design_size(11), 13)
        self.assertEqual(font_design_size(12), 14)
        for (sw, sh), _, scale in self.CASES:
            with self.subTest(screen=(sw, sh)):
                self.assertGreater(effective_font_size(11, scale),
                                   11 * scale)
        self.assertEqual(tk_font_size(12, 0.60), 10)
        self.assertGreater(tk_font_size(12, 0.60), 8)
        self.assertEqual(tk_font_size(12, 1.15), 17)

    def test_user_ui_scale_presets(self):
        self.assertEqual(UI_SCALE_PRESETS, (0.85, 1.0, 1.15, 1.30))
        self.assertEqual(Settings().ui_scale, 1.0)
        self.assertEqual(Settings(ui_scale=1.3).ui_scale, 1.3)
        self.assertEqual(Settings(ui_scale=0.85).ui_scale, 0.85)
        # Giá trị lạ/gần mốc snap về mốc hợp lệ gần nhất.
        self.assertEqual(clamp_user_ui_scale("lớn"), 1.0)
        self.assertEqual(clamp_user_ui_scale(None), 1.0)
        self.assertEqual(clamp_user_ui_scale(1.22), 1.15)
        self.assertEqual(clamp_user_ui_scale(9), 1.30)

    def test_user_ui_scale_multiplies_auto_scale(self):
        # 13.3 inch: mặc định 0.60, Rất lớn 130% -> 0.78, Nhỏ -> 0.51.
        self.assertEqual(compute_ui_layout(1366, 768).scale, 0.60)
        self.assertEqual(compute_ui_layout(1366, 768, 1.30).scale, 0.78)
        self.assertEqual(compute_ui_layout(1366, 768, 0.85).scale, 0.51)
        self.assertEqual(compute_ui_scale(1366, 768, 1366, 1.15), 0.69)
        # Cửa sổ khởi động không đổi kích thước theo hệ số người dùng,
        # chỉ chữ/widget phóng to/thu nhỏ bên trong.
        for preset in UI_SCALE_PRESETS:
            layout = compute_ui_layout(1366, 768, preset)
            self.assertEqual((layout.width, layout.height), (1284, 667))

    def test_user_ui_scale_extremes_fit_height(self):
        # Cả hai cực 85%/130% trên màn hình nhỏ: chiều cao cố định +
        # khung chép lời tối thiểu vẫn vừa cửa sổ, chân không bị che.
        for (sw, sh), _, _ in self.CASES:
            for preset in UI_SCALE_PRESETS:
                with self.subTest(screen=(sw, sh), preset=preset):
                    layout = compute_ui_layout(sw, sh, preset)
                    self.assertTrue(content_fits_height(
                        layout.height, layout.scale))
                    metrics = responsive_metrics(
                        layout.width, layout.height, sw, preset)
                    self.assertLess(metrics.columns_total, layout.width)

    def test_dialog_fits_small_screen(self):
        layout = compute_ui_layout(1024, 600)
        width, height = scaled_dialog_size(
            640, 720, layout.scale, 1024, 600)
        self.assertLessEqual(width, 1024)
        self.assertLessEqual(height, 600)


if __name__ == "__main__":
    unittest.main()
