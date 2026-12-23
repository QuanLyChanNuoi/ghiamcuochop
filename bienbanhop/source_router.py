"""Điều phối chuyển nguồn API online cho mượt, không nhảy qua lại.

Vấn đề cũ (Nguyễn báo 23/12/2026 "nhập API rồi nhưng chuyển qua lại
không mượt"): mỗi câu chép lời đều thử lại từ nguồn ưu tiên cao nhất,
nguồn lỗi chỉ bị "nghỉ" 30 giây rồi lại được thử ở câu kế tiếp, mỗi
lần thử tốn tới 12 giây chờ hết giờ mới lùi xuống nguồn dự phòng;
hai câu chạy song song cùng ghi đè huy hiệu nguồn đang dùng nên huy
hiệu nhảy Gemini/Groq/Cloudflare qua lại; lưu Cài đặt thì xóa sạch
trạng thái chờ nên vòng nhảy bắt đầu lại từ đầu.

Bộ điều phối này giữ một nguồn "dính" (sticky):
- Nguồn đang dùng tốt thì giữ nguyên, không thử lại nguồn cao hơn ở
  mỗi câu.
- Lỗi rõ ràng (hết hạn mức, khóa sai, API dùng chung bận, mô hình
  không còn) thì lùi nguồn ngay. Lỗi tạm thời (mạng chập chờn) phải
  hỏng 2 lần liên tiếp mới lùi; trong lúc đó câu hỏng vẫn được cứu
  bằng nguồn dự phòng nhưng nguồn dính chưa đổi, nên một cú chập
  mạng không làm cả buổi họp đổi nguồn.
- Quay lại nguồn ưu tiên cao hơn chỉ ở ranh giới câu, sau khi nguồn
  đó hết thời gian nghỉ, đã ở nguồn dự phòng đủ lâu (chống nhảy) và
  một lần kiểm tra nhẹ ở luồng nền thành công. Không đổi nguồn giữa
  câu đang chép.
- Người dùng tự chọn nguồn trong Cài đặt thì áp dụng ngay cho câu
  kế tiếp; câu đang chép dở vẫn xong bằng nguồn cũ (thứ tự được
  chụp lại lúc nhận câu), hàng đợi không mất/không trùng câu.
"""
from __future__ import annotations

import threading
import time

# Lỗi rõ ràng: lùi nguồn ngay, không cần chờ hỏng lần hai.
HARD_ERROR_KINDS = frozenset(
    {"quota", "auth", "shared_busy", "model_gone"})
# Lỗi tạm thời liên tiếp bao nhiêu lần mới lùi nguồn dính.
TRANSIENT_FAILURES_TO_DEMOTE = 2
# Ở nguồn dự phòng tối thiểu bao lâu mới xét quay lại nguồn cao hơn.
MIN_DWELL_SEC = 60.0
# Hai lần kiểm tra nhẹ nguồn cao hơn cách nhau tối thiểu.
PROBE_INTERVAL_SEC = 60.0


