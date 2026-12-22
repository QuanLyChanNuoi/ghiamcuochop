"""Helper chống nhấp nháy/nhảy giao diện khi chép lời dài.

Thuần logic, không phụ thuộc Tk/CustomTkinter để kiểm thử được:
- Chỉ vẽ lại khi nội dung thật sự đổi và không nhanh hơn nhịp cho phép.
- Chỉ tự cuộn xuống cuối khi người dùng đang ở cuối danh sách.
- Sóng âm chỉ cập nhật các cột thật sự thay đổi.
"""
from __future__ import annotations


class RateLimiter:
    """Cho phép một hành động tối đa mỗi ``interval`` giây."""

    def __init__(self, interval: float) -> None:
        self.interval = max(0.0, float(interval))
        self._last: float | None = None

    def allow(self, now: float, force: bool = False) -> bool:
        if force or self._last is None or now - self._last >= self.interval:
            self._last = now
            return True
        return False

    def reset(self) -> None:
        self._last = None


class TextGate:
    """Lọc cập nhật chữ: bỏ qua chữ trùng, gộp chữ đến quá nhanh.

    ``offer`` trả về chữ cần hiển thị ngay, hoặc ``None`` nếu chữ
    trùng bản đang hiện / đến sớm hơn nhịp tối thiểu (khi đó chữ mới
    nhất được giữ chờ, ``flush`` sẽ trả ra khi đủ nhịp). Nhờ vậy dòng
    chữ tạm streaming và dòng trạng thái không vẽ lại liên tục.
    """

    def __init__(self, min_interval: float = 0.25) -> None:
        self.min_interval = max(0.0, float(min_interval))
        self.shown: str | None = None
        self._pending: str | None = None
        self._last_at: float | None = None

    def offer(self, text: str, now: float,
              force: bool = False) -> str | None:
        if text == self.shown and self._pending is None:
            return None
        if text == self.shown:
            # Quay lại đúng chữ đang hiện: bỏ bản chờ, khỏi vẽ lại.
            self._pending = None
            return None
        if (force or self._last_at is None
                or now - self._last_at >= self.min_interval):
            self.shown = text
            self._pending = None
            self._last_at = now
            return text
        self._pending = text
        return None

    def flush(self, now: float) -> str | None:
        """Trả chữ đang chờ khi đã đủ nhịp; ``None`` nếu chưa/chưa có."""
        if self._pending is None:
            return None
        if (self._last_at is not None
                and now - self._last_at < self.min_interval):
            return None
        text = self._pending
        self._pending = None
        if text == self.shown:
            return None
        self.shown = text
        self._last_at = now
        return text

    def reset(self, shown: str | None = None) -> None:
        self.shown = shown
        self._pending = None
        self._last_at = None


def is_at_bottom(yview, epsilon: float = 0.02) -> bool:
    """Người dùng đang xem cuối danh sách? (yview của canvas Tk)."""
    try:
        _first, last = float(yview[0]), float(yview[1])
    except (TypeError, ValueError, IndexError):
        return True
    return last >= 1.0 - epsilon


def waveform_bars(levels, width: int, height: int,
                  loud_color: str = "#F04452",
                  quiet_color: str = "#B9A8F2") -> list[tuple]:
    """Hình học + màu từng cột sóng âm, lượng tử hóa để so sánh đổi.

    Trả về danh sách ``(x, y1, y2, bar_width, color)`` đã làm tròn;
    hai khung hình giống nhau cho kết quả giống hệt nên giao diện chỉ
    cần cập nhật cột nào khác khung trước.
    """
    width = max(int(width), 2)
    height = max(int(height), 2)
    center = height / 2
    count = max(len(levels), 1)
    slot = (width - 24) / count
    bar_width = round(max(2, min(5, slot * 0.55)), 1)
    bars = []
    for index, (level, speaker_color) in enumerate(levels):
        x = 12 + index * slot + slot / 2
        amplitude = min(center - 6, max(2, level * height * 3.4))
        color = (loud_color if level > 0.45
                 else speaker_color if level > 0.02 else quiet_color)
        bars.append((round(x, 1), round(center - amplitude, 1),
                     round(center + amplitude, 1), bar_width, color))
    return bars


def changed_bar_indexes(previous: list, current: list) -> list[int]:
    """Chỉ số các cột sóng âm khác khung trước (cần vẽ lại)."""
    if len(previous) != len(current):
        return list(range(len(current)))
    return [i for i, (old, new) in enumerate(zip(previous, current))
            if old != new]
