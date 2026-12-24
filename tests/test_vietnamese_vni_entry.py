"""Gõ VNI trong thông tin biên bản phải ra tiếng Việt.

Ảnh của Nguyễn: "Phong2 hop5 chi cuc5" giữ nguyên chữ số trong
CustomTkinter Entry. Hai lớp sửa: ô nhập Tk gốc + chuyển VNI/Telex
dự phòng trong app (convert_vietnamese_typing).
"""
import pathlib
import unittest

from bienbanhop.ui_helpers import (
    convert_telex_word,
    convert_vietnamese_typing,
    convert_vni_word,
)

UI_SOURCE = pathlib.Path("bienbanhop/ui.py").read_text(encoding="utf-8")


def type_text(text):
    """Mô phỏng gõ từng phím: mỗi phím chạy bộ chuyển như widget."""
    current = ""
    for char in text:
        current += char
        current, _cursor = convert_vietnamese_typing(current)
    return current


class VniTypingTest(unittest.TestCase):
    def test_screenshot_case(self):
        self.assertEqual(
            type_text("Phong2 hop5 chi cuc5"),
            "Phòng họp chi cục")

    def test_names_and_marks(self):
        self.assertEqual(
            type_text("Nguye64n Lua65t D9i5nh"),
            "Nguyễn Luật Định")
        self.assertEqual(
            type_text("Le6 Vie65t Ba3o"), "Lê Việt Bảo")
        self.assertEqual(
            type_text("Cha8n nuo6i thu1 y"), "Chăn nuôi thú y")

    def test_all_tones_and_shapes(self):
        self.assertEqual(type_text("a61 a62 a63 a64 a65"),
                         "ấ ầ ẩ ẫ ậ")
        self.assertEqual(type_text("o72 u75 a81 e65"),
                         "ờ ự ắ ệ")
        self.assertEqual(type_text("tuo7i die6u2 muo6n1"),
                         "tươi diều muốn")
        self.assertEqual(type_text("d9 D9"), "đ Đ")

    def test_tone_placement_modern(self):
        self.assertEqual(
            type_text("hoa2 khoe3 thuy3 quy1 gia1 qua2 mia1 mua2"),
            "hòa khỏe thủy quý giá quà mía mùa")

    def test_normal_numbers_and_codes_preserved(self):
        self.assertEqual(
            type_text("thang 12 nam 2026"), "thang 12 nam 2026")
        self.assertEqual(type_text("KV2 CS1 A4 B2"), "KV2 CS1 A4 B2")
        self.assertEqual(
            type_text("a.b1@gmail.com"), "a.b1@gmail.com")
        self.assertEqual(type_text("12/2026"), "12/2026")

    def test_cursor_preserved_mid_text(self):
        text, cursor = convert_vietnamese_typing("Phong2 hop", 6)
        self.assertEqual(text, "Phòng hop")
        self.assertEqual(cursor, 5)

    def test_already_composed_ime_text_untouched(self):
        # Bộ gõ đã ghép dấu sẵn: không còn phím số, không đổi nữa.
        text, cursor = convert_vietnamese_typing("Phòng họp", 9)
        self.assertEqual((text, cursor), ("Phòng họp", 9))

    def test_convert_vni_word_units(self):
        self.assertEqual(convert_vni_word("Phong", "2"), "Phòng")
        self.assertEqual(convert_vni_word("hop", "5"), "họp")
        self.assertEqual(convert_vni_word("cuc", "5"), "cục")
        self.assertIsNone(convert_vni_word("KV", "2"))
        self.assertIsNone(convert_vni_word("A", "4"))


class TelexFallbackTest(unittest.TestCase):
    def test_confident_telex(self):
        self.assertEqual(type_text("hojp cujc"), "họp cục")
        self.assertEqual(type_text("phofng"), "phòng")
        self.assertEqual(type_text("Nguyeenx"), "Nguyễn")
        self.assertEqual(type_text("Ddinhj"), "Định")

    def test_english_words_untouched(self):
        self.assertEqual(
            type_text("meeting flash add book soft song"),
            "meeting flash add book soft song")
        self.assertIsNone(convert_telex_word("bus", "s"))


class NativeEntryWidgetTest(unittest.TestCase):
    def test_info_inputs_are_native_tk_entries(self):
        # Lớp widget kế thừa tk.Entry gốc, không phải CTkEntry.
        self.assertIn("class VietnameseEntry(tk.Entry):", UI_SOURCE)
        for snippet in (
                "self.search_entry = self._vietnamese_entry(",
                "self.participant_entry = self._vietnamese_entry(",
                "self.agenda_entry = self._vietnamese_entry(",
                "self.note_entry = self._vietnamese_entry(",
                "entry = self._vietnamese_entry(parent, placeholder)"):
            self.assertIn(snippet, UI_SOURCE)
        # Tên/địa điểm/chủ trì/thư ký đi qua _form_entry.
        for field in ("self.title_entry", "self.location_entry",
                      "self.chair_entry", "self.secretary_entry"):
            self.assertIn(field + " = self._form_entry(", UI_SOURCE)

    def test_no_digit_or_ime_interception(self):
        # Không validate/lọc phím; chuyển dấu chạy ở KeyRelease
        # sau khi ký tự đã vào ô, phím tắt số nhường ô nhập.
        self.assertNotIn("validatecommand", UI_SOURCE)
        self.assertIn('super().bind("<KeyRelease>"', UI_SOURCE)
        self.assertIn("convert_vietnamese_typing(text, cursor)",
                      UI_SOURCE)
        self.assertIn("is_text_input_class(", UI_SOURCE)


if __name__ == "__main__":
    unittest.main()
