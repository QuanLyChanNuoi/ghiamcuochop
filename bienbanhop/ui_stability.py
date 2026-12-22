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


def diff_span(old: str, new: str) -> tuple[int, int, str]:
    """Đoạn khác nhau duy nhất giữa hai bản văn bản.

    Trả về ``(start, old_end, replacement)``: thay ``old[start:old_end]``
    bằng ``replacement`` sẽ được ``new``. Biên bản trực tiếp chỉ đổi
    vài dòng mỗi lần cập nhật; thay đúng đoạn đổi thay vì xóa/chèn
    toàn bộ ô chữ giúp thanh cuộn và vị trí đọc đứng yên trên
    Windows (xóa toàn bộ làm ô chữ nhấp nháy, cuộn nhảy về đầu).
    """
    if old == new:
        return (len(old), len(old), "")
    start = 0
    limit = min(len(old), len(new))
    while start < limit and old[start] == new[start]:
        start += 1
    old_end = len(old)
    new_end = len(new)
    while (old_end > start and new_end > start
           and old[old_end - 1] == new[new_end - 1]):
        old_end -= 1
        new_end -= 1
    return (start, old_end, new[start:new_end])


def tail_text(text: str, max_chars: int) -> str:
    """Giữ phần cuối của chữ tạm để dòng chữ tạm không quá 2 dòng.

    Chữ tạm streaming càng dài càng thêm dòng, đẩy khung chép lời
    co lại rồi giãn ra mỗi câu chốt — nguồn giật bố cục rõ nhất
    trên máy thật. Chỉ hiện đoạn cuối (phần đang nói) với dấu …
    """
    if max_chars <= 1 or len(text) <= max_chars:
        return text
    return "…" + text[-(max_chars - 1):]


class LevelWarningState:
    """Cảnh báo âm lượng có trễ + vùng chết, không chớp tắt/bật.

    Micro nhỏ quanh ngưỡng 0,008 làm cảnh báo "Âm rất nhỏ" bật/tắt
    theo từng vòng poll; mỗi lần đổi chữ là một lần tính lại bố cục
    thẻ ghi âm. Chỉ đổi trạng thái khi mức âm giữ nguyên phía bên
    kia ngưỡng đủ lâu, và ngưỡng ra khác ngưỡng vào.
    """

    def __init__(self, sustain: float = 0.75) -> None:
        self.sustain = sustain
        self.state = ""          # "", "quiet" hoặc "loud"
        self._candidate = ""
        self._candidate_since: float | None = None

    def _raw_state(self, level: float, peak: float) -> str:
        if peak > 0.98 or (self.state == "loud" and peak > 0.90):
            return "loud"
        if level < 0.008 or (self.state == "quiet" and level < 0.02):
            return "quiet"
        return ""

    def update(self, level: float, peak: float, now: float) -> str:
        raw = self._raw_state(level, peak)
        if raw == self.state:
            self._candidate = raw
            self._candidate_since = None
            return self.state
        if raw != self._candidate:
            self._candidate = raw
            self._candidate_since = now
            return self.state
        if (self._candidate_since is not None
                and now - self._candidate_since >= self.sustain):
            self.state = raw
            self._candidate_since = None
        return self.state


class LayoutUpdateCounter:
    """Đếm cập nhật chạm vào bố cục theo loại, tổng kết mỗi phút.

    Ghi nhật ký chẩn đoán để lần sau nhìn số là biết phần nào còn
    vẽ lại dày (nhãn, chữ tạm, biên bản, sóng âm, cuộn, xuống dòng)
    thay vì đoán mò khi giao diện còn giật trên máy thật.
    """

    def __init__(self, window: float = 60.0) -> None:
        self.window = window
        self._counts: dict[str, int] = {}
        self._window_start: float | None = None

    def record(self, kind: str, now: float) -> None:
        if self._window_start is None:
            self._window_start = now
        self._counts[kind] = self._counts.get(kind, 0) + 1

    def maybe_summary(self, now: float) -> str | None:
        """Dòng tổng kết khi đủ một cửa sổ; ``None`` nếu chưa tới."""
        if self._window_start is None:
            self._window_start = now
            return None
        if now - self._window_start < self.window:
            return None
        elapsed = now - self._window_start
        parts = ", ".join(
            f"{kind}={count}"
            for kind, count in sorted(self._counts.items()))
        line = (f"ui-updates/{elapsed:.0f}s: "
                f"{parts or 'không có cập nhật nào'}")
        self._counts = {}
        self._window_start = now
        return line


class FrameTimeTracker:
    """Đo thời gian xử lý mỗi nhịp giao diện (poll), tổng kết/phút.

    Nhịp poll phải dưới ~16ms để giao diện không đứng hình; nhật ký
    ghi trung bình/lớn nhất/số nhịp vượt 50ms để biết còn chặn ở đâu.
    """

    def __init__(self) -> None:
        self._samples: list[float] = []

    def record(self, elapsed_ms: float) -> None:
        self._samples.append(float(elapsed_ms))

    def summary_and_reset(self) -> str:
        if not self._samples:
            return "frame: chưa có mẫu"
        samples = sorted(self._samples)
        avg = sum(samples) / len(samples)
        p95 = samples[min(len(samples) - 1,
                           int(len(samples) * 0.95))]
        over = sum(1 for value in samples if value > 50.0)
        line = (f"frame poll n={len(samples)} avg={avg:.1f}ms "
                f"p95={p95:.1f}ms max={samples[-1]:.1f}ms "
                f"vượt50ms={over}")
        self._samples = []
        return line
