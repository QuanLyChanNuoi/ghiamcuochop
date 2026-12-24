"""Tính kích thước cửa sổ khởi động và tỷ lệ giao diện.

Nguyễn dùng màn hình từ 10 inch đến 32 inch, nên bố cục không dựa
vào inch vật lý (Tk chỉ thấy độ phân giải logic sau phóng đại của
Windows) mà dùng các đường cong liên tục theo độ phân giải logic:

- Bề ngang cửa sổ: gần kín vùng làm việc ở màn hình nhỏ
  (1024-1600px logic, gồm 10 inch và 13.3 inch phóng 125/150%),
  giảm dần về 75% ở Full HD trở lên, chặn tối đa 2400px trên 4K.
- Chiều cao cửa sổ: tính trên vùng làm việc đã trừ thanh tác vụ +
  thanh tiêu đề Windows ở MỌI cỡ màn hình, nên chân giao diện
  (ô ghi chú, hàng nút xuất, thanh trạng thái) không bị che.
- Tỷ lệ giao diện: suy ra từ cửa sổ, chặn trần theo đường cong
  0.55 (1024px) -> 0.60 (1280-1400px) -> 0.65 (1536px) ->
  0.90-0.95 (Full HD) -> 1.10 (2K) -> 1.15 (4K), để chữ đọc
  được trên màn hình 32 inch mà không phình quá khổ trên 10 inch.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

DESIGN_WIDTH = 1520
DESIGN_HEIGHT = 920
MIN_SCALE = 0.55
MAX_SCALE = 1.25

# Nguyễn yêu cầu chữ lớn hơn 2 size trên mọi màn hình: mọi cỡ chữ
# thiết kế trong ui.py cộng thêm hằng số này (qua _font/_tk_font).
FONT_SIZE_BONUS = 2
# Người dùng tự chỉnh cỡ giao diện trong Cài đặt (mục 5), nhân vào
# tỷ lệ tự thích ứng theo màn hình ở trên: 85% nhỏ gọn, 100% mặc
# định (đã gồm chữ +2 size), 115% lớn, 130% rất lớn cho mắt kém
# hoặc màn hình 32 inch ngồi xa. Giá trị lưu trong settings.ui_scale.
UI_SCALE_PRESETS = (0.85, 1.0, 1.15, 1.30)
DEFAULT_USER_UI_SCALE = 1.0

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

# Trần tỷ lệ giao diện theo bề ngang logic của màn hình, nội suy
# tuyến tính giữa các mốc (đường cong liên tục 10 -> 32 inch).
SCALE_CAP_ANCHORS = (
    (1024, 0.55),   # 10 inch 1024x600
    (1280, 0.60),   # 10 inch 1280x800 / 13.3 inch phóng 150%
    (1400, 0.60),   # 13.3 inch 1366x768
    (1536, 0.66),   # Full HD phóng 125%
    (1920, 1.00),   # 15.6-24 inch Full HD
    (2560, 1.14),   # 24-32 inch 2K
    (3840, 1.25),   # 32 inch 4K
)
SMALL_SCREEN_MAX_WIDTH = 1600
# Tỷ lệ bề ngang cửa sổ / màn hình theo bề ngang logic.
WIDTH_FRACTION_ANCHORS = (
    (1024, 1.00), (1280, 0.94), (1600, 0.94),
    (1920, 0.75), (3840, 0.75),
)
# Tỷ lệ chiều cao cửa sổ / vùng làm việc theo chiều cao logic.
# 1080 -> 842px và 1440 -> 1123px, đúng 78% toàn màn hình như cũ.
HEIGHT_FRACTION_ANCHORS = (
    (600, 0.97), (900, 0.97), (1080, 0.842),
    (1440, 0.826), (2160, 0.826),
)
# Cửa sổ không phình vô hạn trên 4K: chặn 2400x1350, căn giữa.
MAX_WINDOW_WIDTH = 2400
MAX_WINDOW_HEIGHT = 1350
# Chiều cao phải trừ khỏi màn hình nhỏ trước khi đặt cửa sổ:
# thanh tác vụ Windows (~48px) + thanh tiêu đề cửa sổ (~32px).
# Tk geometry là vùng client, không gồm thanh tiêu đề; không trừ
# thì đáy cửa sổ trượt xuống dưới thanh tác vụ và bị che.
WORK_AREA_RESERVE_HEIGHT = 80

# Ngân sách chiều cao cố định (px thiết kế, nhân tỷ lệ khi dùng):
# header + thẻ ghi âm + thẻ người nói + phần cố định của thẻ chép
# lời (đầu khung, chữ tạm, ghi chú, hàng xuất) + thanh trạng thái
# + đệm. Phần còn lại của cửa sổ dành cho khung chép lời cuộn.
# Đo từ render thật (1024x600, cỡ Rất lớn 130%): phần cố định
# chiếm ~426px ở tỷ lệ 0.72, khung chép lời còn 94px nhìn thấy.
FIXED_HEIGHT_BUDGET = {
    "header": 72,
    "record_card": 212,
    "speaker_card": 76,
    "transcript_fixed": 162,
    "footer": 46,
    "padding": 36,
}
# Khung chép lời tối thiểu còn đọc được (px thật, không nhân tỷ lệ).
TRANSCRIPT_MIN_HEIGHT = 85  # render 1024x600 cỡ 130% còn 94px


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


def _interpolate(anchors, value: float) -> float:
    """Nội suy tuyến tính giữa các mốc (x, y), chặn hai đầu."""
    if value <= anchors[0][0]:
        return anchors[0][1]
    if value >= anchors[-1][0]:
        return anchors[-1][1]
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if x0 <= value <= x1:
            return y0 + (y1 - y0) * (value - x0) / (x1 - x0)
    return anchors[-1][1]  # không tới được


def scale_cap_for_screen(screen_width: int) -> float:
    """Trần tỷ lệ giao diện theo bề ngang logic, làm tròn xuống 0.05."""
    cap = _interpolate(SCALE_CAP_ANCHORS, max(int(screen_width), 1))
    return round(math.floor(cap / 0.02 + 1e-9) * 0.02, 2)


def clamp_user_ui_scale(value) -> float:
    """Chuẩn hóa hệ số cỡ giao diện người dùng về một mốc preset.

    Giá trị lạ/thiếu trong settings.json cũ -> 100% mặc định; giá trị
    gần một mốc thì snap về mốc đó để Cài đặt hiện đúng lựa chọn.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return DEFAULT_USER_UI_SCALE
    return min(UI_SCALE_PRESETS, key=lambda preset: abs(preset - number))


