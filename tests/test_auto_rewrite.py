"""Tự viết lại biên bản bằng AI: debounce, backoff, khóa sửa tay."""
import unittest

from bienbanhop.auto_rewrite import (
    MAX_AUTO_REWRITES,
    AutoRewriteState,
    required_interval,
    should_auto_rewrite,
)


def _check(state, **over):
    args = dict(now=1000.0, segment_count=5, word_count=200,
                recording=True, enabled=True, online_ready=True)
    args.update(over)
    return should_auto_rewrite(state, **args)


class TestAutoRewriteTrigger(unittest.TestCase):
    def test_first_run_needs_enough_new_segments(self):
        state = AutoRewriteState()
        self.assertFalse(_check(state, segment_count=2))
        self.assertTrue(_check(state, segment_count=3))

    def test_debounce_between_runs(self):
        state = AutoRewriteState()
        state.mark_started(1000.0, 5)
        state.mark_success()
        # 30 giây sau, thêm 3 câu: chưa đủ giãn cách 60 giây.
        self.assertFalse(_check(state, now=1030.0, segment_count=8))
        # Đủ 60 giây và đủ câu mới: chạy.
        self.assertTrue(_check(state, now=1061.0, segment_count=8))
        # Đủ thời gian nhưng chỉ 1 câu mới: không chạy.
        self.assertFalse(_check(state, now=1200.0, segment_count=6))

    def test_burst_allows_earlier(self):
        state = AutoRewriteState()
        state.mark_started(1000.0, 5)
        state.mark_success()
        self.assertTrue(_check(state, now=1046.0, segment_count=13))

    def test_long_meeting_waits_longer(self):
        self.assertEqual(required_interval(2000, 20), 180.0)
        state = AutoRewriteState()
        state.mark_started(1000.0, 50)
        state.mark_success()
        self.assertFalse(_check(state, now=1100.0, segment_count=70,
                                word_count=2000))
        self.assertTrue(_check(state, now=1181.0, segment_count=70,
                               word_count=2000))

    def test_gates(self):
        state = AutoRewriteState()
        self.assertFalse(_check(state, recording=False))
        self.assertFalse(_check(state, enabled=False))
        self.assertFalse(_check(state, online_ready=False))
        self.assertFalse(_check(state, quota_left=False))

    def test_manual_lock_blocks(self):
        state = AutoRewriteState(manual_lock=True)
        self.assertFalse(_check(state, segment_count=20))

    def test_running_blocks_overlap(self):
        state = AutoRewriteState()
        state.mark_started(1000.0, 5)
        self.assertFalse(_check(state, now=2000.0, segment_count=20))

    def test_failure_backoff_grows_and_caps(self):
        state = AutoRewriteState()
        self.assertEqual(state.mark_failure(1000.0), 60.0)
        self.assertFalse(_check(state, now=1030.0, segment_count=20))
        self.assertTrue(_check(state, now=1061.0, segment_count=20))
        self.assertEqual(state.mark_failure(1061.0), 120.0)
        state.mark_failure(2000.0)
        state.mark_failure(3000.0)
        self.assertEqual(state.mark_failure(4000.0), 300.0)  # trần 5 phút

    def test_success_clears_backoff(self):
        state = AutoRewriteState()
        state.mark_failure(1000.0)
        state.mark_success()
        self.assertEqual(state.failures, 0)
        self.assertTrue(_check(state, now=1001.0, segment_count=5))

    def test_run_cap_per_meeting(self):
        state = AutoRewriteState(runs=MAX_AUTO_REWRITES)
        self.assertFalse(_check(state, segment_count=100))

    def test_reset_clears_lock_and_counts(self):
        state = AutoRewriteState(manual_lock=True, runs=9, failures=3)
        state.reset(now=500.0)
        self.assertFalse(state.manual_lock)
        self.assertEqual(state.runs, 0)
        self.assertEqual(state.last_run_at, 500.0)


if __name__ == "__main__":
    unittest.main()
