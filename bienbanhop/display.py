"""Tính kích thước cửa sổ khởi động và tỷ lệ giao diện.

Thiết kế gốc vẽ cho 1520x920. Khi khởi động, cửa sổ mở ở giữa màn
hình với kích thước mục tiêu bằng 50% bề ngang và 50% bề cao màn
hình, không phóng to tối đa. Để bố cục 3 cột vẫn dùng được, cửa sổ
có kích thước tối thiểu 1024x600; vì vậy trên màn hình nhỏ hơn
2048x1200, cửa sổ thực tế sẽ lớn hơn 50% mỗi chiều. Nếu màn hình
nhỏ hơn cả kích thước tối thiểu thì cửa sổ vừa toàn bộ màn hình.

Tỷ lệ giao diện suy ra từ kích thước cửa sổ hiện tại (không phải
toàn màn hình), làm tròn xuống theo nấc 0.05 và chặn trong
[0.55, 1.0]. Nhờ vậy cửa sổ khởi động nửa màn hình không bị chữ/nút
quá khổ, còn khi người dùng tự phóng to tối đa thì giao diện tự
tăng tỷ lệ trở lại; thu nhỏ lại thì tỷ lệ giảm theo.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DESIGN_WIDTH = 1520
DESIGN_HEIGHT = 920
MIN_SCALE = 0.55
MAX_SCALE = 1.0

# Cửa sổ khởi động: mục tiêu 50% x 50% màn hình, căn giữa.
LAUNCH_WIDTH_FRACTION = 0.50
LAUNCH_HEIGHT_FRACTION = 0.50
# Kích thước tối thiểu để 3 cột còn thao tác được. Trên màn hình
# 1920x1080, mức tối thiểu này cho cửa sổ 1024x600 (khoảng
# 53% x 56% màn hình) thay vì đúng 960x540.
MIN_WINDOW_WIDTH = 1024
MIN_WINDOW_HEIGHT = 600

# Bề ngang thiết kế tối thiểu của 3 cột: trái, giữa, phải.
COLUMN_DESIGN_MIN_WIDTHS = (310, 560, 400)
# Tổng bề ngang tối thiểu của 3 cột cộng đệm hai bên ở tỷ lệ 1.0.
CONTENT_MIN_WIDTH = 1300
CONTENT_MIN_HEIGHT = 700


@dataclass(frozen=True)
class UiLayout:
    scale: float
    # width/height/x/y: cửa sổ khởi động, đồng thời là kích thước
    # khi thu nhỏ lại (restore down) sau khi phóng to thủ công.
    width: int
    height: int
    x: int
    y: int
    min_width: int
    min_height: int
    # Không mở phóng to tối đa; người dùng tự phóng to khi cần.
    maximized: bool = False

    @property
    def geometry(self) -> str:
        return f"{self.width}x{self.height}+{self.x}+{self.y}"


def compute_ui_scale(window_width: int, window_height: int) -> float:
    """Tỷ lệ giao diện phù hợp với kích thước cửa sổ hiện tại."""
    width = max(int(window_width), 1)
    height = max(int(window_height), 1)
    raw = min(width / DESIGN_WIDTH, height / DESIGN_HEIGHT)
    scale = math.floor(raw / 0.05) * 0.05
    return round(min(MAX_SCALE, max(MIN_SCALE, scale)), 2)


def column_min_widths(scale: float) -> tuple[int, int, int]:
    """Bề ngang tối thiểu của 3 cột sau khi thu theo tỷ lệ giao diện.

    Tk grid ``minsize`` tính bằng pixel thật và không tự nhân với
    tỷ lệ của CustomTkinter, nên phải tự co các mốc này; nếu không,
    cửa sổ nửa màn hình sẽ bị 3 cột ép tràn/cắt nội dung.
    """
    return tuple(
        max(int(round(width * scale)), 1)
        for width in COLUMN_DESIGN_MIN_WIDTHS
    )  # type: ignore[return-value]


def compute_ui_layout(screen_width: int, screen_height: int) -> UiLayout:
    """Trả về cửa sổ khởi động nửa màn hình, căn giữa.

    screen_width/height là kích thước màn hình mà Tk báo cáo (đã tính
    phóng đại của Windows). Kích thước mục tiêu là 50% mỗi chiều,
    nhưng không nhỏ hơn 1024x600 và không vượt quá màn hình.
    """
    sw = max(int(screen_width), 640)
    sh = max(int(screen_height), 480)

    min_width = min(MIN_WINDOW_WIDTH, sw)
    min_height = min(MIN_WINDOW_HEIGHT, sh)
    width = min(max(int(sw * LAUNCH_WIDTH_FRACTION), min_width), sw)
    height = min(max(int(sh * LAUNCH_HEIGHT_FRACTION), min_height), sh)

    x = max((sw - width) // 2, 0)
    y = max((sh - height) // 2, 0)
    return UiLayout(
        scale=compute_ui_scale(width, height),
        width=width,
        height=height,
        x=x,
        y=y,
        min_width=min_width,
        min_height=min_height,
        maximized=False,
    )


def scaled_dialog_size(
    design_width: int, design_height: int,
    scale: float, screen_width: int, screen_height: int,
) -> tuple[int, int]:
    """Kích thước hộp thoại thu theo tỷ lệ, không vượt quá màn hình."""
    width = min(int(design_width * scale), int(screen_width * 0.94))
    height = min(int(design_height * scale), int(screen_height * 0.92))
    return max(width, 320), max(height, 200)
