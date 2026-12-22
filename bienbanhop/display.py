"""Tính kích thước cửa sổ khởi động và tỷ lệ giao diện.

Thiết kế gốc vẽ cho 1520x920. Khi khởi động, cửa sổ mở ở giữa màn
hình với kích thước mục tiêu bằng 75% bề ngang và 78% bề cao màn
hình, không phóng to tối đa. Để bố cục 3 cột vẫn dùng được, cửa sổ
có kích thước tối thiểu 1024x600; vì vậy trên màn hình nhỏ,
cửa sổ thực tế có thể lớn hơn tỷ lệ mục tiêu mỗi chiều. Nếu màn hình
nhỏ hơn cả kích thước tối thiểu thì cửa sổ vừa toàn bộ màn hình.

Tỷ lệ giao diện suy ra từ kích thước cửa sổ hiện tại (không phải
toàn màn hình), làm tròn xuống theo nấc 0.05 và chặn trong
[0.55, 1.0]. Nhờ vậy cửa sổ khởi động không bị chữ/nút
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

# Cửa sổ khởi động: mục tiêu 75% x 78% màn hình, căn giữa.
LAUNCH_WIDTH_FRACTION = 0.75
LAUNCH_HEIGHT_FRACTION = 0.78
# Kích thước tối thiểu để 3 cột còn thao tác được. Trên màn hình
# màn hình nhỏ, mức tối thiểu này vẫn giữ bố cục 3 cột dùng được.
MIN_WINDOW_WIDTH = 1024
MIN_WINDOW_HEIGHT = 600

# Bề ngang thiết kế tối thiểu của 3 cột: trái, giữa, phải.
COLUMN_DESIGN_MIN_WIDTHS = (270, 500, 350)
# Chế độ gọn (màn hình 13.3 inch): cột trái thu hẹp, cột giữa/phải
# nhường chỗ cho nhau thay vì ép tổng bề ngang cố định gây chồng chéo.
COMPACT_COLUMN_DESIGN_MIN_WIDTHS = (235, 430, 305)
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


def column_min_widths(
        scale: float, compact: bool = False) -> tuple[int, int, int]:
    """Bề ngang tối thiểu của 3 cột sau khi thu theo tỷ lệ giao diện.

    Tk grid ``minsize`` tính bằng pixel thật và không tự nhân với
    tỷ lệ của CustomTkinter, nên phải tự co các mốc này; nếu không,
    cửa sổ nhỏ sẽ bị 3 cột ép tràn/cắt nội dung.
    """
    widths = (COMPACT_COLUMN_DESIGN_MIN_WIDTHS if compact
              else COLUMN_DESIGN_MIN_WIDTHS)
    return tuple(
        max(int(round(width * scale)), 1)
        for width in widths
    )  # type: ignore[return-value]


@dataclass(frozen=True)
class ResponsiveMetrics:
    """Số đo bố cục suy ra từ cửa sổ thật, dùng chung cho UI + test."""

    scale: float
    compact: bool
    column_mins: tuple[int, int, int]
    outer_pad: int        # đệm hai bên của khung chính (mỗi bên)
    column_gap: int       # khoảng cách giữa các cột (mỗi khe)
    speaker_columns: int  # số thẻ người nói trên một hàng

    @property
    def columns_total(self) -> int:
        return (sum(self.column_mins) + 2 * self.outer_pad
                + 2 * self.column_gap)


def responsive_metrics(window_width: int,
                       window_height: int) -> ResponsiveMetrics:
    scale = compute_ui_scale(window_width, window_height)
    compact = is_compact(window_width, scale)
    return ResponsiveMetrics(
        scale=scale,
        compact=compact,
        column_mins=column_min_widths(scale, compact),
        outer_pad=8 if compact else 14,
        column_gap=6 if compact else 10,
        speaker_columns=3 if compact else 4,
    )


def compute_ui_layout(screen_width: int, screen_height: int) -> UiLayout:
    """Trả về cửa sổ khởi động 75% x 78% màn hình, căn giữa.

    screen_width/height là kích thước màn hình mà Tk báo cáo (đã tính
    phóng đại của Windows). Kích thước mục tiêu là 75% bề ngang, 78% bề cao,
    nhưng không nhỏ hơn 1024x600 và không vượt quá màn hình.
    """
    sw = max(int(screen_width), 640)
    sh = max(int(screen_height), 480)

    # Màn hình 13.3 inch (1366x768, hoặc 1920x1080 phóng 125/150%
    # thành 1536x864 / 1280x720 logic): cửa sổ 75% làm 3 cột bị
    # ép cắt chữ. Trên màn hình nhỏ mở gần kín màn hình (94% x 92%)
    # để đủ chỗ; màn hình lớn vẫn 75% x 78% như đã chọn.
    if sw <= 1600:
        width_fraction, height_fraction = 0.94, 0.92
    else:
        width_fraction = LAUNCH_WIDTH_FRACTION
        height_fraction = LAUNCH_HEIGHT_FRACTION
    min_width = min(MIN_WINDOW_WIDTH, sw)
    min_height = min(MIN_WINDOW_HEIGHT, sh)
    width = min(max(int(sw * width_fraction), min_width), sw)
    height = min(max(int(sh * height_fraction), min_height), sh)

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


def is_compact(window_width: int, scale: float) -> bool:
    """Chế độ gọn cho màn hình 13.3 inch: nhãn ngắn, huy hiệu rút gọn."""
    return window_width <= 1500 or scale < 0.85


def scaled_dialog_size(
    design_width: int, design_height: int,
    scale: float, screen_width: int, screen_height: int,
) -> tuple[int, int]:
    """Kích thước hộp thoại thu theo tỷ lệ, không vượt quá màn hình."""
    # Không nhân bề ngang với tỷ lệ: chữ đã co theo tỷ lệ, hộp thoại
    # giữ bề ngang thiết kế (chặn theo màn hình) để các dòng
    # wraplength cố định trong hộp thoại không tràn ra ngoài.
    width = min(int(design_width), int(screen_width * 0.94))
    height = min(int(design_height), int(screen_height * 0.92))
    return max(width, 320), max(height, 200)
