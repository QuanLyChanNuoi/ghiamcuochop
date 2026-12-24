"""Helper thuần cho giao diện: accordion Cài đặt + nhập tiếng Việt.

Tách khỏi ui.py để kiểm thử không cần mở cửa sổ Tk. Hai việc chính:

- ``AccordionState``: Cài đặt chỉ mở đúng một mục tại một thời điểm,
  bấm mục khác thì mục đang mở tự gập lại (menu gọn, thao tác mới
  bung ra). Bấm lại mục đang mở thì gập hết.
- Chuẩn hóa chữ tiếng Việt về dạng dựng sẵn (NFC): bộ gõ
  Unikey/EVKey (Telex/VNI) và dán từ Word/Zalo có thể cho chữ ở
  dạng tổ hợp (NFD, dấu rời); lưu nguyên dạng đó khiến tìm kiếm,
  so khớp tên và xuất Word lệch nhau dù nhìn giống hệt. Chuẩn hóa
  khi đọc từ ô nhập, không chặn phím nào trong lúc gõ.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

# Font giao diện: Segoe UI có sẵn trên Windows, đủ dấu tiếng Việt
# dựng sẵn + tổ hợp; đặt tường minh cho mọi ô nhập để không rơi về
# font mặc định thiếu glyph làm dấu hiển thị sai/mất.
VIETNAMESE_FONT_FAMILY = "Segoe UI"

# Lớp widget Tk được coi là ô nhập chữ: phím tắt số chọn người nói
# (1-9) phải nhường hoàn toàn cho các ô này, vì bộ gõ VNI dùng
# chính các phím số để bỏ dấu (a1 -> á, o6 -> ô...).
TEXT_INPUT_CLASSES = frozenset({
    "Entry", "Text", "TEntry", "TCombobox", "Spinbox", "TSpinbox",
})


def normalize_vietnamese_text(value) -> str:
    """Chuẩn hóa chữ về NFC và cắt khoảng trắng hai đầu.

    Không bỏ dấu, không lọc ký tự: mọi chữ tiếng Việt người dùng
    gõ/dán đều giữ nguyên, chỉ gom dấu tổ hợp thành chữ dựng sẵn.
    """
    if value is None:
        return ""
    return unicodedata.normalize("NFC", str(value)).strip()


def is_text_input_class(widget_class) -> bool:
    """Widget đang focus có phải ô nhập chữ hay không."""
    return str(widget_class or "") in TEXT_INPUT_CLASSES


@dataclass
class AccordionState:
    """Trạng thái accordion: tối đa một mục đang mở."""

    keys: tuple = ()
    open_key: str | None = None
    _known: set = field(default_factory=set, repr=False)

    def __post_init__(self) -> None:
        self.keys = tuple(self.keys)
        self._known = set(self.keys)
        if self.open_key not in self._known:
            self.open_key = None

    def is_open(self, key: str) -> bool:
        return self.open_key == key

    def open(self, key: str) -> str | None:
        """Mở đúng một mục, các mục khác tự gập. Trả mục đang mở."""
        if key in self._known:
            self.open_key = key
        return self.open_key

    def close(self) -> None:
        self.open_key = None

    def toggle(self, key: str) -> str | None:
        """Bấm tiêu đề mục: đang mở thì gập, đang gập thì mở riêng nó."""
        if key not in self._known:
            return self.open_key
        self.open_key = None if self.open_key == key else key
        return self.open_key
