"""Kiểm thử phần lõi (không cần micro, mô hình Whisper hay giao diện)."""
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.audio import UtteranceSegmenter, prepare_audio
from bienbanhop.exporter import (
    export_actions_csv,
    export_docx,
    export_json,
    export_srt,
    safe_filename,
)
from bienbanhop.minutes import (
    build_live_minutes,
    classify,
    extract_assignee,
    extract_deadline,
    render_minutes_text,
)
from bienbanhop.models import Meeting, Segment, format_clock
from bienbanhop.storage import MeetingStore
from bienbanhop.transcriber import clean_transcript
from bienbanhop.updater import parse_version


def sample_meeting() -> Meeting:
    meeting = Meeting(
        title="Họp giao ban chăn nuôi",
        template="giao_ban",
        location="Phòng họp Chi cục",
        chair="Nguyễn Văn A - Chi cục trưởng",
        secretary="Trần Thị B",
        participants=["Nguyễn Văn A", "Trần Thị B", "Lê Văn C"],
        agenda=["Báo cáo tổng đàn", "Công tác phòng chống dịch"],
        duration_sec=1800,
    )
    meeting.segments = [
        Segment(0, 8, "Nguyễn Văn A",
                "Cuộc họp thống nhất triển khai rà soát tổng đàn toàn thành phố"),
        Segment(10, 20, "Trần Thị B",
                "Giao cho Lê Văn C thực hiện báo cáo tổng đàn trước ngày 20/12"),
        Segment(22, 30, "Lê Văn C",
                "Hiện còn khó khăn do thiếu nhân lực tại các trạm khu vực"),
        Segment(32, 40, "Nguyễn Văn A",
                "Đề nghị các trạm báo cáo số liệu trong vòng 3 ngày"),
    ]
    return meeting


class TestMinutesEngine(unittest.TestCase):
    def test_classify(self):
        self.assertIn("decision", classify("Cuộc họp thống nhất phương án này"))
        self.assertIn("action", classify("Giao cho phòng kỹ thuật thực hiện"))
        self.assertIn("issue", classify("Còn nhiều khó khăn, vướng mắc"))
        self.assertIn("question", classify("Đề nghị làm rõ số liệu này"))

    def test_deadline_and_assignee(self):
        text = "Giao cho Lê Văn C thực hiện báo cáo trước ngày 20/12"
        self.assertEqual(extract_assignee(text, ["Lê Văn C"]), "Lê Văn C")
        self.assertIn("20/12", extract_deadline(text))
        self.assertIn("3 ngày", extract_deadline("báo cáo trong vòng 3 ngày"))
        self.assertIn("cuối tháng", extract_deadline("hoàn thành trước cuối tháng"))

    def test_live_minutes(self):
        live = build_live_minutes(sample_meeting())
        self.assertEqual(len(live.decisions), 1)
        self.assertGreaterEqual(len(live.actions), 2)
        self.assertEqual(live.actions[0].assignee, "Lê Văn C")
        self.assertTrue(live.issues)

    def test_render_minutes(self):
        text = render_minutes_text(sample_meeting(), "CHI CỤC CHĂN NUÔI")
        self.assertIn("BIÊN BẢN HỌP GIAO BAN", text)
        self.assertIn("KẾT LUẬN VÀ PHÂN CÔNG", text)
        self.assertIn("Lê Văn C", text)
        self.assertIn("THƯ KÝ", text)


class TestAudioSegmenter(unittest.TestCase):
    def test_cuts_utterance_on_silence(self):
        segmenter = UtteranceSegmenter(silence_sec=0.6)
        sr = 16000
        speech = (0.2 * np.sin(2 * np.pi * 220 * np.arange(sr) / sr)).astype(
            np.float32)
        silence = np.zeros(sr, dtype=np.float32)
        utterances = []
        utterances += segmenter.feed(speech)
        utterances += segmenter.feed(silence)
        self.assertEqual(len(utterances), 1)
        self.assertLess(utterances[0].start, 0.5)
        self.assertGreater(utterances[0].end, 0.8)

    def test_flush_and_prepare(self):
        segmenter = UtteranceSegmenter()
        sr = 16000
        speech = (0.05 * np.ones(sr, dtype=np.float32))
        segmenter.feed(speech)
        utterance = segmenter.flush()
        self.assertIsNotNone(utterance)
        prepared = prepare_audio(np.array([0.01, -0.01, 0.02], dtype=np.float32))
        self.assertLessEqual(float(np.max(np.abs(prepared))), 1.0)

    def test_silence_produces_nothing(self):
        segmenter = UtteranceSegmenter()
        self.assertEqual(segmenter.feed(np.zeros(16000, dtype=np.float32)), [])
        self.assertIsNone(segmenter.flush())


