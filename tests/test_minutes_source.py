"""Kiểm thử cấu trúc biên bản (tóm tắt, ý kiến theo người) và nguồn API."""
import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop import online_ai, settings as settings_mod
from bienbanhop.minutes import (
    build_chunk_prompt,
    build_discussion_prompt,
    render_minutes_text,
    speaker_opinions,
    split_rewrite_output,
)
from bienbanhop.models import Meeting, Segment
from bienbanhop.settings import DEFAULT_PROXY_URL, Settings

TIMESTAMP_RE = re.compile(r"\[\d{1,2}:\d{2}(?::\d{2})?\]")


def long_meeting() -> Meeting:
    meeting = Meeting(
        title="Đánh giá trang trại chăn nuôi",
        template="co_quan_doanh_nghiep",
        chair="Nguyễn Văn A",
        secretary="Trần Thị B",
        participants=["Người nói 1", "Người nói 6"],
        duration_sec=240,
    )
    meeting.segments = [
        Segment(12, 30, "Người nói 1",
                "Ừ thì dựa trên các quan bản pháp luật hiện hành, quan bản "
                "mới nhất nghị định 32-2026, nghị định chính phủ có hiệu "
                "lực từ 21 tháng 1 năm 2026, hướng dẫn đánh giá điều kiện "
                "trang nuôi đối với nhanh chạy quy mô lớn từ 300 năng bị "
                "vật nuôi trở lên, bao gồm các nội dung chi tiết sau, "
                "nguyên tắc và phương pháp đánh giá"),
        Segment(40, 60, "Người nói 1",
                "Việc đánh giá dựa trên mẫu số 3, điều kiện trang nuôi, "
                "hướng dẫn đánh giá điều kiện thực tế, bản hành kèm theo "
                "quy định 32-2026, nghị định chính phủ, hoặc nghị định số "
                "13-2020, nghị định chính phủ"),
        Segment(70, 90, "Người nói 1",
                "Kiểm tra hiện trường, xem xét hồ sơ, phỏng vấn thực tế "
                "chủ trại, ghi nhận, kết quả đánh giá chuỗi chỉ tiêu là "
                "đạt hoặc không đạt, để được cấp hoặc ghi trì, giới chứng "
                "nhận, cơ sở phải đạt 100% các chỉ tiêu"),
        Segment(100, 120, "Người nói 1",
                "Kiểm tra hiện trường, xem xét hồ sơ, phỏng vấn thực tế "
                "chủ trại, ghi nhận kết quả đánh giá chuỗi chỉ tiêu là "
                "đạt hoặc không đạt để được cấp giấy chứng nhận"),
        Segment(130, 150, "Người nói 6",
                "Chạy mũ chỉ riêng biệt cho tương lai vật nuôi theo lố "
                "tuổi, ngục đích, tầm bảo an toàn sinh học, hệ thống cung "
                "cấp thức ăn, nước uống và tầm bảo sạch sẽ, phù hợp, có "
                "trang thiết bị, phục vụ vệ sinh sát chồng"),
    ]
    return meeting


