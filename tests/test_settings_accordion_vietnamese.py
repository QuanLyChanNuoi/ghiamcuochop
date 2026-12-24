"""Accordion Cài đặt, tab ưu tiên 1/2/3, khung trái cố định, gõ tiếng Việt."""
import pathlib
import unicodedata
import unittest

from bienbanhop import online_ai
from bienbanhop.ui_helpers import (
    AccordionState,
    is_text_input_class,
    normalize_vietnamese_text,
)

UI_SOURCE = pathlib.Path("bienbanhop/ui.py").read_text(encoding="utf-8")


class AccordionStateTest(unittest.TestCase):
    KEYS = ("sec1", "sec2", "sec3", "sec4", "sec5", "advanced")

    def test_only_one_section_open_at_a_time(self):
        state = AccordionState(keys=self.KEYS, open_key="sec1")
        self.assertTrue(state.is_open("sec1"))
        state.toggle("sec3")
        self.assertEqual(state.open_key, "sec3")
        self.assertFalse(state.is_open("sec1"))
        state.toggle("advanced")
        self.assertEqual(state.open_key, "advanced")
        self.assertFalse(state.is_open("sec3"))

    def test_toggle_open_section_closes_it(self):
        state = AccordionState(keys=self.KEYS, open_key="sec1")
        self.assertIsNone(state.toggle("sec1"))
        self.assertIsNone(state.open_key)

    def test_unknown_key_is_ignored(self):
        state = AccordionState(keys=self.KEYS, open_key="sec1")
        self.assertEqual(state.toggle("khong-co"), "sec1")
        self.assertEqual(state.open("khong-co"), "sec1")
        self.assertIsNone(
            AccordionState(keys=self.KEYS, open_key="la").open_key)


class SourceTabsTest(unittest.TestCase):
    def test_only_selected_priority_tab_expands(self):
        for source in ("gemini_live", "groq", "cloudflare"):
            visible = online_ai.source_fields_visible(source)
            self.assertEqual(
                [name for name, shown in visible.items() if shown],
                [source])
        # Nguồn lạ/thiếu: mở tab ưu tiên 1 Gemini.
        self.assertTrue(
            online_ai.source_fields_visible("")["gemini_live"])

    def test_settings_has_priority_tabs_and_accordion(self):
        for label in ('"1 · Gemini"', '"2 · Groq"', '"3 · Cloudflare"',
                      'key="sec1"', 'key="sec2"', 'key="sec3"',
                      'key="sec4"', 'key="sec5"', 'key="advanced"',
                      'open_key="sec1"'):
            self.assertIn(label, UI_SOURCE)


class FixedLeftPanelsTest(unittest.TestCase):
    def test_library_and_info_frames_fixed_inner_scroll(self):
        # Tỷ lệ chiều cao cố định 2:5, cùng nhóm uniform; nội dung
        # dài chỉ cuộn bên trong, không đẩy khung kia.
        self.assertIn('weight=2, uniform="left-panels"', UI_SOURCE)
        self.assertIn('weight=5, uniform="left-panels"', UI_SOURCE)
        self.assertIn("self.library_panel.grid_propagate(False)",
                      UI_SOURCE)
        self.assertIn("self.info_panel.grid_propagate(False)",
                      UI_SOURCE)
        # Tiêu đề/thanh công cụ nằm ở khung ngoài, danh sách và biểu
        # mẫu nằm trong vùng cuộn riêng.
        self.assertIn("self.library_panel, text=\"THƯ VIỆN CUỘC HỌP\"",
                      UI_SOURCE)
        self.assertIn("self.library_panel, fg_color=\"transparent\")",
                      UI_SOURCE)
        self.assertIn("self.info_panel, text=\"THÔNG TIN BIÊN BẢN\"",
                      UI_SOURCE)
        self.assertIn("self.info_panel, fg_color=\"transparent\")",
                      UI_SOURCE)
        self.assertIn("refresh_library(preserve_scroll=True)",
                      UI_SOURCE)


class VietnameseTypingTest(unittest.TestCase):
    def test_decomposed_input_normalizes_to_composed(self):
        decomposed = unicodedata.normalize(
            "NFD", "  Họp chăn nuôi thú y ở Ủy ban nhân dân  ")
        result = normalize_vietnamese_text(decomposed)
        self.assertEqual(result, "Họp chăn nuôi thú y ở Ủy ban nhân dân")
        self.assertTrue(unicodedata.is_normalized("NFC", result))

    def test_diacritics_are_never_stripped(self):
        text = "Đắk Lắk, Thừa Thiên Huế, Nguyễn Luật Định, ữ ợ ệ ố ằ"
        self.assertEqual(normalize_vietnamese_text(text), text)
        self.assertEqual(normalize_vietnamese_text(None), "")

    def test_digit_shortcut_yields_to_text_inputs(self):
        # Bộ gõ VNI bỏ dấu bằng phím số: ô nhập phải được nhường phím.
        for widget_class in ("Entry", "Text", "TEntry", "TCombobox"):
            self.assertTrue(is_text_input_class(widget_class))
        for widget_class in ("Frame", "Canvas", "Button", "", None):
            self.assertFalse(is_text_input_class(widget_class))
        self.assertIn("is_text_input_class(", UI_SOURCE)

    def test_info_entries_use_vietnamese_font_without_key_filter(self):
        self.assertIn("def _prepare_vietnamese_entry", UI_SOURCE)
        # Ô thông tin biên bản/tìm kiếm/ghi chú là Tk Entry gốc
        # (VietnameseEntry) để VNI ghép dấu được; các ô còn lại
        # vẫn đặt font tiếng Việt qua _prepare_vietnamese_entry.
        self.assertIn("class VietnameseEntry(tk.Entry):", UI_SOURCE)
        self.assertGreaterEqual(
            UI_SOURCE.count("_vietnamese_entry("), 5)
        # Không validate/lọc phím nào được gắn vào ô nhập (lọc là
        # mất dấu khi bộ gõ ghép chữ).
        self.assertNotIn("validatecommand", UI_SOURCE)
        self.assertNotIn("invalidcommand", UI_SOURCE)
        # Giá trị thông tin biên bản chuẩn hóa NFC khi đọc ra.
        for snippet in (
                "normalize_vietnamese_text(self.title_entry.get())",
                "normalize_vietnamese_text(self.participant_entry.get())",
                "normalize_vietnamese_text(self.agenda_entry.get())"):
            self.assertIn(snippet, UI_SOURCE)


if __name__ == "__main__":
    unittest.main()
