"""Viết lại biên bản bằng AI cục bộ qua Ollama — chạy offline 100%.

Thiết kế cho máy yếu (RAM 16 GB, CPU yếu): mô hình mặc định Qwen3-4B bản
nén Q4 (tải khoảng 2,5 GB một lần), tắt chế độ "suy nghĩ", ngữ cảnh giới
hạn 4.096 token, transcript được chia thành đoạn khoảng 400 từ và viết lại
từng đoạn rồi ghép vào khung biên bản hành chính có sẵn (quyết định/việc
cần làm vẫn do máy biên bản theo luật bóc tách, giảm nguy cơ bịa số liệu).
Sau khi viết xong, mô hình được giải phóng khỏi RAM.

Dữ liệu không rời khỏi máy: app chỉ gọi Ollama tại địa chỉ nội bộ
http://127.0.0.1:11434.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Callable, Iterable, Optional

from .minutes import render_minutes_text
from .models import Meeting

DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_LOCAL_MODEL = "qwen3:4b"
_CHUNK_WORDS = 400
_NUM_CTX = 4096

ProgressCallback = Callable[[int, int, str], None]


class LocalAIError(RuntimeError):
    """Lỗi AI cục bộ với thông điệp thân thiện cho người dùng."""


class LocalAICancelled(LocalAIError):
    """Người dùng bấm hủy giữa chừng."""


def _request(host: str, path: str, payload: Optional[dict], timeout: float):
    data = None
    headers = {"Content-Type": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    return urllib.request.Request(
        host.rstrip("/") + path, data=data, headers=headers,
        method="POST" if payload is not None else "GET",
    )


def _open(host: str, path: str, payload: Optional[dict], timeout: float,
          opener=None):
    request = _request(host, path, payload, timeout)
    open_fn = opener or urllib.request.urlopen
    try:
        return open_fn(request, timeout=timeout)
    except (urllib.error.URLError, OSError) as exc:
        raise LocalAIError(
            "Không kết nối được Ollama trên máy này. Hãy cài Ollama tại "
            "ollama.com/download, mở ứng dụng Ollama lên rồi thử lại. "
            f"(Chi tiết: {exc})"
        ) from exc


def check_ollama(host: str = DEFAULT_OLLAMA_HOST, timeout: float = 5,
                 opener=None) -> list[str]:
    """Trả về danh sách mô hình đã tải; ném LocalAIError nếu Ollama chưa chạy."""
    with _open(host, "/api/tags", None, timeout, opener) as response:
        data = json.loads(response.read().decode("utf-8"))
    return [str(item.get("name", "")) for item in data.get("models", [])]


def model_ready(models: Iterable[str], model: str) -> bool:
    wanted = model.strip().lower()
    return any(name.strip().lower() == wanted for name in models)


def pull_model(
    model: str = DEFAULT_LOCAL_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    progress: Optional[ProgressCallback] = None,
    cancel: Optional[threading.Event] = None,
    opener=None,
) -> None:
    """Tải mô hình về máy (chỉ cần mạng ở lần tải đầu tiên)."""
    payload = {"model": model, "stream": True}
    with _open(host, "/api/pull", payload, 60, opener) as response:
        for raw in response:
            if cancel is not None and cancel.is_set():
                raise LocalAICancelled("Đã hủy tải mô hình.")
            line = raw.decode("utf-8", "ignore").strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("error"):
                raise LocalAIError(f"Tải mô hình thất bại: {item['error']}")
            total = int(item.get("total") or 0)
            done = int(item.get("completed") or 0)
            if progress is not None:
                status = str(item.get("status") or "Đang tải mô hình...")
                progress(done, total, status)


def chunk_transcript(meeting: Meeting,
                     max_words: int = _CHUNK_WORDS) -> list[str]:
    """Chia transcript thành đoạn khoảng max_words từ, giữ nhãn người nói."""
    chunks: list[str] = []
    lines: list[str] = []
    words = 0
    current_speaker: Optional[str] = None
    for seg in meeting.segments:
        if seg.kind == "note" and seg.text.strip():
            lines.append(f"(Ghi chú của thư ký: {seg.text.strip()})")
            continue
        if seg.kind != "speech" or not seg.text.strip():
            continue
        seg_words = len(seg.text.split())
        if lines and words + seg_words > max_words:
            chunks.append("\n".join(lines))
            lines, words, current_speaker = [], 0, None
        if seg.speaker != current_speaker:
            current_speaker = seg.speaker
            lines.append(f"{seg.speaker}: {seg.text.strip()}")
        else:
            lines.append(seg.text.strip())
        words += seg_words
    if lines:
        chunks.append("\n".join(lines))
    return chunks


def build_chunk_prompt(meeting: Meeting, chunk: str,
                       index: int, total: int) -> str:
    return (
        "Bạn là thư ký cuộc họp tại cơ quan hành chính Việt Nam. Dưới đây là "
        f"phần {index}/{total} của bản chép lời cuộc họp \"{meeting.title}\". "
        "Hãy viết lại phần này thành các đoạn văn biên bản mạch lạc, trang "
        "trọng, đúng văn phong hành chính.\n"
        "Yêu cầu bắt buộc:\n"
        "- Giữ nguyên mọi số liệu, tên riêng, ngày tháng, tên cơ quan; tuyệt "
        "đối không bịa thêm thông tin.\n"
        "- Sửa lỗi chính tả do nhận diện giọng nói, bỏ từ đệm, câu lặp, "
        "không đổi ý người phát biểu.\n"
        "- Mỗi lượt phát biểu bắt đầu bằng \"- Tên người nói:\" rồi đến nội "
        "dung đã viết lại.\n"
        "- Chỉ trả về nội dung đã viết lại, không tiêu đề, không giải thích.\n\n"
        f"Bản chép lời:\n{chunk}"
    )


def _chat_once(host: str, model: str, prompt: str,
               cancel: Optional[threading.Event], opener=None) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": True,
        "think": False,
        "keep_alive": "5m",
        "options": {
            "num_ctx": _NUM_CTX,
            "temperature": 0.2,
            "num_predict": 1400,
        },
    }
    pieces: list[str] = []
    with _open(host, "/api/chat", payload, 120, opener) as response:
        for raw in response:
            if cancel is not None and cancel.is_set():
                raise LocalAICancelled("Đã hủy viết lại biên bản.")
            line = raw.decode("utf-8", "ignore").strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get("error"):
                raise LocalAIError(f"Ollama báo lỗi: {item['error']}")
            pieces.append(str(item.get("message", {}).get("content", "")))
    text = "".join(pieces).strip()
    if not text:
        raise LocalAIError("Mô hình cục bộ không trả về nội dung.")
    return text


def _unload(host: str, model: str, opener=None) -> None:
    """Giải phóng mô hình khỏi RAM sau khi viết xong (lỗi thì bỏ qua)."""
    try:
        payload = {"model": model, "prompt": "", "keep_alive": 0,
                   "stream": False}
        with _open(host, "/api/generate", payload, 10, opener) as response:
            response.read()
    except Exception:
        pass


def rewrite_minutes_local(
    meeting: Meeting,
    organization: str = "",
    place: str = "TP. Hồ Chí Minh",
    model: str = DEFAULT_LOCAL_MODEL,
    host: str = DEFAULT_OLLAMA_HOST,
    progress: Optional[ProgressCallback] = None,
    cancel: Optional[threading.Event] = None,
    opener=None,
) -> str:
    """Viết lại toàn bộ biên bản offline; trả về văn bản biên bản hoàn chỉnh."""
    if not meeting.speech_segments:
        raise LocalAIError("Chưa có nội dung phát biểu để viết biên bản.")
    models = check_ollama(host, opener=opener)
    if not model_ready(models, model):
        raise LocalAIError(
            f"Chưa tải mô hình {model}. Vào Cài đặt, bấm "
            "\"Tải mô hình AI cục bộ\" (khoảng 2,5 GB, chỉ tải một lần) "
            "rồi thử lại.")
    chunks = chunk_transcript(meeting)
    rewritten: list[str] = []
    try:
        for index, chunk in enumerate(chunks, 1):
            if cancel is not None and cancel.is_set():
                raise LocalAICancelled("Đã hủy viết lại biên bản.")
            if progress is not None:
                progress(index - 1, len(chunks),
                         f"Đang viết lại đoạn {index}/{len(chunks)} "
                         f"bằng {model} trên máy này...")
            prompt = build_chunk_prompt(meeting, chunk, index, len(chunks))
            rewritten.append(_chat_once(host, model, prompt, cancel, opener))
            if progress is not None:
                progress(index, len(chunks),
                         f"Đã viết xong đoạn {index}/{len(chunks)}.")
    finally:
        _unload(host, model, opener)
    discussion = "\n\n".join(rewritten)
    return render_minutes_text(
        meeting, organization=organization, place=place,
        discussion_override=discussion)