class TestMinutesStructure(unittest.TestCase):
    def test_no_timestamps_and_speaker_grouping(self):
        text = render_minutes_text(long_meeting(), "CHI CỤC CHĂN NUÔI")
        self.assertIsNone(TIMESTAMP_RE.search(text))
        self.assertIn("1. Tóm tắt nội dung chính:", text)
        self.assertIn("2. Ý kiến phát biểu:", text)
        opinions_section = text.split("2. Ý kiến phát biểu:")[1]
        # Mỗi người chỉ một mục, dù phát biểu nhiều lượt.
        self.assertEqual(opinions_section.count("- Người nói 1:"), 1)
        self.assertEqual(opinions_section.count("- Người nói 6:"), 1)
        # Không kết luận/phân công thật sự nêu thì ghi chưa ghi nhận.
        self.assertIn(
            "1. Các nội dung đã thống nhất/quyết định: (chưa ghi nhận)",
            text)
        self.assertIn("2. Phân công thực hiện: (chưa ghi nhận)", text)

    def test_summary_is_condensed_not_verbatim_dump(self):
        meeting = long_meeting()
        text = render_minutes_text(meeting, "CHI CỤC CHĂN NUÔI")
        discussion = text.split("DIỄN BIẾN CUỘC HỌP")[1].split(
            "KẾT LUẬN")[0]
        bullets = [line for line in discussion.splitlines()
                   if line.startswith("- ")]
        # Tóm tắt tối đa 3 ý + ý kiến 2 người, không đổ mọi câu chép lời.
        self.assertLessEqual(len(bullets), 5)
        transcript_chars = sum(len(s.text) for s in meeting.segments)
        self.assertLess(sum(len(b) for b in bullets), transcript_chars)

    def test_speaker_opinions_dedupe_and_cap(self):
        opinions = speaker_opinions(long_meeting())
        self.assertEqual([name for name, _ in opinions],
                         ["Người nói 1", "Người nói 6"])
        for _name, sentences in opinions:
            self.assertLessEqual(len(sentences), 2)
            self.assertLessEqual(sum(len(s) for s in sentences), 900)

    def test_decision_and_action_only_when_stated(self):
        meeting = long_meeting()
        meeting.segments.append(Segment(
            160, 180, "Người nói 1",
            "Cuộc họp thống nhất triển khai đánh giá từ tuần sau, giao "
            "cho Người nói 6 thực hiện báo cáo trước ngày 30/12"))
        text = render_minutes_text(meeting, "CHI CỤC CHĂN NUÔI")
        self.assertIn("Cuộc họp thống nhất triển khai", text)
        self.assertIn("Người thực hiện: Người nói 6", text)
        self.assertIn("30/12", text)


class TestRewritePromptAndParsing(unittest.TestCase):
    def test_prompt_requires_summary_structure(self):
        meeting = long_meeting()
        prompt = build_discussion_prompt(meeting, "Người nói 1: nội dung")
        self.assertIn("TÓM TẮT, không chép nguyên văn", prompt)
        self.assertIn("1. Tóm tắt nội dung chính", prompt)
        self.assertIn("2. Ý kiến phát biểu", prompt)
        self.assertIn("gộp mọi lượt phát biểu của cùng một người", prompt)
        self.assertIn("(chưa ghi nhận)", prompt)
        self.assertIn("Không ghi mốc thời gian", prompt)
        chunk_prompt = build_chunk_prompt(meeting, "nội dung", 1, 3)
        self.assertIn("KHÔNG chép nguyên văn", chunk_prompt)
        self.assertIn("Ý KIẾN THEO NGƯỜI", chunk_prompt)

    def test_split_rewrite_output_strips_timestamps(self):
        discussion, conclusion = split_rewrite_output(
            "===DIEN_BIEN===\n1. Tóm tắt nội dung chính:\n"
            "- [00:12] Ý chính một.\n"
            "2. Ý kiến phát biểu:\n- Người nói 1: Ý kiến đã tóm tắt.\n"
            "===KET_LUAN===\n"
            "1. Các nội dung đã thống nhất/quyết định: (chưa ghi nhận)\n"
            "2. Phân công thực hiện: (chưa ghi nhận)")
        self.assertNotIn("[00:12]", discussion)
        self.assertIn("Ý kiến đã tóm tắt", discussion)
        self.assertIn("(chưa ghi nhận)", conclusion)
        # Thiếu dấu mốc: toàn bộ là diễn biến, kết luận để luật bóc tách.
        discussion, conclusion = split_rewrite_output("- A: Nội dung.")
        self.assertEqual(discussion, "- A: Nội dung.")
        self.assertEqual(conclusion, "")

    def test_rewrite_uses_ai_conclusion_block(self):
        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                body = json.dumps({"choices": [{"message": {"content": (
                    "===DIEN_BIEN===\n"
                    "1. Tóm tắt nội dung chính:\n"
                    "- Đánh giá điều kiện trang trại theo Nghị định "
                    "32-2026 từ 21/01/2026.\n"
                    "2. Ý kiến phát biểu:\n"
                    "- Người nói 1: Cơ sở phải đạt 100% chỉ tiêu mới "
                    "được cấp giấy chứng nhận.\n"
                    "===KET_LUAN===\n"
                    "1. Các nội dung đã thống nhất/quyết định: "
                    "(chưa ghi nhận)\n"
                    "2. Phân công thực hiện: (chưa ghi nhận)")}}]})
                return body.encode()

        with tempfile.TemporaryDirectory() as tmp:
            old_home = online_ai.APP_HOME
            online_ai.APP_HOME = tmp
            try:
                text = online_ai.rewrite_minutes_groq(
                    long_meeting(), "CHI CỤC CHĂN NUÔI",
                    api_key="ma-chung",
                    opener=lambda request, timeout=None: FakeResponse(),
                    base_url="https://proxy.example/v1")
            finally:
                online_ai.APP_HOME = old_home
        self.assertIn("Đánh giá điều kiện trang trại", text)
        self.assertIn("- Người nói 1: Cơ sở phải đạt 100%", text)
        self.assertIsNone(TIMESTAMP_RE.search(text))
        # Kết luận của AI dùng một lần, không nhân đôi mục kết luận.
        self.assertEqual(
            text.count("Các nội dung đã thống nhất/quyết định"), 1)


