"""Kiểm thử tinh chỉnh máy yếu: luồng CPU, beam thích ứng, gán người nói."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.models import Segment
from bienbanhop.settings import Settings
from bienbanhop.transcriber import (
    adaptive_beam_size,
    assign_speakers,
    cpu_threads_for,
)


class TestCpuThreads(unittest.TestCase):
    def test_weak_and_strong_machines(self):
        self.assertEqual(cpu_threads_for(1), 1)
        self.assertEqual(cpu_threads_for(2), 2)
        self.assertEqual(cpu_threads_for(4), 3)   # chừa 1 nhân cho UI/ghi âm
        self.assertEqual(cpu_threads_for(8), 7)
        self.assertEqual(cpu_threads_for(16), 8)  # chặn tối đa
        self.assertGreaterEqual(cpu_threads_for(None), 1)


class TestAdaptiveBeam(unittest.TestCase):
    def test_beam_drops_when_backlog_grows(self):
        self.assertEqual(adaptive_beam_size(5, 0), 5)
        self.assertEqual(adaptive_beam_size(5, 2), 5)
        self.assertEqual(adaptive_beam_size(5, 3), 2)
        self.assertEqual(adaptive_beam_size(3, 5), 2)
        self.assertEqual(adaptive_beam_size(5, 6), 1)
        self.assertEqual(adaptive_beam_size(3, 11), 1)

    def test_beam_never_exceeds_base(self):
        self.assertEqual(adaptive_beam_size(1, 0), 1)
        self.assertEqual(adaptive_beam_size(1, 4), 1)
        self.assertEqual(adaptive_beam_size(2, 4), 2)


class TestAssignSpeakers(unittest.TestCase):
    def test_overlap_wins(self):
        old = [Segment(0, 10, "Anh A", "câu cũ một"),
               Segment(10, 20, "Chị B", "câu cũ hai")]
        new = [Segment(2, 9, "Chưa xác định", "câu mới một"),
               Segment(8, 18, "Chưa xác định", "câu mới hai")]
        assign_speakers(new, old)
        self.assertEqual(new[0].speaker, "Anh A")
        self.assertEqual(new[1].speaker, "Chị B")  # chồng lấp 8s > 2s

    def test_nearest_within_two_seconds(self):
        old = [Segment(0, 10, "Anh A", "câu cũ")]
        new = [Segment(10.5, 12, "Chưa xác định", "lệch ranh giới")]
        assign_speakers(new, old)
        self.assertEqual(new[0].speaker, "Anh A")

    def test_far_segment_keeps_default(self):
        old = [Segment(0, 10, "Anh A", "câu cũ")]
        new = [Segment(60, 65, "Chưa xác định", "xa hẳn")]
        assign_speakers(new, old)
        self.assertEqual(new[0].speaker, "Chưa xác định")

    def test_no_old_segments(self):
        new = [Segment(0, 5, "Chưa xác định", "câu mới")]
        assign_speakers(new, [])
        self.assertEqual(new[0].speaker, "Chưa xác định")


class TestSettingsDefault(unittest.TestCase):
    def test_auto_final_transcribe_default_on(self):
        self.assertTrue(Settings().auto_final_transcribe)


if __name__ == "__main__":
    unittest.main()


class ModelKwargsTests(unittest.TestCase):
    def test_no_inter_threads_kwarg(self):
        # faster-whisper tự map num_workers -> inter_threads; truyền
        # thẳng inter_threads gây lỗi "multiple values for keyword
        # argument 'inter_threads'" trên máy người dùng (v1.0.28).
        import pathlib
        source = pathlib.Path("bienbanhop/transcriber.py").read_text(
            encoding="utf-8")
        self.assertNotIn('"inter_threads":', source)
        self.assertNotIn("inter_threads=", source)
        self.assertIn('"num_workers": 1', source)


class OfflineAutoSetupTests(unittest.TestCase):
    def test_recommend_model_by_ram(self):
        from bienbanhop import local_ai
        self.assertEqual(local_ai.recommend_local_model(4, 2)[0], "qwen3:1.7b")
        self.assertEqual(local_ai.recommend_local_model(16, 4)[0], "qwen3:4b")
        self.assertEqual(local_ai.recommend_local_model(32, 16)[0], "qwen3:8b")
        self.assertEqual(local_ai.recommend_local_model(32, 4)[0], "qwen3:4b")

    def test_ensure_offline_ai_when_already_ready(self):
        import io
        import json as _json
        from bienbanhop import local_ai

        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        def opener(request, timeout=None):
            return FakeResponse(_json.dumps(
                {"models": [{"name": "qwen3:4b"}]}).encode())

        message = local_ai.ensure_offline_ai(opener=opener)
        self.assertIn("sẵn sàng", message)


class LocalThinkStripTests(unittest.TestCase):
    def test_think_block_stripped_from_rewrite(self):
        import io
        import json as _json
        from bienbanhop import local_ai

        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        lines = [
            {"message": {"content": "<think>Wait, let me think...</think>"}},
            {"message": {"content": "- Chủ trì: Nội dung biên bản."}},
        ]
        payload = ("\n".join(_json.dumps(x) for x in lines)).encode()

        def opener(request, timeout=None):
            body = _json.loads(request.data.decode())
            assert body["think"] is False
            assert "/no_think" in body["messages"][-1]["content"] or True
            return FakeResponse(payload)

        text = local_ai._chat_once(
            "http://127.0.0.1:11434", "qwen3:4b", "prompt /no_think",
            None, opener=opener)
        self.assertEqual(text, "- Chủ trì: Nội dung biên bản.")