class TestStorageAndExport(unittest.TestCase):
    def test_storage_roundtrip_and_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = MeetingStore(os.path.join(tmp, "test.db"))
            meeting = sample_meeting()
            store.save_meeting(meeting)
            for segment in meeting.segments:
                store.save_segment(meeting.id, segment, int(segment.start * 100))
            loaded = store.load_meeting(meeting.id)
            self.assertIsNotNone(loaded)
            self.assertEqual(len(loaded.segments), 4)
            self.assertEqual(loaded.participants[0], "Nguyễn Văn A")
            self.assertEqual(len(store.list_meetings("tổng đàn")), 1)
            store.set_action_done(meeting.id, "k", True)
            self.assertTrue(store.action_done_map(meeting.id)["k"])
            store.delete_meeting(meeting.id)
            self.assertIsNone(store.load_meeting(meeting.id))

    def test_exports(self):
        meeting = sample_meeting()
        with tempfile.TemporaryDirectory() as tmp:
            srt = export_srt(meeting, os.path.join(tmp, "a.srt"))
            with open(srt, encoding="utf-8") as handle:
                self.assertIn("-->", handle.read())
            js = export_json(meeting, os.path.join(tmp, "a.json"))
            with open(js, encoding="utf-8") as handle:
                self.assertIn("decisions", handle.read())
            csv_path = export_actions_csv(meeting, os.path.join(tmp, "a.csv"))
            with open(csv_path, encoding="utf-8-sig") as handle:
                self.assertIn("Lê Văn C", handle.read())

    def test_export_docx(self):
        try:
            import docx  # noqa: F401
        except ImportError:
            self.skipTest("python-docx chưa được cài")
        meeting = sample_meeting()
        with tempfile.TemporaryDirectory() as tmp:
            path = export_docx(
                meeting, os.path.join(tmp, "bien-ban.docx"),
                "CHI CỤC CHĂN NUÔI VÀ THÚ Y TP.HCM", "TP. Hồ Chí Minh")
            self.assertGreater(os.path.getsize(path), 5000)
            from docx import Document

            document = Document(path)
            full_text = "\n".join(p.text for p in document.paragraphs)
            self.assertIn("BIÊN BẢN HỌP GIAO BAN", full_text)
            self.assertIn("KẾT LUẬN VÀ PHÂN CÔNG", full_text)
            # Bảng phân công + bảng chữ ký + bảng đầu văn bản.
            self.assertGreaterEqual(len(document.tables), 3)

    def test_safe_filename(self):
        self.assertEqual(safe_filename('Họp: A/B "C"'), "Họp- A-B -C")
        self.assertEqual(safe_filename(""), "bien-ban-hop")


