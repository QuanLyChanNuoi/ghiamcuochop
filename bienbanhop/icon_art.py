"""Vẽ icon ứng dụng Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi bằng Pillow.

Icon được sinh ra lúc đóng gói (PyInstaller spec) và lúc app khởi động
để gắn cho file exe, bộ cài đặt và cửa sổ ứng dụng, nên repo không cần
chứa file nhị phân. Thiết kế: micro vàng trên nền xanh navy gradient,
sóng âm hai bên và dấu tích xanh lá tượng trưng biên bản hoàn thành.
"""
from __future__ import annotations

import math
import os


def _lerp(a: tuple, b: tuple, t: float) -> tuple:
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _gradient(size: int, stops: list[tuple[float, tuple]]):
    """Gradient chéo nhiều điểm màu."""
    from PIL import Image

    small = 64  # gradient mượt vẫn đủ, vẽ nhanh gấp ~16 lần
    img = Image.new("RGB", (small, small))
    pixels = img.load()
    for y in range(small):
        for x in range(small):
            t = (x + y) / (2 * (small - 1))
            for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
                if t0 <= t <= t1:
                    pixels[x, y] = _lerp(c0, c1, (t - t0) / max(t1 - t0, 1e-6))
                    break
            else:
                pixels[x, y] = stops[-1][1]
    return img.resize((size, size), Image.BICUBIC)


def _sparkle(draw, cx: float, cy: float, radius: float, color) -> None:
    points = []
    for i in range(8):
        angle = math.pi / 4 * i - math.pi / 2
        r = radius if i % 2 == 0 else radius * 0.32
        points.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    draw.polygon(points, fill=color)


def draw_icon(size: int = 1024):
    """Trả về ảnh icon RGBA kích thước `size` x `size`."""
    from PIL import Image, ImageDraw, ImageFilter

    scale = 2  # vẽ lớn gấp đôi rồi thu nhỏ cho mượt cạnh
    s = size * scale
    u = s / 1024.0  # đơn vị thiết kế

    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # Nền bo góc gradient navy -> xanh dương -> tím
    background = _gradient(
        s,
        [
            (0.0, (7, 24, 64)),
            (0.45, (23, 78, 196)),
            (0.78, (37, 99, 235)),
            (1.0, (124, 58, 237)),
        ],
    ).convert("RGBA")
    mask = Image.new("L", (s, s), 0)
    mask_draw = ImageDraw.Draw(mask)
    inset = 36 * u
    mask_draw.rounded_rectangle(
        [inset, inset, s - inset, s - inset], radius=225 * u, fill=255)
    canvas.paste(background, (0, 0), mask)

    draw = ImageDraw.Draw(canvas, "RGBA")
    # Viền vàng mảnh + vệt sáng phía trên
    draw.rounded_rectangle(
        [inset + 6 * u, inset + 6 * u, s - inset - 6 * u, s - inset - 6 * u],
        radius=218 * u, outline=(250, 204, 21, 210), width=int(7 * u))
    # Vệt sáng mỏng phía trên (vẽ trên lớp riêng rồi chồng mờ)
    sheen = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).rounded_rectangle(
        [inset + 30 * u, inset + 30 * u, s - inset - 30 * u, 360 * u],
        radius=170 * u, fill=(255, 255, 255, 34))
    canvas.alpha_composite(sheen.filter(ImageFilter.GaussianBlur(28 * u)))
    draw = ImageDraw.Draw(canvas, "RGBA")

    cx = s / 2

    # Sóng âm hai bên micro
    for side in (-1, 1):
        for i, (radius, alpha, width) in enumerate(
                [(300, 235, 30), (392, 165, 26), (484, 95, 22)]):
            bbox = [cx - radius * u, 500 * u - radius * u,
                    cx + radius * u, 500 * u + radius * u]
            if side < 0:
                start, end = 128, 232
            else:
                start, end = -52, 52
            draw.arc(bbox, start=start, end=end,
                     fill=(125, 211, 252, alpha), width=int(width * u))

    # Hào quang sau micro
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        [cx - 235 * u, 150 * u, cx + 235 * u, 760 * u],
        fill=(251, 191, 36, 58))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(80 * u)))
    draw = ImageDraw.Draw(canvas, "RGBA")

    # Thân micro vàng gradient
    mic_w, mic_top, mic_bottom = 250 * u, 168 * u, 618 * u
    mic = _gradient(
        int(mic_w), [(0.0, (253, 224, 71)), (0.55, (245, 158, 11)),
                     (1.0, (217, 119, 6))]).convert("RGBA")
    mic = mic.resize((int(mic_w), int(mic_bottom - mic_top)))
    mic_mask = Image.new("L", mic.size, 0)
    ImageDraw.Draw(mic_mask).rounded_rectangle(
        [0, 0, mic.size[0], mic.size[1]], radius=mic_w / 2, fill=255)
    canvas.paste(mic, (int(cx - mic_w / 2), int(mic_top)), mic_mask)
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.rounded_rectangle(
        [cx - mic_w / 2, mic_top, cx + mic_w / 2, mic_bottom],
        radius=mic_w / 2, outline=(146, 64, 14, 160), width=int(6 * u))
    # Lưới micro
    for i in range(5):
        y = mic_top + (86 + i * 62) * u
        draw.line([cx - 78 * u, y, cx + 78 * u, y],
                  fill=(120, 53, 15, 175), width=int(17 * u))
    draw.line([cx - 58 * u, mic_top + 74 * u, cx - 58 * u, mic_top + 360 * u],
              fill=(255, 255, 255, 80), width=int(13 * u))

    # Vòng đỡ micro + chân đế
    draw.arc(
        [cx - 215 * u, 330 * u, cx + 215 * u, 760 * u],
        start=18, end=162, fill=(248, 250, 252, 255), width=int(34 * u))
    draw.line([cx, 742 * u, cx, 842 * u],
              fill=(248, 250, 252, 255), width=int(36 * u))
    draw.rounded_rectangle(
        [cx - 150 * u, 842 * u, cx + 150 * u, 884 * u],
        radius=21 * u, fill=(248, 250, 252, 255))

    # Huy hiệu dấu tích: biên bản hoàn thành
    badge_cx, badge_cy, badge_r = 772 * u, 772 * u, 128 * u
    draw.ellipse(
        [badge_cx - badge_r - 12 * u, badge_cy - badge_r - 12 * u,
         badge_cx + badge_r + 12 * u, badge_cy + badge_r + 12 * u],
        fill=(248, 250, 252, 255))
    draw.ellipse(
        [badge_cx - badge_r, badge_cy - badge_r,
         badge_cx + badge_r, badge_cy + badge_r],
        fill=(22, 163, 74, 255))
    draw.line(
        [(badge_cx - 58 * u, badge_cy + 2 * u),
         (badge_cx - 16 * u, badge_cy + 48 * u),
         (badge_cx + 66 * u, badge_cy - 52 * u)],
        fill=(255, 255, 255, 255), width=int(34 * u), joint="curve")

    # Tia sáng VIP
    _sparkle(draw, 782 * u, 212 * u, 58 * u, (253, 224, 71, 255))
    _sparkle(draw, 872 * u, 330 * u, 34 * u, (255, 255, 255, 220))
    _sparkle(draw, 196 * u, 238 * u, 36 * u, (191, 219, 254, 220))

    return canvas.resize((size, size), Image.LANCZOS)


