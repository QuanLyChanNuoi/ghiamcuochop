"""Cài đặt 5 mục, viết lại tăng dần, chốt họp xuất Word, Gemini Live."""
import json
import os
import pathlib
import tempfile
import time
import unittest
import zipfile

import numpy as np

from bienbanhop import finalize, gemini_live
from bienbanhop.minutes import build_incremental_prompt
from bienbanhop.models import Meeting, Segment
from bienbanhop.settings import Settings

UI_SOURCE = pathlib.Path("bienbanhop/ui.py").read_text(encoding="utf-8")


def _meeting():
    meeting = Meeting(title="Họp tổng đàn quý IV")
    meeting.segments = [
        Segment(start=0, end=5, speaker="Người nói 1",
                text="Tổng đàn heo đạt 1.350.277 con."),
        Segment(start=6, end=11, speaker="Người nói 2",
                text="Thống nhất báo cáo trước ngày 30."),
    ]
    meeting.ended_at = meeting.created_at
    return meeting


class SettingsRedesignTest(unittest.TestCase):
    def test_five_numbered_sections_and_advanced(self):
        for title in ("1. Nguồn chép lời online",
                      "2. Chép lời offline",
                      "3. Biên bản tự động",
                      "4. Âm thanh / micro",
                      "5. Khác",
                      "Nâng cao (ít khi cần chỉnh)"):
            # Tiêu đề mục dựng từ f"{number}. {title}" nên kiểm tra
            # phần chữ sau số thứ tự.
            self.assertIn(title.split(". ", 1)[-1], UI_SOURCE)
        self.assertIn("Kiểm tra kết nối online", UI_SOURCE)
        self.assertIn("Tự xuất Word khi kết thúc cuộc họp", UI_SOURCE)

    def test_no_setting_lost_in_save(self):
        # Mọi trường Settings (trừ định danh máy/cờ tương thích) đều
        # được gán trong hàm save() của Cài đặt mới.
        settings_body = UI_SOURCE.split("def open_settings", 1)[1]
        save_body = settings_body.split("def save() -> None:", 1)[1]
        save_body = save_body.split("buttons = ctk.CTkFrame", 1)[0]
        for name in Settings.__dataclass_fields__:
            if name in ("client_id", "gemini_model_resolved"):
                continue
            self.assertIn(f"settings.{name} =", save_body, name)

    def test_new_defaults_on(self):
        settings = Settings()
        self.assertTrue(settings.auto_export_word)
        self.assertTrue(settings.auto_rewrite_minutes)
        self.assertEqual(settings.export_folder, "")


class IncrementalRewriteTest(unittest.TestCase):
    def test_prompt_only_current_minutes_and_new_segments(self):
        meeting = _meeting()
        prompt = build_incremental_prompt(
            meeting, "BIÊN BẢN HIỆN TẠI: đàn heo ổn định.",
            "Người nói 2: Thống nhất báo cáo trước ngày 30.")
        self.assertIn("BIÊN BẢN HIỆN TẠI", prompt)
        self.assertIn("Thống nhất báo cáo trước ngày 30", prompt)
        # Câu cũ không bị gửi lại trong lượt tăng dần.
        self.assertNotIn("1.350.277", prompt)


class FinalizeExportTest(unittest.TestCase):
    def _docx_text(self, path):
        with zipfile.ZipFile(path) as archive:
            return archive.read("word/document.xml").decode("utf-8")

    def test_stop_exports_docx_with_ai_minutes(self):
        with tempfile.TemporaryDirectory() as folder:
            result = finalize.finalize_and_export(
                _meeting(), "CHI CỤC CHĂN NUÔI VÀ THÚ Y TP.HCM",
                "TP. Hồ Chí Minh", folder=folder,
                rewrite_fn=lambda: "BIÊN BẢN AI ĐÃ CHỐT")
            self.assertTrue(result.used_ai)
            self.assertTrue(os.path.exists(result.path))
            self.assertTrue(result.path.endswith(".docx"))
            self.assertIn("BIÊN BẢN AI ĐÃ CHỐT",
                          self._docx_text(result.path))

    def test_ai_failure_still_exports_rule_minutes(self):
        def boom():
            raise RuntimeError("mất mạng")

        with tempfile.TemporaryDirectory() as folder:
            result = finalize.finalize_and_export(
                _meeting(), "CHI CỤC", "TP. Hồ Chí Minh",
                folder=folder, rewrite_fn=boom)
            self.assertFalse(result.used_ai)
            self.assertIn("mất mạng", result.note)
            self.assertTrue(os.path.exists(result.path))
            self.assertIn("1.350.277", self._docx_text(result.path))

    def test_slow_ai_does_not_block_export(self):
        def slow():
            time.sleep(5)
            return "quá chậm"

        with tempfile.TemporaryDirectory() as folder:
            started = time.monotonic()
            result = finalize.finalize_and_export(
                _meeting(), "CHI CỤC", "TP. Hồ Chí Minh",
                folder=folder, rewrite_fn=slow, timeout=0.2)
            self.assertLess(time.monotonic() - started, 2)
            self.assertFalse(result.used_ai)
            self.assertTrue(os.path.exists(result.path))

    def test_default_folder_is_documents_bienbanhop(self):
        folder = finalize.default_export_folder()
        self.assertTrue(folder.endswith(
            os.path.join("Documents", "BienBanHop")))


class GeminiLiveParsingTest(unittest.TestCase):
    def test_snake_case_and_model_turn_shapes(self):
        events = gemini_live.parse_server_message(
            {"server_content": {
                "input_transcription": {"text": "xin chào",
                                        "finished": True},
                "turn_complete": True}})
        self.assertIn(("final", "xin chào"), events)
        self.assertIn(("turn_complete", None), events)
        events = gemini_live.parse_server_message(
            {"serverContent": {"modelTurn": {
                "parts": [{"text": "ý kiến phát biểu"}]}}})
        self.assertEqual(events, [("partial", "ý kiến phát biểu")])
        events = gemini_live.parse_server_message(
            {"server_content": {"output_transcription":
                                {"text": "nội dung"}}})
        self.assertEqual(events, [("partial", "nội dung")])

    def test_no_text_watchdog_falls_back(self):
        reasons = []
        streamer = gemini_live.GeminiLiveStreamer(
            "fake", on_partial=lambda *a: None,
            on_final=lambda *a: None, on_status=lambda *a: None,
            on_fallback=reasons.append, clock=lambda: 0.0)
        # 2 giây tiếng nói rõ, mốc bắt đầu lùi quá hạn chờ.
        streamer.feed(np.full(16000 * 2, 0.3, dtype=np.float32))
        streamer._first_speech_at = (
            time.monotonic() - gemini_live.NO_TEXT_TIMEOUT_SEC - 1)
        self.assertTrue(streamer._check_no_text_watchdog())
        self.assertEqual(len(reasons), 1)
        self.assertIn("không trả chữ", reasons[0])
        # Đã có chữ thì watchdog không kích hoạt.
        streamer2 = gemini_live.GeminiLiveStreamer(
            "fake", on_partial=lambda *a: None,
            on_final=lambda *a: None, on_status=lambda *a: None,
            on_fallback=reasons.append, clock=lambda: 0.0)
        streamer2.feed(np.full(16000 * 2, 0.3, dtype=np.float32))
        streamer2._append_partial("đã có chữ")
        streamer2._first_speech_at = time.monotonic() - 60
        self.assertFalse(streamer2._check_no_text_watchdog())


if __name__ == "__main__":
    unittest.main()
