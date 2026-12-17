"""Tính tỷ lệ giao diện theo kích thước màn hình (laptop 10-15 inch).

Thiết kế gốc vẽ cho 1520x920. Trên màn hình nhỏ (13.3 inch thường là
1366x768 hoặc 1280x720, lại thêm Windows phóng 125-150% nên vùng làm
việc thực tế còn nhỏ hơn), giao diện được thu nhỏ tương ứng thay vì
tràn khỏi màn hình. Màn hình lớn giữ nguyên tỷ lệ 1.0, không phóng to.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DESIGN_WIDTH = 1520
DESIGN_HEIGHT = 920
MIN_SCALE = 0.68
MAX_SCALE = 1.0
# Tổng bề ngang tối thiểu của 3 cột (310 + 560 + 400) cộng đệm hai bên.
CONTENT_MIN_WIDTH = 1300
CONTENT_MIN_HEIGHT = 700


@dataclass(frozen=True)
class UiLayout:
    scale: float
    width: int
    height: int
    x: int
    y: int
    min_width: int
    min_height: int

    @property
    def geometry(self) -> str:
        return f"{self.width}x{self.height}+{self.x}+{self.y}"


def compute_ui_layout(screen_width: int, screen_height: int) -> UiLayout:
    """Trả về tỷ lệ và kích thước cửa sổ vừa màn hình cho trước.

    screen_width/height là kích thước vùng hiển thị mà Tk báo cáo
    (đã tính phóng đại của Windows). Tỷ lệ làm tròn xuống theo nấc
    0.05 để luôn còn dư chỗ, chặn trong [0.68, 1.0].
    """
    sw = max(int(screen_width), 640)
    sh = max(int(screen_height), 480)

    raw = min(sw / DESIGN_WIDTH, sh / DESIGN_HEIGHT)
    scale = math.floor(raw / 0.05) * 0.05
    scale = round(min(MAX_SCALE, max(MIN_SCALE, scale)), 2)

    width = min(int(sw * 0.96), 1600)
    height = min(int(sh * 0.94), 980)
    min_width = min(int(CONTENT_MIN_WIDTH * scale), sw)
    min_height = min(int(CONTENT_MIN_HEIGHT * scale), sh)
    width = max(width, min_width)
    height = max(height, min_height)
    width = min(width, sw)
    height = min(height, sh)

    x = max((sw - width) // 2, 0)
    y = max((sh - height) // 2, 0)
    return UiLayout(scale, width, height, x, y, min_width, min_height)


def scaled_dialog_size(
    design_width: int, design_height: int,
    scale: float, screen_width: int, screen_height: int,
) -> tuple[int, int]:
    """Kích thước hộp thoại thu theo tỷ lệ, không vượt quá màn hình."""
    width = min(int(design_width * scale), int(screen_width * 0.94))
    height = min(int(design_height * scale), int(screen_height * 0.92))
    return max(width, 320), max(height, 200)
