"""Thư viện cuộc họp: số thứ tự, tích chọn, xóa một/nhiều cùng lúc."""
import os
import unittest

from bienbanhop.library_selection import (
    delete_plan,
    prune_selection,
    toggle_selection,
)

UI_PATH = os.path.join(
    os.path.dirname(__file__), "..", "bienbanhop", "ui.py")


class LibrarySelectionTests(unittest.TestCase):
    def test_toggle_one_meeting_on_and_off(self):
        selected = toggle_selection(set(), "a", True)
        self.assertEqual(selected, {"a"})
        selected = toggle_selection(selected, "b", True)
        self.assertEqual(selected, {"a", "b"})
        selected = toggle_selection(selected, "a", False)
        self.assertEqual(selected, {"b"})

    def test_prune_drops_hidden_or_deleted_meetings(self):
        # Tìm kiếm lọc bớt danh sách: lựa chọn không còn nhìn thấy
        # phải tự rơi ra để nút xóa không đếm thừa.
        self.assertEqual(
            prune_selection({"a", "b", "c"}, ["b", "d"]), {"b"})
        self.assertEqual(prune_selection({"a"}, []), set())

    def test_delete_plan_keeps_visible_order(self):
        ids, current_deleted, next_id = delete_plan(
            {"c", "a"}, ["a", "b", "c", "d"], "b")
        self.assertEqual(ids, ["a", "c"])
        self.assertFalse(current_deleted)
        self.assertIsNone(next_id)

    def test_delete_plan_current_open_opens_next_remaining(self):
        ids, current_deleted, next_id = delete_plan(
            {"a", "b"}, ["a", "b", "c"], "a")
        self.assertEqual(ids, ["a", "b"])
        self.assertTrue(current_deleted)
        self.assertEqual(next_id, "c")

    def test_delete_plan_all_deleted_has_no_next(self):
        ids, current_deleted, next_id = delete_plan(
            {"a", "b"}, ["a", "b"], "b")
        self.assertEqual(ids, ["a", "b"])
        self.assertTrue(current_deleted)
        self.assertIsNone(next_id)

    def test_delete_plan_empty_selection(self):
        self.assertEqual(
            delete_plan(set(), ["a"], "a"), ([], False, None))


class LibraryUiWiringTests(unittest.TestCase):
    """Giao diện thư viện phải có đủ STT, ô tích và thanh công cụ."""

    @classmethod
    def setUpClass(cls):
        with open(UI_PATH, encoding="utf-8") as handle:
            cls.source = handle.read()

    def test_toolbar_labels_and_disabled_state(self):
        self.assertIn('text="Chọn tất cả"', self.source)
        self.assertIn('text="Bỏ chọn"', self.source)
        self.assertIn('text="Xóa đã chọn (0)"', self.source)
        self.assertIn('f"Xóa đã chọn ({count})"', self.source)
        self.assertIn(
            'state="normal" if count else "disabled"', self.source)

    def test_rows_have_number_checkbox_open_and_single_delete(self):
        self.assertIn('text=f"{row + 1}."', self.source)
        self.assertIn("ctk.CTkCheckBox(", self.source)
        self.assertIn("self.open_meeting(mid)", self.source)
        self.assertIn("self.delete_meeting(mid, title)", self.source)

    def test_bulk_delete_confirms_with_count(self):
        self.assertIn("def delete_selected_meetings", self.source)
        self.assertIn(
            'f"Xóa {len(ids)} cuộc họp đã chọn khỏi thư viện?\\n\\n"',
            self.source)
        self.assertIn(
            'self.set_status(f"Đã xóa {len(ids)} cuộc họp đã chọn")',
            self.source)


if __name__ == "__main__":
    unittest.main()