class SourceRouter:
    """Trạng thái nguồn dính + nghỉ + kiểm tra quay lại, an toàn luồng."""

    def __init__(self, sources=(), preferred: str = "") -> None:
        self._lock = threading.Lock()
        self._sources: list[str] = []
        self._preferred = ""
        self._sticky = ""
        self._sticky_since = 0.0
        self._fail_counts: dict[str, int] = {}
        self._down_until: dict[str, float] = {}
        self._down_reason: dict[str, str] = {}
        self._last_probe_at: dict[str, float] = {}
        self._probing: set[str] = set()
        self.set_sources(sources, preferred=preferred)

    # ------------------------------------------------------------------
    def set_sources(self, sources, preferred: str = "",
                    now: float | None = None) -> None:
        """Cập nhật danh sách nguồn có khóa; giữ nguyên trạng thái cũ.

        Lưu Cài đặt không còn xóa sạch thời gian nghỉ như trước (xóa
        sạch là vòng thử-lỗi-dự phòng bắt đầu lại, gây nhảy nguồn).
        Nguồn bị gỡ khóa thì bỏ khỏi danh sách; nguồn dính mất thì
        chuyển sang nguồn còn lại đầu tiên.
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            self._sources = [s for s in sources if s]
            if preferred in self._sources:
                self._preferred = preferred
            elif self._preferred not in self._sources:
                self._preferred = ""
            for table in (self._fail_counts, self._down_until,
                          self._down_reason, self._last_probe_at):
                for key in list(table):
                    if key not in self._sources:
                        del table[key]
            if self._sticky not in self._sources:
                self._sticky = self._initial_sticky_locked()
                self._sticky_since = now

    def _initial_sticky_locked(self) -> str:
        if self._preferred in self._sources:
            return self._preferred
        return self._sources[0] if self._sources else ""

    def reset(self, sources=None, preferred: str = "",
              now: float | None = None) -> None:
        """Buổi họp mới: trạng thái sạch, nguồn dính theo ưu tiên."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._fail_counts.clear()
            self._down_until.clear()
            self._down_reason.clear()
            self._last_probe_at.clear()
            self._probing.clear()
            self._sticky = ""
        self.set_sources(
            self._sources if sources is None else sources,
            preferred=preferred, now=now)
        with self._lock:
            self._sticky_since = now

    @property
    def sources(self) -> list[str]:
        with self._lock:
            return list(self._sources)

    @property
    def sticky(self) -> str:
        with self._lock:
            return self._sticky

    @property
    def preferred(self) -> str:
        with self._lock:
            return self._preferred

    def down_reason(self, source: str) -> str:
        with self._lock:
            return self._down_reason.get(source, "")

    def is_down(self, source: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            return now < self._down_until.get(source, 0.0)

    def clear_down(self, source: str) -> None:
        """Khóa/mã của nguồn vừa được sửa trong Cài đặt: cho thử lại."""
        with self._lock:
            self._down_until.pop(source, None)
            self._down_reason.pop(source, None)
            self._fail_counts.pop(source, None)

    # ------------------------------------------------------------------
    def order(self, allowed=None, now: float | None = None) -> list[str]:
        """Thứ tự thử cho MỘT câu: nguồn dính trước, rồi ưu tiên còn lại.

        Nguồn đang nghỉ bị bỏ qua. Chụp danh sách này lúc nhận câu:
        đổi nguồn giữa chừng không ảnh hưởng câu đang chép.
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            pool = [s for s in self._sources
                    if allowed is None or s in allowed]
            available = [s for s in pool
                         if now >= self._down_until.get(s, 0.0)]
            if self._sticky in available:
                available.remove(self._sticky)
                return [self._sticky] + available
            return available

    def record_success(self, source: str,
                       now: float | None = None) -> bool:
        """Nguồn chép/viết thành công. Trả True nếu nguồn dính đổi.

        Thành công ở nguồn cứu hộ (không phải nguồn dính) không tự
        đổi nguồn dính: nguồn dính chỉ lùi khi hỏng đủ ngưỡng, và
        chỉ quay lên khi kiểm tra nhẹ thành công. Nhờ vậy huy hiệu
        đứng yên thay vì nhảy theo từng câu song song.
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            self._fail_counts.pop(source, None)
            self._down_until.pop(source, None)
            self._down_reason.pop(source, None)
            if not self._sticky and source in self._sources:
                self._sticky = source
                self._sticky_since = now
                return True
            return False

    def record_failure(self, source: str, kind: str, reason: str = "",
                       cooldown: float = 30.0,
                       now: float | None = None,
                       force_demote: bool = False) -> bool:
        """Ghi một lần hỏng. Trả True nếu nguồn dính vừa lùi xuống.

        Lỗi rõ ràng lùi ngay; lỗi tạm thời cần hỏng liên tiếp đủ
        ngưỡng. Nguồn hỏng bị cho nghỉ ``cooldown`` giây (không thử
        lại ở các câu sau trong lúc nghỉ).
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            if source not in self._sources:
                return False
            self._down_reason[source] = reason
            if kind in HARD_ERROR_KINDS or force_demote:
                self._fail_counts[source] = TRANSIENT_FAILURES_TO_DEMOTE
                demote = True
            else:
                count = self._fail_counts.get(source, 0) + 1
                self._fail_counts[source] = count
                demote = count >= TRANSIENT_FAILURES_TO_DEMOTE
            if not demote:
                # Chưa lùi: câu kế tiếp vẫn thử nguồn dính trước
                # (một cú chập mạng không đổi cả buổi họp).
                return False
            self._down_until[source] = now + max(0.0, cooldown)
            if self._sticky != source:
                return False
            nxt = next(
                (s for s in self._sources
                 if s != source
                 and now >= self._down_until.get(s, 0.0)), "")
            self._sticky = nxt
            self._sticky_since = now
            return True

    # ------------------------------------------------------------------
    def probe_candidate(self, allowed=None,
                        now: float | None = None) -> str:
        """Nguồn ưu tiên cao hơn đáng kiểm tra nhẹ để quay lại, hoặc "".

        Chỉ xét khi đã ở nguồn dự phòng đủ lâu, nguồn cao hơn đã hết
        nghỉ và chưa kiểm tra gần đây. Gọi ở ranh giới câu (lúc nhận
        câu mới), kiểm tra chạy luồng nền, không chặn chép lời.
        """
        now = time.monotonic() if now is None else now
        with self._lock:
            if not self._sticky:
                return ""
            if now - self._sticky_since < MIN_DWELL_SEC:
                return ""
            sticky_rank = self._rank_locked(self._sticky)
            for source in self._sources:
                if allowed is not None and source not in allowed:
                    continue
                if self._rank_locked(source) >= sticky_rank:
                    continue
                if now < self._down_until.get(source, 0.0):
                    continue
                if source in self._probing:
                    continue
                if now - self._last_probe_at.get(source, -1e18) \
                        < PROBE_INTERVAL_SEC:
                    continue
                self._probing.add(source)
                self._last_probe_at[source] = now
                return source
            return ""

    def _rank_locked(self, source: str) -> int:
        """Hạng ưu tiên: nguồn người dùng tự chọn đứng đầu, rồi thứ tự
        cố định Gemini -> Groq -> Cloudflare."""
        if source == self._preferred:
            return -1
        try:
            return self._sources.index(source)
        except ValueError:
            return len(self._sources)

    def record_probe(self, source: str, ok: bool, kind: str = "",
                     reason: str = "", cooldown: float = 60.0,
                     now: float | None = None) -> bool:
        """Kết quả kiểm tra nhẹ. Thành công mới quay nguồn dính lên."""
        now = time.monotonic() if now is None else now
        with self._lock:
            self._probing.discard(source)
            if ok:
                self._fail_counts.pop(source, None)
                self._down_until.pop(source, None)
                self._down_reason.pop(source, None)
                if self._sticky != source:
                    self._sticky = source
                    self._sticky_since = now
                    return True
                return False
            self._down_until[source] = now + max(0.0, cooldown)
            if reason:
                self._down_reason[source] = reason
            return False

    def manual_select(self, source: str,
                      now: float | None = None) -> bool:
        """Người dùng tự chọn nguồn: áp dụng ngay cho câu kế tiếp."""
        now = time.monotonic() if now is None else now
        with self._lock:
            if source not in self._sources:
                return False
            self._preferred = source
            self._sticky = source
            self._sticky_since = now
            self._fail_counts.pop(source, None)
            self._down_until.pop(source, None)
            self._down_reason.pop(source, None)
            return True

    # ------------------------------------------------------------------
    def backup_source(self, allowed=None,
                      now: float | None = None) -> str:
        """Nguồn dự phòng sẵn sàng nhất sau nguồn dính, hoặc ""."""
        order = self.order(allowed=allowed, now=now)
        for source in order:
            if source != self.sticky:
                return source
        return ""

    def status_text(self, labels: dict, allowed=None,
                    now: float | None = None) -> str:
        """Dòng trạng thái rõ ràng cho huy hiệu/trạng thái."""
        sticky = self.sticky
        if not sticky:
            return "chưa có nguồn online sẵn sàng · đang dự phòng offline"
        backup = self.backup_source(allowed=allowed, now=now)
        current = labels.get(sticky, sticky)
        if backup:
            return (f"Đang dùng {current} · dự phòng "
                    f"{labels.get(backup, backup)} sẵn sàng")
        return f"Đang dùng {current} · chưa có dự phòng online"