def font_design_size(size: int) -> int:
    """Cỡ chữ thiết kế sau khi cộng +2 size theo yêu cầu của Nguyễn."""
    return int(size) + FONT_SIZE_BONUS


def effective_font_size(size: int, scale: float) -> float:
    """Cỡ chữ thật (pt) của widget CustomTkinter ở tỷ lệ cho trước."""
    return font_design_size(size) * float(scale)


def tk_font_size(size: int, scale: float) -> int:
    """Cỡ chữ thật cho widget Tk thuần (hàng chép lời, thống kê).

    Widget Tk không tự nhân tỷ lệ như CustomTkinter nên tự tính:
    cỡ thiết kế đã +2 size nhân tỷ lệ, làm tròn lên và tối thiểu 9pt
    để trên màn hình 10-13.3 inch chữ chép lời vẫn lớn hơn bản cũ
    (12 -> 9pt ở tỷ lệ 0.60, bản cũ bị sàn 8pt chặn).
    """
    return max(math.ceil(font_design_size(size) * float(scale)), 10)


def compute_ui_scale(window_width: int, window_height: int,
                     screen_width: int | None = None,
                     user_scale: float = DEFAULT_USER_UI_SCALE) -> float:
    """Tỷ lệ giao diện phù hợp với kích thước cửa sổ hiện tại.

    screen_width (bề ngang logic của màn hình) chặn trần tỷ lệ theo
    đường cong liên tục: màn hình nhỏ cửa sổ gần kín mà tỷ lệ cao
    thì chân giao diện bị che; màn hình 2K/4K tỷ lệ lên 1.10-1.15
    cho chữ đọc được. Không truyền thì suy từ bề ngang cửa sổ.
    """
    width = max(int(window_width), 1)
    height = max(int(window_height), 1)
    raw = min(width / DESIGN_WIDTH, height / DESIGN_HEIGHT)
    scale = math.floor(raw / 0.02 + 1e-9) * 0.02
    scale = min(MAX_SCALE, max(MIN_SCALE, scale))
    reference = int(screen_width) if screen_width else width
    scale = min(scale, scale_cap_for_screen(reference))
    # Hệ số người dùng nhân sau cùng: chọn 130% trên 13.3 inch thì
    # tỷ lệ 0.60 -> 0.78 (chữ to rõ), chọn 85% thì thu gọn lại.
    # Sàn/trần nới theo hệ số để lựa chọn luôn có tác dụng thật.
    factor = clamp_user_ui_scale(user_scale)
    return round(min(MAX_SCALE * factor,
                     max(MIN_SCALE * factor, scale * factor)), 2)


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
                       screen_width: int | None = None,
                       user_scale: float = DEFAULT_USER_UI_SCALE
                       ) -> ResponsiveMetrics:
    scale = compute_ui_scale(window_width, window_height, screen_width,
                             user_scale)
    compact = is_compact(window_width, scale)
    return ResponsiveMetrics(
        scale=scale,
        compact=compact,
        column_mins=column_min_widths(scale, compact),
        outer_pad=8 if compact else 14,
        column_gap=6 if compact else 10,
        speaker_columns=3 if compact else 4,
    )