def _dib_entry(image) -> bytes:
    """Mã hóa một cỡ icon thành DIB (BMP) đúng chuẩn ICO cổ điển.

    Inno Setup và một số công cụ Windows cũ từ chối file ICO nén PNG ở
    các cỡ nhỏ hơn 256, nên chỉ cỡ 256 mới dùng PNG, còn lại dùng DIB.
    """
    import struct

    width, height = image.size
    pixels = image.convert("RGBA").load()
    rows = []
    for y in range(height - 1, -1, -1):  # DIB lưu từ dưới lên
        row = bytearray()
        for x in range(width):
            r, g, b, a = pixels[x, y]
            row += bytes((b, g, r, a))
        rows.append(bytes(row))
    xor_mask = b"".join(rows)
    # Mặt nạ AND 1-bit, mỗi hàng đệm tới bội số 4 byte; để 0 vì đã có alpha.
    mask_row = ((width + 31) // 32) * 4
    and_mask = b"\x00" * mask_row * height
    header = struct.pack(
        "<IiiHHIIiiII", 40, width, height * 2, 1, 32, 0,
        len(xor_mask) + len(and_mask), 0, 0, 0, 0)
    return header + xor_mask + and_mask


def _write_ico(image, path: str) -> None:
    import io
    import struct

    from PIL import Image

    sizes = [16, 24, 32, 48, 64, 128, 256]
    entries = []
    for size in sizes:
        resized = image.resize((size, size), Image.LANCZOS)
        if size == 256:
            buffer = io.BytesIO()
            resized.save(buffer, format="PNG")
            entries.append((size, buffer.getvalue()))
        else:
            entries.append((size, _dib_entry(resized)))
    offset = 6 + 16 * len(entries)
    with open(path, "wb") as handle:
        handle.write(struct.pack("<HHH", 0, 1, len(entries)))
        for size, data in entries:
            handle.write(struct.pack(
                "<BBBBHHII",
                0 if size == 256 else size,
                0 if size == 256 else size,
                0, 0, 1, 32, len(data), offset))
            offset += len(data)
        for _size, data in entries:
            handle.write(data)


def save_icon_files(directory: str) -> tuple[str, str]:
    """Sinh icon.ico (nhiều kích thước) và icon.png vào thư mục chỉ định."""
    os.makedirs(directory, exist_ok=True)
    image = draw_icon(1024)
    png_path = os.path.join(directory, "icon.png")
    ico_path = os.path.join(directory, "icon.ico")
    image.save(png_path)
    _write_ico(image, ico_path)
    return ico_path, png_path


if __name__ == "__main__":
    ico, png = save_icon_files(os.path.join(os.getcwd(), "assets"))
    print(f"Đã tạo {ico} và {png}")


def draw_mic(size: int = 256, state: str = "idle"):
    """Micro vàng VIP trên nền trong suốt cho tiêu đề/nút ghi âm.

    Vẽ bằng Pillow thay emoji 🎙 (font thiếu glyph hiện ô vuông)
    và thay ký tự ●/■. state: idle=vàng, recording=đỏ ấm,
    paused=hổ phách.
    """
    from PIL import Image, ImageDraw, ImageFilter

    palettes = {
        "idle": ((253, 224, 71), (245, 158, 11), (217, 119, 6)),
        "recording": ((254, 202, 202), (248, 113, 113), (220, 38, 38)),
        "paused": ((254, 243, 199), (251, 191, 36), (217, 119, 6)),
    }
    top, mid, bottom = palettes.get(state, palettes["idle"])
    scale = 2
    s = size * scale
    u = s / 1024.0
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    cx = s / 2
    # Hào quang tím nhẹ phía sau
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(
        [cx - 330 * u, 90 * u, cx + 330 * u, 830 * u],
        fill=(124, 92, 252, 70))
    canvas.alpha_composite(glow.filter(ImageFilter.GaussianBlur(70 * u)))
    # Sóng âm hai bên
    draw = ImageDraw.Draw(canvas, "RGBA")
    for side in (-1, 1):
        for radius, alpha, width in ((330, 220, 34), (430, 130, 28)):
            bbox = [cx - radius * u, 470 * u - radius * u,
                    cx + radius * u, 470 * u + radius * u]
            start, end = (135, 225) if side < 0 else (-45, 45)
            draw.arc(bbox, start=start, end=end,
                     fill=(45, 212, 191, alpha), width=int(width * u))
    # Thân micro gradient
    mic_w, mic_top, mic_bottom = 300 * u, 110 * u, 640 * u
    mic = _gradient(int(mic_w),
                    [(0.0, top), (0.55, mid), (1.0, bottom)]).convert("RGBA")
    mic = mic.resize((int(mic_w), int(mic_bottom - mic_top)))
    mask = Image.new("L", mic.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, mic.size[0], mic.size[1]], radius=mic_w / 2, fill=255)
    canvas.paste(mic, (int(cx - mic_w / 2), int(mic_top)), mask)
    draw = ImageDraw.Draw(canvas, "RGBA")
    draw.rounded_rectangle(
        [cx - mic_w / 2, mic_top, cx + mic_w / 2, mic_bottom],
        radius=mic_w / 2, outline=(120, 53, 15, 170), width=int(8 * u))
    for i in range(5):
        y = mic_top + (100 + i * 72) * u
        draw.line([cx - 92 * u, y, cx + 92 * u, y],
                  fill=(120, 53, 15, 180), width=int(20 * u))
    draw.line([cx - 70 * u, mic_top + 84 * u, cx - 70 * u,
               mic_top + 420 * u],
              fill=(255, 255, 255, 90), width=int(15 * u))
    # Vòng đỡ + chân đế trắng
    draw.arc([cx - 255 * u, 330 * u, cx + 255 * u, 790 * u],
             start=18, end=162, fill=(248, 250, 252, 255),
             width=int(40 * u))
    draw.line([cx, 772 * u, cx, 884 * u],
              fill=(248, 250, 252, 255), width=int(42 * u))
    draw.rounded_rectangle(
        [cx - 175 * u, 884 * u, cx + 175 * u, 932 * u],
        radius=24 * u, fill=(248, 250, 252, 255))
    _sparkle(draw, 800 * u, 190 * u, 52 * u, (253, 224, 71, 255))
    return canvas.resize((size, size), Image.LANCZOS)
