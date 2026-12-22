"""Tính kích thước cửa sổ khởi động và tỷ lệ giao diện.

Thiết kế gốc vẽ cho 1520x920. Khi khởi động, cửa sổ mở ở giữa màn
hình với kích thước mục tiêu bằng 75% bề ngang và 78% bề cao màn
hình, không phóng to tối đa. Để bố cục 3 cột vẫn dùng được, cửa sổ
có kích thước tối thiểu 1024x600; vì vậy trên màn hình nhỏ,
cửa sổ thực tế có thể lớn hơn tỷ lệ mục tiêu mỗi chiều. Nếu màn hình
nhỏ hơn cả kích thước tối thiểu thì cửa sổ vừa toàn bộ màn hình.

Tỷ lệ giao diện suy ra từ kích thước cửa sổ hiện tại (không phải
toàn màn hình), làm tròn xuống theo nấc 0.05 và chặn trong
[0.55, 1.0]. Riêng màn hình nhỏ 13.3 inch (logic <=1600px, kể cả
1920x1080 phóng 125/150%) tỷ lệ bị chặn trần 0.60-0.65: ở 0.75-0.85
như trước, tổng chiều cao cố định vượt vùng làm việc, chân giao diện
(hàng nút xuất + thanh trạng thái) bị thanh tác vụ che mất. Cửa sổ
khởi động trên màn hình nhỏ cũng trừ sẵn thanh tác vụ + thanh tiêu đề
Windows khỏi chiều cao khả dụng trước khi tính kích thước.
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

# Màn hình nhỏ 13.3 inch: trần tỷ lệ giao diện theo bề ngang logic.
# 1366x768 -> 0.60, 1536x864 (Full HD phóng 125%) -> 0.65.
SMALL_SCREEN_MAX_WIDTH = 1600
SMALL_SCALE_CAP = 0.65
SMALLER_SCALE_CAP = 0.60
SMALLER_SCREEN_MAX_WIDTH = 1400
# Chiều cao phải trừ khỏi màn hình nhỏ trước khi đặt cửa sổ:
# thanh tác vụ Windows (~48px) + thanh tiêu đề cửa sổ (~32px).
# Tk geometry là vùng client, không gồm thanh tiêu đề; không trừ
# thì đáy cửa sổ trượt xuống dưới thanh tác vụ và bị che.
WORK_AREA_RESERVE_HEIGHT = 80

# Ngân sách chiều cao cố định (px thiết kế, nhân tỷ lệ khi dùng):
# header + thẻ ghi âm + thẻ người nói + phần cố định của thẻ chép
# lời (đầu khung, chữ tạm, ghi chú, hàng xuất) + thanh trạng thái
# + đệm. Phần còn lại của cửa sổ dành cho khung chép lời cuộn.
FIXED_HEIGHT_BUDGET = {
    "header": 76,
    "record_card": 238,
    "speaker_card": 84,
    "transcript_fixed": 168,
    "footer": 44,
    "padding": 36,
}
# Khung chép lời tối thiểu còn đọc được (px thật, không nhân tỷ lệ).
TRANSCRIPT_MIN_HEIGHT = 110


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


def compute_ui_scale(window_width: int, window_height: int,
                     screen_width: int | None = None) -> float:
    """Tỷ lệ giao diện phù hợp với kích thước cửa sổ hiện tại.

    screen_width (bề ngang logic của màn hình) dùng để chặn trần
    tỷ lệ trên màn hình 13.3 inch: cửa sổ gần kín màn hình nhỏ mà
    tỷ lệ 0.75-0.85 thì giao diện vẫn quá to, chân bị che. Không
    truyền screen_width thì suy từ bề ngang cửa sổ.
    """
    width = max(int(window_width), 1)
    height = max(int(window_height), 1)
    raw = min(width / DESIGN_WIDTH, height / DESIGN_HEIGHT)
    scale = math.floor(raw / 0.05) * 0.05
    scale = min(MAX_SCALE, max(MIN_SCALE, scale))
    reference = int(screen_width) if screen_width else width
    if reference <= SMALLER_SCREEN_MAX_WIDTH:
        scale = min(scale, SMALLER_SCALE_CAP)
    elif reference <= SMALL_SCREEN_MAX_WIDTH:
        scale = min(scale, SMALL_SCALE_CAP)
    return round(max(MIN_SCALE, scale), 2)


def fixed_height_total(scale: float) -> int:
    """Tổng chiều cao cố định (px thật) ở tỷ lệ giao diện cho trước."""
    return int(round(sum(FIXED_HEIGHT_BUDGET.values()) * scale))


def content_fits_height(window_height: int, scale: float) -> bool:
    """Chiều cao cố định + khung chép lời tối thiểu vừa cửa sổ?"""
    return (fixed_height_total(scale) + TRANSCRIPT_MIN_HEIGHT
            <= int(window_height))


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


def responsive_metrics(window_width: int, window_height: int,
                       screen_width: int | None = None
                       ) -> ResponsiveMetrics:
    scale = compute_ui_scale(window_width, window_height, screen_width)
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
    # ép cắt chữ nên mở rộng gần kín bề ngang (94%). Chiều cao tính
    # trên vùng làm việc đã trừ thanh tác vụ + thanh tiêu đề, và
    # chừa thêm một khoảng đệm đáy: trước đây lấy 92% toàn màn
    # hình nên đáy cửa sổ (hàng xuất file, thanh trạng thái) trượt
    # xuống dưới thanh tác vụ, bị che mất. Màn hình lớn vẫn
    # 75% x 78% như đã chọn.
    if sw <= SMALL_SCREEN_MAX_WIDTH:
        work_height = max(sh - WORK_AREA_RESERVE_HEIGHT, 480)
        width = min(max(int(sw * 0.94), min(MIN_WINDOW_WIDTH, sw)), sw)
        height = min(int(work_height * 0.97), work_height)
        x = max((sw - width) // 2, 0)
        y = max((work_height - height) // 2, 0)
        return UiLayout(
            scale=compute_ui_scale(width, height, sw),
            width=width,
            height=height,
            x=x,
            y=y,
            min_width=min(MIN_WINDOW_WIDTH, sw),
            min_height=min(MIN_WINDOW_HEIGHT, height),
            maximized=False,
        )
    width_fraction = LAUNCH_WIDTH_FRACTION
    height_fraction = LAUNCH_HEIGHT_FRACTION
    min_width = min(MIN_WINDOW_WIDTH, sw)
    min_height = min(MIN_WINDOW_HEIGHT, sh)
    width = min(max(int(sw * width_fraction), min_width), sw)
    height = min(max(int(sh * height_fraction), min_height), sh)

    x = max((sw - width) // 2, 0)
    y = max((sh - height) // 2, 0)
    return UiLayout(
        scale=compute_ui_scale(width, height, sw),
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
