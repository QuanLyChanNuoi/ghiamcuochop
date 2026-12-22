"""Logic kích hoạt tự viết lại biên bản bằng AI trong lúc họp.

Tách riêng khỏi giao diện để kiểm thử được: quyết định khi nào gọi AI
dựa trên số câu mới, thời gian từ lượt trước, trạng thái ghi âm/online,
khóa sửa tay và lùi thời gian (backoff) khi lỗi/hết hạn mức. Mục tiêu:
biên bản cột phải luôn là bản AI mới nhất mà không đốt hạn mức miễn phí
(mỗi lượt họp dài tốn nhiều yêu cầu) và không ghi đè bản người dùng sửa.
"""
from __future__ import annotations

from dataclasses import dataclass

# Ít nhất chừng này câu mới mới đáng một lượt viết lại. Nhịp đã rút
# ngắn (35 giây, dồn 4 câu thì 20 giây) và mỗi lượt chỉ gửi phần câu
# mới + biên bản hiện tại (tăng dần) nên tốn ít token, biên bản bám
# sát cuộc họp hơn hẳn nhịp 60-180 giây gửi toàn bộ như trước.
MIN_NEW_SEGMENTS = 2
# Nhiều câu mới dồn dập thì cho phép sớm hơn một chút.
BURST_NEW_SEGMENTS = 4
# Giãn cách tối thiểu giữa hai lượt (giây). Họp dài (>1500 từ, AI phải
# chắt lọc nhiều đoạn = nhiều yêu cầu) giãn cách dài hơn để giữ hạn mức.
MIN_INTERVAL_SEC = 35.0
BURST_INTERVAL_SEC = 20.0
LONG_MEETING_WORDS = 1500
LONG_INTERVAL_SEC = 90.0
# Trần số lượt tự viết lại cho một cuộc họp.
MAX_AUTO_REWRITES = 60
# Backoff khi lỗi trong lúc họp: 20s, 40s, rồi trần 60s.
# Chờ 240-300s như trước làm biên bản tụt hậu cả đoạn họp dài.
BACKOFF_BASE_SEC = 20.0
BACKOFF_MAX_SEC = 60.0


@dataclass
class AutoRewriteState:
    """Trạng thái tự viết lại của một cuộc họp đang ghi."""

    last_run_at: float = 0.0          # mốc bắt đầu lượt gần nhất
    covered_segments: int = 0         # số câu đã đưa vào lượt gần nhất
    runs: int = 0                     # số lượt đã chạy trong cuộc họp
    failures: int = 0                 # số lần lỗi liên tiếp
    next_allowed_at: float = 0.0      # backoff: chưa được chạy trước mốc này
    running: bool = False
    manual_lock: bool = False         # người dùng đã sửa tay: không ghi đè

    def reset(self, now: float = 0.0) -> None:
        self.last_run_at = now
        self.covered_segments = 0
        self.runs = 0
        self.failures = 0
        self.next_allowed_at = 0.0
        self.running = False
        self.manual_lock = False

    def mark_started(self, now: float, segment_count: int) -> None:
        self.running = True
        self.last_run_at = now
        self.covered_segments = segment_count
        self.runs += 1

    def mark_success(self) -> None:
        self.running = False
        self.failures = 0
        self.next_allowed_at = 0.0

    def mark_failure(self, now: float) -> float:
        """Ghi nhận lỗi, đặt backoff; trả về số giây phải chờ."""
        self.running = False
        self.failures += 1
        wait = min(BACKOFF_MAX_SEC,
                   BACKOFF_BASE_SEC * (2 ** (self.failures - 1)))
        self.next_allowed_at = now + wait
        return wait


def required_interval(word_count: int, new_segments: int) -> float:
    if word_count > LONG_MEETING_WORDS:
        return LONG_INTERVAL_SEC
    if new_segments >= BURST_NEW_SEGMENTS:
        return BURST_INTERVAL_SEC
    return MIN_INTERVAL_SEC


def should_auto_rewrite(
    state: AutoRewriteState,
    *,
    now: float,
    segment_count: int,
    word_count: int,
    recording: bool,
    enabled: bool,
    online_ready: bool,
    quota_left: bool = True,
) -> bool:
    """Có nên chạy một lượt tự viết lại ngay bây giờ không?"""
    if not (enabled and recording and online_ready and quota_left):
        return False
    if state.running or state.manual_lock:
        return False
    if state.runs >= MAX_AUTO_REWRITES:
        return False
    if now < state.next_allowed_at:
        return False
    new_segments = segment_count - state.covered_segments
    if new_segments < MIN_NEW_SEGMENTS:
        return False
    if state.last_run_at and now - state.last_run_at < required_interval(
            word_count, new_segments):
        return False
    return True
