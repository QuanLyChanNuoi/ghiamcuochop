"""Viết lại biên bản bằng AI (Gemini) — tính năng tùy chọn, mặc định tắt.

Chỉ chạy khi người dùng tự nhập khóa API của mình, bật tính năng và bấm
nút. Nội dung transcript khi đó được gửi tới Google; giao diện luôn hỏi
xác nhận trước. Mọi tính năng còn lại của app chạy hoàn toàn cục bộ.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import gemini_models
from .minutes import TEMPLATES, build_incremental_prompt, build_live_minutes
from .models import Meeting

_API_ROOT = "https://generativelanguage.googleapis.com/v1beta/models"


def build_prompt(meeting: Meeting, organization: str) -> str:
    template = TEMPLATES.get(meeting.template, TEMPLATES["giao_ban"])
    live = build_live_minutes(meeting)
    transcript = "\n".join(
        f"{seg.speaker}: {seg.text}"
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
        "- TÓM TẮT, không chép nguyên văn bản chép lời: diễn biến là các ý "
        "chính đã chắt lọc, tối đa khoảng 1/3 bản chép lời, văn phong hành "
        "chính trang trọng, mạch lạc.\n"
        "- Giữ nguyên chính xác mọi số liệu, tên riêng, ngày tháng, số hiệu "
        "văn bản; tuyệt đối không bịa thêm thông tin không có trong bản "
        "chép lời, không suy diễn ngoài nội dung đã nói.\n"
        "- Bỏ từ đệm, câu lặp; sửa lỗi chính tả do nhận diện giọng nói "
        "nhưng không đổi ý người phát biểu. Không ghi mốc thời gian dạng "
        "[00:12] trong biên bản.\n"
        "- Cấu trúc: thông tin cuộc họp; diễn biến gồm \"1. Tóm tắt nội "
        "dung chính\" (gạch đầu dòng các ý chính) và \"2. Ý kiến phát "
        "biểu\" (mỗi người một mục duy nhất dạng \"- Tên người nói: ý kiến "
        "đã tóm tắt cô đọng\", gộp mọi lượt phát biểu của cùng một người); "
        "kết luận và phân công thực hiện; khó khăn, vướng mắc, kiến nghị; "
        "chữ ký thư ký và chủ trì.\n"
        "- Kết luận và phân công CHỈ ghi khi cuộc họp thật sự nêu rõ (chủ "
        "trì kết luận, thống nhất, giao việc cụ thể); không tự suy ra từ ý "
        "kiến thảo luận. Không có thì ghi \"(chưa ghi nhận)\".\n"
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


def build_incremental_gemini_prompt(meeting: Meeting, organization: str,
                                    current_minutes: str,
                                    new_segments) -> str:
    """Prompt tăng dần cho Gemini: biên bản hiện tại + câu mới nhất."""
    new_text = "\n".join(
        f"{seg.speaker}: {seg.text}" for seg in new_segments)
    return (
        build_incremental_prompt(meeting, current_minutes, new_text)
        + "\nTrả về TOÀN BỘ biên bản đã cập nhật (đủ thể thức, gồm "
          "thông tin cuộc họp, diễn biến, kết luận/phân công, chữ ký "
          "thư ký và chủ trì), không chỉ phần mới. Cơ quan: "
        + organization)


def _google_error_detail(exc: Exception) -> str:
    """Rút thông báo lỗi của Google (nếu có) cho dễ hiểu."""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            data = json.loads(exc.read().decode("utf-8"))
            message = str(data.get("error", {}).get("message") or "")
            if message:
                return f"HTTP {exc.code}: {message}"
        except Exception:
            pass
        return f"HTTP {exc.code}"
    return str(exc)


def _rewrite_once(prompt: str, api_key: str, model: str,
                  timeout: int, opener=None) -> str:
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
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
    open_fn = opener or (
        lambda req, timeout=timeout: urllib.request.urlopen(
            req, timeout=timeout, context=gemini_models.ssl_context()))
    with open_fn(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    try:
        parts = data["candidates"][0]["content"]["parts"]
        text = "".join(part.get("text", "") for part in parts).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Gemini không trả về nội dung biên bản.") from exc
    if not text:
        raise ValueError("Gemini trả về nội dung trống.")
    return text


def _rewrite_once_via_proxy(prompt: str, proxy_url: str,
                            proxy_token: str, model: str,
                            timeout: int, opener=None,
                            client_id: str = "") -> tuple[str, str]:
    """Viết lại qua Gemini dùng chung trên máy chủ trung gian.

    Trả (văn bản, mô hình máy chủ đã dùng). Khóa Gemini thật không
    bao giờ xuống app; app chỉ gửi mã truy cập chung.
    """
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {proxy_token.strip()}",
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/131.0.0.0 Safari/537.36 "
                       "TroLyBienBanHop/1.0"),
    }
    if client_id:
        headers["X-Client-Id"] = client_id
    request = urllib.request.Request(
        proxy_url.rstrip("/") + "/gemini/rewrite",
        data=json.dumps({"prompt": prompt, "model": model}).encode(
            "utf-8"),
        headers=headers, method="POST")
    open_fn = opener or (
        lambda req, timeout=timeout: urllib.request.urlopen(
            req, timeout=timeout, context=gemini_models.ssl_context()))
    with open_fn(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    text = str(data.get("text") or "").strip()
    if not text:
        raise ValueError("Gemini dùng chung không trả về nội dung.")
    return text, str(data.get("model") or model)


def rewrite_minutes_with_gemini(
    meeting: Meeting,
    organization: str,
    api_key: str,
    model: str = gemini_models.AUTO,
    timeout: int = 90,
    opener=None,
    on_model_used=None,
    cache_path: str | None = None,
    current_minutes: str = "",
    new_segments=None,
    proxy_url: str = "",
    proxy_token: str = "",
    client_id: str = "",
) -> str:
    """Viết lại biên bản bằng Gemini.

    ``model="auto"`` (mặc định): tự chọn mô hình Flash miễn phí tốt
    nhất khóa này dùng được; mô hình đầu không tồn tại/hết hạn mức
    thì tự lùi mô hình kế tiếp (tối đa 3). Tự nhập tên mô hình thì
    chỉ dùng đúng mô hình đó. ``on_model_used`` được gọi với tên mô
    hình đã viết thành công để giao diện hiện/nhớ lại.
    """
    shared = not api_key.strip() and bool(proxy_token.strip())
    if not api_key.strip() and not shared:
        raise ValueError(
            "Chưa có khóa API Gemini riêng và chưa có máy chủ dùng "
            "chung. Nhập khóa riêng trong Cài đặt hoặc kiểm tra địa "
            "chỉ/mã máy chủ chung.")
    if not meeting.speech_segments:
        raise ValueError("Chưa có nội dung phát biểu để viết biên bản.")
    if current_minutes.strip() and new_segments:
        # Lượt tăng dần trong lúc họp: chỉ gửi biên bản hiện tại +
        # câu mới, nhanh và ít token hơn gửi toàn bộ chép lời.
        prompt = build_incremental_gemini_prompt(
            meeting, organization, current_minutes, new_segments)
    else:
        prompt = build_prompt(meeting, organization)
    if shared:
        candidates = gemini_models.resolve_candidates_via_proxy(
            proxy_url, proxy_token, model, client_id=client_id,
            opener=opener)[:3]
    else:
        candidates = gemini_models.resolve_candidates(
            api_key, model, opener=opener, cache_path=cache_path)[:3]
    errors: list[str] = []
    for candidate in candidates:
        try:
            if shared:
                text, used_model = _rewrite_once_via_proxy(
                    prompt, proxy_url, proxy_token, candidate,
                    timeout, opener=opener, client_id=client_id)
                candidate = used_model or candidate
            else:
                text = _rewrite_once(prompt, api_key, candidate,
                                     timeout, opener=opener)
        except Exception as exc:
            errors.append(f"{candidate}: {_google_error_detail(exc)}")
            continue
        if on_model_used is not None:
            try:
                on_model_used(candidate)
            except Exception:
                pass
        return text
    raise ValueError(
        "Không viết lại được bằng Gemini (đã thử "
        + ", ".join(candidates) + "). Lỗi gần nhất: "
        + (errors[-1] if errors else "không rõ")
        + ". Kiểm tra khóa API/mạng, hoặc chuyển nguồn API trong "
          "Cài đặt.")