class TestOnlineSourceSwitching(unittest.TestCase):
    def test_switching_keeps_both_sources(self):
        settings = Settings(proxy_token="ma-chung",
                            groq_api_key="gsk_ca_nhan")
        self.assertEqual(online_ai.online_source_of(settings), "cloudflare")
        key, base_url, using_proxy = online_ai.resolve_endpoint(settings)
        self.assertTrue(using_proxy)
        self.assertEqual(key, "ma-chung")
        self.assertEqual(base_url, DEFAULT_PROXY_URL + "/v1")

        settings.online_source = "groq"
        key, base_url, using_proxy = online_ai.resolve_endpoint(settings)
        self.assertFalse(using_proxy)
        self.assertEqual((key, base_url),
                         ("gsk_ca_nhan", online_ai.GROQ_BASE))
        # Thông tin nguồn Cloudflare còn nguyên để chuyển lại.
        self.assertEqual(settings.proxy_url, DEFAULT_PROXY_URL)
        self.assertEqual(settings.proxy_token, "ma-chung")

        settings.online_source = "cloudflare"
        key, _base_url, using_proxy = online_ai.resolve_endpoint(settings)
        self.assertTrue(using_proxy)
        self.assertEqual(key, "ma-chung")
        self.assertEqual(settings.groq_api_key, "gsk_ca_nhan")

    def test_source_persists_and_old_settings_migrate(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_home = settings_mod.APP_HOME
            settings_mod.APP_HOME = tmp
            try:
                settings = Settings(online_source="groq",
                                    groq_api_key="gsk_ca_nhan",
                                    proxy_token="ma-chung")
                settings_mod.save_settings(settings)
                loaded = settings_mod.load_settings()
                self.assertEqual(loaded.online_source, "groq")
                self.assertTrue(loaded.use_personal_api)
                self.assertEqual(loaded.groq_api_key, "gsk_ca_nhan")
                self.assertEqual(loaded.proxy_url, DEFAULT_PROXY_URL)
                self.assertEqual(loaded.proxy_token, "ma-chung")

                # File cũ: chưa có online_source, đã đăng ký khóa cá nhân
                # và địa chỉ máy chủ chung từng bị xóa -> suy ra Groq,
                # đồng thời điền lại địa chỉ chung để chuyển về được.
                with open(settings_mod.settings_path(), "w",
                          encoding="utf-8") as handle:
                    json.dump({
                        "use_personal_api": True,
                        "groq_api_key": "gsk_cu",
                        "proxy_url": "",
                        "proxy_token": "",
                    }, handle)
                migrated = settings_mod.load_settings()
                self.assertEqual(migrated.online_source, "groq")
                self.assertEqual(migrated.proxy_url, DEFAULT_PROXY_URL)
                key, base_url, using_proxy = online_ai.resolve_endpoint(
                    migrated)
                self.assertEqual((key, using_proxy), ("gsk_cu", False))
            finally:
                settings_mod.APP_HOME = old_home

    def test_invalid_source_falls_back(self):
        settings = Settings()
        settings.online_source = "linh-tinh"
        settings.use_personal_api = False
        self.assertEqual(online_ai.online_source_of(settings), "cloudflare")
        settings.use_personal_api = True
        self.assertEqual(online_ai.online_source_of(settings), "groq")


if __name__ == "__main__":
    unittest.main()