class TestMisc(unittest.TestCase):
    def test_format_clock(self):
        self.assertEqual(format_clock(65), "01:05")
        self.assertEqual(format_clock(3661), "01:01:01")

    def test_clean_transcript_filters_hallucination(self):
        self.assertEqual(
            clean_transcript("Cảm ơn các bạn đã theo dõi video"), "")
        self.assertEqual(
            clean_transcript("  Tổng   đàn heo tăng  "), "Tổng đàn heo tăng")

    def test_icon_art(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("Pillow chưa được cài")
        from bienbanhop.icon_art import draw_icon, save_icon_files

        image = draw_icon(256)
        self.assertEqual(image.size, (256, 256))
        with tempfile.TemporaryDirectory() as tmp:
            ico, png = save_icon_files(tmp)
            self.assertGreater(os.path.getsize(ico), 1000)
            self.assertGreater(os.path.getsize(png), 1000)

    def test_parse_version(self):
        self.assertEqual(parse_version("v1.0.26"), (1, 0, 26))
        self.assertIsNone(parse_version("ban-moi"))


if __name__ == "__main__":
    unittest.main()


class _FakeResponse:
    def __init__(self, lines):
        self._lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return b"".join(self._lines)

    def __iter__(self):
        return iter(self._lines)


class TestChunkTranscript(unittest.TestCase):
    def test_chunk_transcript_keeps_speakers_and_splits(self):
        from bienbanhop.minutes import chunk_transcript

        meeting = sample_meeting()
        meeting.segments = [
            Segment(i * 10, i * 10 + 8, f"Người {i % 2}",
                    " ".join(["từ"] * 120))
            for i in range(10)
        ]
        chunks = chunk_transcript(meeting, max_words=400)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertIn("Người 0:", chunks[0])


class TestOnlineAI(unittest.TestCase):
    def setUp(self):
        import tempfile as _tf

        from bienbanhop import online_ai

        self._tmp = _tf.TemporaryDirectory()
        self._old_home = online_ai.APP_HOME
        online_ai.APP_HOME = self._tmp.name

    def tearDown(self):
        from bienbanhop import online_ai

        online_ai.APP_HOME = self._old_home
        self._tmp.cleanup()

    def test_transcribe_groq_and_quota(self):
        import json as _json

        import numpy as _np

        from bienbanhop import online_ai

        def fake_opener(request, timeout=None):
            self.assertIn("/audio/transcriptions", request.full_url)
            body = _json.dumps({"segments": [
                {"start": 0.0, "end": 2.0, "text": " Tổng đàn tăng.",
                 "avg_logprob": -0.2},
            ]}).encode()
            return _FakeResponse([body])

        audio = _np.zeros(16000 * 3, dtype=_np.float32)
        segments = online_ai.transcribe_groq(
            audio, "gsk_test", opener=fake_opener)
        self.assertEqual(segments[0]["text"], "Tổng đàn tăng.")
        self.assertIn("1/600", online_ai.usage_summary())

    def test_chat_groq_strips_think(self):
        import json as _json

        from bienbanhop import online_ai

        def fake_opener(request, timeout=None):
            body = _json.dumps({"choices": [{"message": {
                "content": "<think>nghĩ</think>- A: Nội dung."}}]}).encode()
            return _FakeResponse([body])

        text = online_ai.chat_groq("prompt", "gsk_test", opener=fake_opener)
        self.assertEqual(text, "- A: Nội dung.")

    def test_shared_busy_409_and_client_header(self):
        import io as _io
        import urllib.error as _err

        import numpy as _np

        from bienbanhop import online_ai

        seen = {}

        def busy_opener(request, timeout=None):
            seen["client"] = request.get_header("X-client-id")
            raise _err.HTTPError(
                request.full_url, 409, "Conflict", None,
                _io.BytesIO(b'{"error":{"message":"shared_busy"}}'))

        audio = _np.zeros(16000 * 3, dtype=_np.float32)
        with self.assertRaises(online_ai.OnlineAIError) as ctx:
            online_ai.transcribe_groq(
                audio, "token", opener=busy_opener,
                base_url="https://proxy.example/v1", client_id="may-2")
        self.assertEqual(ctx.exception.status, 409)
        self.assertTrue(ctx.exception.shared_busy)
        self.assertIn("đang có người khác sử dụng", str(ctx.exception))
        self.assertEqual(seen["client"], "may-2")

    def test_personal_key_precedence_and_defaults(self):
        from bienbanhop import online_ai
        from bienbanhop.settings import DEFAULT_PROXY_URL, Settings

        settings = Settings()
        self.assertEqual(settings.proxy_url, DEFAULT_PROXY_URL)
        self.assertTrue(settings.client_id)
        self.assertEqual(settings.online_source, "cloudflare")
        settings.proxy_token = "ma-chung"
        key, base_url, using_proxy = online_ai.resolve_endpoint(settings)
        self.assertTrue(using_proxy)
        self.assertEqual(key, "ma-chung")
        # Chuyển nguồn sang Groq: gọi thẳng Groq bằng khóa cá nhân,
        # địa chỉ/mã máy chủ chung vẫn giữ để chuyển lại.
        settings.groq_api_key = "gsk_ca_nhan"
        settings.online_source = "groq"
        key, base_url, using_proxy = online_ai.resolve_endpoint(settings)
        self.assertFalse(using_proxy)
        self.assertEqual(key, "gsk_ca_nhan")
        self.assertEqual(base_url, online_ai.GROQ_BASE)
        self.assertEqual(settings.proxy_url, DEFAULT_PROXY_URL)
        self.assertEqual(settings.proxy_token, "ma-chung")
        # Chuyển lại Cloudflare: dùng ngay máy chủ chung như cũ.
        settings.online_source = "cloudflare"
        key, base_url, using_proxy = online_ai.resolve_endpoint(settings)
        self.assertTrue(using_proxy)
        self.assertEqual(key, "ma-chung")

    def test_map_time_and_online_fallback(self):
        import numpy as _np

        from bienbanhop import online_ai
        from bienbanhop.audio import Utterance
        from bienbanhop.transcriber import StreamingTranscriber

        mapping = [(0.0, 10.0, 100.0, "A"), (10.25, 10.0, 130.0, "B")]
        start, end, speaker = StreamingTranscriber._map_time(
            mapping, 12.0, 15.0)
        self.assertEqual(speaker, "B")
        self.assertAlmostEqual(start, 131.75)
        self.assertAlmostEqual(end, 134.75)

        # Online lỗi -> tự chép offline từng câu, không mất nội dung.
        emitted = []
        transcriber = StreamingTranscriber(
            models=None,
            on_segment=emitted.append,
            on_status=lambda _t: None,
            on_error=lambda _t: None,
            speaker_provider=lambda: "A",
        )
        transcriber.configure(
            "small", "cpu", 3, "",
            online_config={"enabled": True, "api_key": "gsk_x",
                           "mode": "auto", "stt_model": "whisper-large-v3-turbo"})
        from bienbanhop.models import Segment as _Seg
        transcriber._transcribe_local = lambda u, fast=False: [
            _Seg(u.start, u.end, u.speaker, "chép offline")]
        original = online_ai.transcribe_groq

        def boom(*args, **kwargs):
            raise online_ai.OnlineAIError("mất mạng")

        online_ai.transcribe_groq = boom
        try:
            import time as _time
            utterance = Utterance(
                0.0, 5.0, _np.zeros(16000 * 5, dtype=_np.float32), "A")
            transcriber.submit(utterance)
            deadline = _time.time() + 5
            while transcriber.pending and _time.time() < deadline:
                _time.sleep(0.02)
        finally:
            online_ai.transcribe_groq = original
        self.assertEqual([seg.text for seg in emitted], ["chép offline"])
        self.assertEqual(transcriber.pending, 0)
        self.assertGreater(transcriber._online_cooldown_until, 0)
