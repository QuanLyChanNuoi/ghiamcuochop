"""Tính tỷ lệ giao diện theo kích thước màn hình (laptop 10-15 inch).

Thiết kế gốc vẽ cho 1520x920. Khi khởi động, cửa sổ chỉ chiếm khoảng
84% bề ngang và 86% bề cao màn hình (tối đa 1440x900), căn giữa, để
không che gần hết màn hình như trước (96%x94%). Tỷ lệ giao diện suy
ra từ kích thước cửa sổ thực tế đó nên chữ và nút thu nhỏ tương ứng,
không bị cắt. Màn hình rất nhỏ vẫn giữ tỷ lệ tối thiểu 0.68 và cửa sổ
được nới vừa đủ chứa 3 cột nếu cần.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DESIGN_WIDTH = 1520
DESIGN_HEIGHT = 920
MIN_SCALE = 0.68
MAX_SCALE = 1.0
# Kích thước cửa sổ lúc khởi động: vừa phải, còn thấy nền phía sau.
LAUNCH_WIDTH_FRACTION = 0.84
LAUNCH_HEIGHT_FRACTION = 0.86
LAUNCH_MAX_WIDTH = 1440
LAUNCH_MAX_HEIGHT = 900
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
    """Trả về tỷ lệ và kích thước cửa sổ khởi động cho màn hình cho trước.

    screen_width/height là kích thước vùng hiển thị mà Tk báo cáo
    (đã tính phóng đại của Windows). Cửa sổ lấy 84%x86% màn hình,
    chặn trên 1440x900, căn giữa. Tỷ lệ giao diện tính từ kích thước
    cửa sổ đó so với thiết kế gốc 1520x920, làm tròn xuống theo nấc
    0.05 để luôn còn dư chỗ, chặn trong [0.68, 1.0].
    """
    sw = max(int(screen_width), 640)
    sh = max(int(screen_height), 480)

    width = min(int(sw * LAUNCH_WIDTH_FRACTION), LAUNCH_MAX_WIDTH)
    height = min(int(sh * LAUNCH_HEIGHT_FRACTION), LAUNCH_MAX_HEIGHT)

    raw = min(width / DESIGN_WIDTH, height / DESIGN_HEIGHT)
    scale = math.floor(raw / 0.05) * 0.05
    scale = round(min(MAX_SCALE, max(MIN_SCALE, scale)), 2)

    min_width = min(int(CONTENT_MIN_WIDTH * scale), sw)
    min_height = min(int(CONTENT_MIN_HEIGHT * scale), sh)
    # Màn hình rất nhỏ: nới cửa sổ vừa đủ chứa nội dung tối thiểu,
    # nhưng không bao giờ vượt quá màn hình.
    width = min(max(width, min_width), sw)
    height = min(max(height, min_height), sh)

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