def compute_ui_layout(screen_width: int, screen_height: int,
                      user_scale: float = DEFAULT_USER_UI_SCALE
                      ) -> UiLayout:
    """Cửa sổ khởi động căn giữa, thích ứng 10 -> 32 inch.

    screen_width/height là kích thước màn hình Tk báo cáo (đã tính
    phóng đại Windows). Bề ngang/chiều cao lấy theo đường cong liên
    tục, chiều cao luôn tính trên vùng làm việc đã trừ thanh tác vụ
    + thanh tiêu đề, và chặn tối đa 2400x1350 trên màn hình 4K.
    """
    sw = max(int(screen_width), 640)
    sh = max(int(screen_height), 480)
    work_height = max(sh - WORK_AREA_RESERVE_HEIGHT, 400)

    width = int(sw * _interpolate(WIDTH_FRACTION_ANCHORS, sw))
    width = min(max(width, min(MIN_WINDOW_WIDTH, sw)),
                MAX_WINDOW_WIDTH, sw)
    height = int(work_height
                 * _interpolate(HEIGHT_FRACTION_ANCHORS, sh))
    height = min(max(height, min(MIN_WINDOW_HEIGHT, work_height)),
                 MAX_WINDOW_HEIGHT, work_height)

    # Cửa sổ giữ nguyên kích thước theo màn hình ở mọi hệ số người
    # dùng: chỉ chữ/widget bên trong phóng to/thu nhỏ. Cửa sổ lớn
    # thêm sẽ làm tỷ lệ suy ra từ cửa sổ tăng theo, nhân đôi hệ số
    # và cắt chân giao diện (render 1920x1080 cỡ 130%).
    x = max((sw - width) // 2, 0)
    y = max((work_height - height) // 2, 0)
    return UiLayout(
        scale=compute_ui_scale(width, height, sw, user_scale),
        width=width,
        height=height,
        x=x,
        y=y,
        min_width=min(MIN_WINDOW_WIDTH, width),
        min_height=min(MIN_WINDOW_HEIGHT, height),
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
    grow = max(1.0, min(scale, MAX_SCALE))
    width = min(int(design_width * grow), int(screen_width * 0.94))
    height = min(int(design_height * grow), int(screen_height * 0.92))
    return max(width, 320), max(height, 200)
