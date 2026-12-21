"""Viết lại biên bản bằng AI (Gemini) — tính năng tùy chọn, mặc định tắt.

Chỉ chạy khi người dùng tự nhập khóa API của mình, bật tính năng và bấm
nút. Nội dung transcript khi đó được gửi tới Google; giao diện luôn hỏi
xác nhận trước. Mọi tính năng còn lại của app chạy hoàn toàn cục bộ.
"""
from __future__ import annotations

import json
import ssl
import urllib.request

from .minutes import TEMPLATES, build_live_minutes
from .models import Meeting, format_clock

_API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


def build_prompt(meeting: Meeting, organization: str) -> str:
    template = TEMPLATES.get(meeting.template, TEMPLATES["giao_ban"])
    live = build_live_minutes(meeting)
    transcript = "\n".join(
        f"[{format_clock(seg.start)}] {seg.speaker}: {seg.text}"
        for seg in meeting.speech_segments
    )
    actions = "\n".join(
        f"- {a.text} (người thực hiện: {a.assignee or 'chưa rõ'}; "
        f"thời hạn: {a.deadline or 'chưa rõ'})"
        for a in live.actions
    )
    return (
        "Bạn là thư ký cuộc họp chuyên nghiệp tại cơ quan hành chính Việt Nam. "
        f"Hãy viết {template['label'].lower()} hoàn chỉnh, đúng thể thức văn bản "
        "hành chính, từ bản chép lời dưới đây.\n"
        "Yêu cầu bắt buộc:\n"
        "- Giữ nguyên mọi số liệu, tên riêng, ngày tháng; tuyệt đối không bịa "
        "thêm thông tin không có trong bản chép lời.\n"
        "- Sửa lỗi chính tả do nhận diện giọng nói, viết lại câu cho mạch lạc, "
        "trang trọng nhưng không đổi ý người phát biểu.\n"
        "- Cấu trúc: thông tin cuộc họp; diễn biến và ý kiến phát biểu theo "
        "từng người/từng nội dung; kết luận và các nội dung đã thống nhất; "
        "phân công thực hiện (nội dung, người thực hiện, thời hạn); khó khăn, "
        "vướng mắc, kiến nghị; chữ ký thư ký và chủ trì.\n"
        "- Chỉ trả về nội dung biên bản, không giải thích thêm.\n\n"
        f"Cơ quan: {organization}\n"
        f"Tên cuộc họp: {meeting.title}\n"
        f"Địa điểm: {meeting.location}\n"
        f"Chủ trì: {meeting.chair}\n"
        f"Thư ký: {meeting.secretary}\n"
        f"Thành phần: {', '.join(meeting.participants)}\n"
        f"Chương trình: {'; '.join(meeting.agenda)}\n\n"
        f"Việc cần làm đã bóc tách sơ bộ:\n{actions or '- (chưa có)'}\n\n"
        f"Bản chép lời:\n{transcript}"
    )


def rewrite_minutes_with_gemini(
    meeting: Meeting,
    organization: str,
    api_key: str,
    model: str = "gemini-2.5-flash",
    timeout: int = 90,
) -> str:
    if not api_key.strip():
        raise ValueError("Chưa nhập khóa API Gemini trong Cài đặt.")
    if not meeting.speech_segments:
        raise ValueError("Chưa có nội dung phát biểu để viết biên bản.")
    payload = {
        "contents": [{"parts": [{"text": build_prompt(meeting, organization)}]}],
        "generationConfig": {"temperature": 0.2},
    }
    request = urllib.request.Request(
        f"{_API_ROOT}/{model}:generateContent",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key.strip(),
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout, context=ssl.create_default_context(cafile=__import__("certifi").where())) as response:
        data = json.loads(response.read().decode("utf-8"))
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(part.get("text", "") for part in parts).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Gemini không trả về nội dung biên bản.") from exc
    if not text:
        raise ValueError("Gemini trả về nội dung trống.")
    return text
