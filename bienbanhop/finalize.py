"""Chốt cuộc họp: hoàn chỉnh toàn bộ nội dung, xuất Word sau cùng.

Thứ tự bắt buộc khi bấm Dừng (chỉ thị của Nguyễn, 2026-12-23):
1. Xả hàng đợi chép lời còn pending, rồi chép lại chính xác toàn bộ
   bản ghi (nếu bật trong Cài đặt).
2. AI viết lại biên bản trên bản chép lời đã hoàn chỉnh.
3. Chỉ khi hai bước trên xong mới tự xuất Word — đúng một lần,
   không còn cảnh xuất trước rồi mời xuất lại.

Hủy hoặc lỗi ở bất kỳ bước nào cũng không mất nội dung: app bỏ qua
phần còn lại của bước đó và xuất bản biên bản tốt nhất đang có, kèm
ghi chú rõ lý do. Công tắc "Tự xuất Word khi kết thúc" tắt thì vẫn
hoàn chỉnh nội dung (bước 1-2) nhưng không xuất file; nút Xuất Word
thủ công dùng được bất cứ lúc nào, không qua luồng này.

File nằm ở Documents/BienBanHop/<tên cuộc họp>_<ngày giờ>.docx (hoặc
thư mục người dùng tự chọn trong Cài đặt).
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime

from . import exporter
from .models import Meeting, Segment

FINAL_REWRITE_TIMEOUT_SEC = 20.0

STEP_LABELS = {
    1: "chép lại chính xác toàn bộ bản ghi",
    2: "AI viết biên bản",
    3: "xuất Word",
}


def progress_text(step: int) -> str:
    """Dòng tiến trình chốt họp, ví dụ 'Đang hoàn chỉnh nội dung... 1/3 ...'."""
    return (f"Đang hoàn chỉnh nội dung... {step}/3 "
            f"{STEP_LABELS[step]}")


@dataclass
class FinalizeResult:
    path: str = ""
    used_ai: bool = False
    note: str = ""
    retranscribed: bool = False
    cancelled: bool = False
    # Câu chép lại chính xác (nếu bước 1 thành công) để giao diện
    # áp vào cuộc họp đang mở; None nghĩa là giữ bản trực tiếp.
    new_segments: list[Segment] | None = None
    notes: list[str] = field(default_factory=list)


def default_export_folder(custom: str = "") -> str:
    """Thư mục xuất Word tự động: tự chọn, hoặc Documents/BienBanHop."""
    custom = (custom or "").strip()
    if custom:
        return os.path.expanduser(custom)
    return os.path.join(os.path.expanduser("~"), "Documents", "BienBanHop")


def auto_export_path(meeting: Meeting, folder: str = "") -> str:
    """Đường dẫn file Word tự động, không ghi đè file đã có."""
    directory = default_export_folder(folder)
    stamp = datetime.fromtimestamp(
        meeting.ended_at or meeting.started_at or meeting.created_at
    ).strftime("%Y-%m-%d_%H%M")
    base = f"{exporter.safe_filename(meeting.title, 'Bien-ban-hop')}_{stamp}"
    path = os.path.join(directory, base + ".docx")
    counter = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{base} ({counter}).docx")
        counter += 1
    return path


def export_word_now(meeting: Meeting, organization: str, place: str,
                    folder: str = "") -> str:
    """Xuất Word ngay từ biên bản hiện tại (nút thủ công/khẩn cấp)."""
    path = auto_export_path(meeting, folder)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return exporter.export_docx(meeting, path, organization, place)


def finalize_meeting(meeting: Meeting, organization: str, place: str,
                     folder: str = "", flush_fn=None,
                     retranscribe_fn=None, rewrite_factory=None,
                     export: bool = True, progress_fn=None,
                     cancel_event: threading.Event | None = None,
                     rewrite_timeout: float = FINAL_REWRITE_TIMEOUT_SEC,
                     initial_notes: list[str] | None = None
                     ) -> FinalizeResult:
    """Chạy đủ 3 bước theo thứ tự, xuất Word cuối cùng đúng một lần.

    - ``flush_fn()``: xả hàng đợi chép lời pending (bước 1, phần đầu).
    - ``retranscribe_fn(cancel_event, progress_cb)``: chép lại chính
      xác toàn bộ bản ghi, trả về list[Segment]; None = bỏ qua bước
      chép lại (tắt trong Cài đặt/bản ghi quá ngắn/không có file).
    - ``rewrite_factory(meeting)``: dựng hàm viết lại AI trên bản
      chép lời ĐÃ hoàn chỉnh ở bước 1 (trả None nếu AI không sẵn
      sàng/biên bản đã sửa tay). Hàm viết lại chạy có hạn chờ
      ``rewrite_timeout`` giây.
    - ``progress_fn(step, text)``: báo tiến trình 1/3, 2/3, 3/3.
    - ``cancel_event``: người dùng hủy giữa chừng — dừng bước đang
      chạy, bỏ qua bước còn lại (trừ xuất Word) và xuất bản tốt
      nhất đang có kèm ghi chú.
    """
    cancel = cancel_event or threading.Event()
    result = FinalizeResult(notes=list(initial_notes or []))

    def progress(step: int, extra: str = "") -> None:
        if progress_fn is not None:
            text = progress_text(step)
            if extra:
                text += f" — {extra}"
            progress_fn(step, text)

    def cancelled() -> bool:
        return cancel.is_set()

    # ---- Bước 1/3: xả hàng đợi + chép lại chính xác toàn bộ ----
    progress(1)
    if flush_fn is not None and not cancelled():
        try:
            flush_fn()
        except Exception as exc:
            result.notes.append(
                f"Xả hàng đợi chép lời chưa trọn ({exc}); bản ghi âm "
                "vẫn đầy đủ.")
    if retranscribe_fn is not None and not cancelled():
        try:
            segments = retranscribe_fn(
                cancel, lambda text: progress(1, text))
        except Exception as exc:
            segments = None
            if cancelled():
                result.cancelled = True
                result.notes.append(
                    "Đã hủy bước chép lại chính xác; giữ bản chép "
                    "trực tiếp.")
            else:
                result.notes.append(
                    f"Chép lại chính xác chưa được ({exc}); giữ bản "
                    "chép trực tiếp.")
        if segments:
            kept = [s for s in meeting.segments if s.kind != "speech"]
            meeting.segments = sorted(
                kept + list(segments),
                key=lambda s: (s.start, s.created_at))
            result.new_segments = list(segments)
            result.retranscribed = True
        elif segments is not None and not cancelled():
            result.notes.append(
                "Lượt chép lại chính xác không cho kết quả; giữ bản "
                "chép trực tiếp.")
    if cancelled() and not result.cancelled:
        result.cancelled = True
        result.notes.append(
            "Đã hủy hoàn chỉnh nội dung; xuất bản biên bản hiện có.")

    # ---- Bước 2/3: AI viết biên bản trên nội dung hoàn chỉnh ----
    progress(2)
    rewrite_fn = None
    if not cancelled() and rewrite_factory is not None:
        try:
            rewrite_fn = rewrite_factory(meeting)
        except Exception:
            rewrite_fn = None
    if rewrite_fn is not None and meeting.speech_segments \
            and not cancelled():
        outcome: dict = {}

        def worker() -> None:
            try:
                outcome["text"] = rewrite_fn()
            except Exception as exc:  # AI lỗi không chặn xuất Word
                outcome["error"] = str(exc)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        deadline = time.monotonic() + rewrite_timeout
        while thread.is_alive() and time.monotonic() < deadline:
            if cancelled():
                break
            thread.join(0.1)
        if cancelled() and thread.is_alive():
            result.cancelled = True
            result.notes.append(
                "Đã hủy bước AI viết biên bản; xuất bản biên bản "
                "hiện có.")
        elif thread.is_alive():
            result.notes.append(
                f"AI viết lại quá {rewrite_timeout:.0f} giây nên đã "
                "xuất bản biên bản hiện có; bấm “Viết lại bằng AI” "
                "rồi xuất Word thủ công nếu muốn bản AI.")
        elif outcome.get("text", "").strip():
            meeting.summary_override = outcome["text"].strip()
            result.used_ai = True
            result.notes.append(
                "Biên bản đã được AI viết lại trên bản chép lời "
                "hoàn chỉnh trước khi xuất.")
        elif outcome.get("error"):
            result.notes.append(
                "AI viết lại chưa được (" + outcome["error"]
                + ") nên đã xuất bản biên bản hiện có.")

    # ---- Bước 3/3: xuất Word sau cùng, đúng một lần ----
    progress(3)
    if export:
        result.path = export_word_now(meeting, organization, place, folder)
    result.note = " ".join(result.notes)
    return result


def finalize_and_export(meeting: Meeting, organization: str, place: str,
                        folder: str = "", rewrite_fn=None,
                        timeout: float = FINAL_REWRITE_TIMEOUT_SEC
                        ) -> FinalizeResult:
    """Tương thích ngược: chỉ viết lại AI rồi xuất (không chép lại)."""
    return finalize_meeting(
        meeting, organization, place, folder=folder,
        rewrite_factory=(lambda _m: rewrite_fn) if rewrite_fn else None,
        rewrite_timeout=timeout)
