"""Chốt cuộc họp: họp xong là có ngay file Word biên bản.

Luồng khi bấm Dừng (giao diện gọi sau khi hàng đợi chép lời đã xả
hết hoặc chạm hạn chờ ngắn): thử một lượt viết lại bằng AI với hạn
chờ cứng (mặc định 20 giây); AI xong kịp thì Word dùng bản AI, AI
lỗi/chậm/không có mạng thì xuất ngay bản biên bản theo luật — xuất
file không bao giờ bị chặn bởi AI. Lượt chép lại chính xác cuối buổi
(beam 5) chạy nền sau đó và không trì hoãn file Word đầu tiên; xong
thì giao diện mời xuất lại bản chính xác hơn.

File nằm ở Documents/BienBanHop/<tên cuộc họp>_<ngày giờ>.docx (hoặc
thư mục người dùng tự chọn trong Cài đặt) để đồng nghiệp dễ tìm,
không chôn trong thư mục dữ liệu của app.
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from datetime import datetime

from . import exporter
from .models import Meeting

FINAL_REWRITE_TIMEOUT_SEC = 20.0


@dataclass
class FinalizeResult:
    path: str
    used_ai: bool
    note: str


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
    """Xuất Word ngay lập tức từ biên bản hiện tại, trả về đường dẫn."""
    path = auto_export_path(meeting, folder)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return exporter.export_docx(meeting, path, organization, place)


def finalize_and_export(meeting: Meeting, organization: str, place: str,
                        folder: str = "", rewrite_fn=None,
                        timeout: float = FINAL_REWRITE_TIMEOUT_SEC
                        ) -> FinalizeResult:
    """Viết lại bằng AI (có hạn chờ) rồi xuất Word; AI hỏng vẫn xuất.

    ``rewrite_fn`` là hàm không tham số trả về text biên bản AI (giao
    diện đóng gói sẵn nguồn/khóa/mô hình). Nó chạy ở luồng riêng và
    chỉ được chờ tối đa ``timeout`` giây: quá hạn thì bỏ qua, xuất
    bản theo luật/bản AI gần nhất đang có và ghi chú rõ trong kết quả.
    """
    note = ""
    used_ai = False
    if rewrite_fn is not None and meeting.speech_segments:
        outcome: dict = {}

        def worker() -> None:
            try:
                outcome["text"] = rewrite_fn()
            except Exception as exc:  # AI lỗi không được chặn xuất file
                outcome["error"] = str(exc)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        thread.join(timeout)
        if thread.is_alive():
            note = (f"AI viết lại quá {timeout:.0f} giây nên đã xuất "
                    "bản biên bản hiện tại trước; bấm “Viết lại bằng "
                    "AI” rồi xuất lại nếu muốn bản AI.")
        elif outcome.get("text", "").strip():
            meeting.summary_override = outcome["text"].strip()
            used_ai = True
            note = "Biên bản đã được AI viết lại trước khi xuất."
        elif outcome.get("error"):
            note = ("AI viết lại chưa được (" + outcome["error"]
                    + ") nên đã xuất bản biên bản theo luật hiện tại.")
    path = export_word_now(meeting, organization, place, folder)
    return FinalizeResult(path=path, used_ai=used_ai, note=note)
