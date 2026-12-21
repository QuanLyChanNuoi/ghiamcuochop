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
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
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


OLLAMA_INSTALLER_URL = "https://ollama.com/download/OllamaSetup.exe"


def system_ram_gb() -> float | None:
    """RAM vật lý của máy (GB), None nếu không đọc được."""
    try:
        if sys.platform.startswith("win"):
            import ctypes

            class _MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(
                    ctypes.byref(status)):
                return status.ullTotalPhys / (1024 ** 3)
            return None
        with open("/proc/meminfo", encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / (1024 ** 2)
    except Exception:
        return None
    return None


def recommend_local_model(ram_gb: float | None = None,
                          cpu_count: int | None = None) -> tuple[str, str]:
    """Chọn mô hình Qwen3 vừa cấu hình máy; trả (mô hình, lý do)."""
    ram = system_ram_gb() if ram_gb is None else ram_gb
    cpus = os.cpu_count() or 4 if cpu_count is None else cpu_count
    if ram is not None and ram < 8:
        return "qwen3:1.7b", f"RAM khoảng {ram:.0f} GB, chọn bản nhẹ 1.7B"
    if ram is not None and ram >= 24 and cpus >= 8:
        return "qwen3:8b", f"RAM khoảng {ram:.0f} GB và {cpus} nhân CPU, dùng bản 8B cho chất lượng cao hơn"
    ram_text = f"RAM khoảng {ram:.0f} GB" if ram else "cấu hình phổ thông"
    return "qwen3:4b", f"{ram_text}, chọn Qwen3-4B cân bằng tốc độ/chất lượng"


def _ollama_executable() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        candidate = os.path.join(
            local_app, "Programs", "Ollama", "ollama.exe")
        if os.path.exists(candidate):
            return candidate
    return None


def _download_installer(progress, cancel, opener=None) -> str:
    request = urllib.request.Request(
        OLLAMA_INSTALLER_URL, headers={"User-Agent": "TroLyBienBanHop"})
    open_fn = opener or urllib.request.urlopen
    path = os.path.join(tempfile.gettempdir(), "OllamaSetup.exe")
    with open_fn(request, timeout=60) as response, open(path, "wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancel is not None and cancel.is_set():
                raise LocalAICancelled("Đã hủy cài AI offline.")
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if progress is not None:
                progress(done, total, "Đang tải bộ cài Ollama...")
    return path


def ensure_offline_ai(
    host: str = DEFAULT_OLLAMA_HOST,
    model: str = DEFAULT_LOCAL_MODEL,
    progress: Optional[ProgressCallback] = None,
    cancel: Optional[threading.Event] = None,
    opener=None,
    runner=None,
    wait_seconds: float = 180,
) -> str:
    """Cài ngầm Ollama (nếu chưa có) + tải mô hình; trả thông điệp xong.

    Chỉ tải/cài khi người dùng đã bật tùy chọn hoặc bấm nút cài tự động.
    Bộ cài Ollama khoảng 1 GB, mô hình Qwen3-4B khoảng 2,5 GB, tải một
    lần khi có mạng; sau đó chạy offline hoàn toàn.
    """
    def note(message: str) -> None:
        if progress is not None:
            progress(0, 0, message)

    try:
        models = check_ollama(host, opener=opener)
    except LocalAIError:
        models = None
    if models is None:
        exe = _ollama_executable()
        if exe is None:
            if not sys.platform.startswith("win"):
                raise LocalAIError(
                    "Máy này chưa có Ollama. Hãy cài tại "
                    "ollama.com/download rồi thử lại.")
            note("Chưa có Ollama, đang tải bộ cài chính thức (khoảng 1 GB)...")
            installer = _download_installer(progress, cancel, opener=opener)
            note("Đang cài Ollama chạy ngầm, không cần thao tác...")
            run = runner or subprocess.run
            result = run(
                [installer, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"],
                timeout=900)
            if getattr(result, "returncode", 0) not in (0, None):
                raise LocalAIError(
                    "Cài Ollama không thành công. Hãy cài thủ công tại "
                    "ollama.com/download rồi thử lại.")
            exe = _ollama_executable()
        if exe:
            try:
                subprocess.Popen(
                    [exe, "serve"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except Exception:
                pass
        note("Đang chờ Ollama khởi động...")
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            if cancel is not None and cancel.is_set():
                raise LocalAICancelled("Đã hủy cài AI offline.")
            try:
                models = check_ollama(host, timeout=3, opener=opener)
                break
            except LocalAIError:
                time.sleep(2)
        if models is None:
            raise LocalAIError(
                "Ollama đã cài nhưng chưa khởi động được. Hãy mở ứng dụng "
                "Ollama từ menu Start rồi thử lại.")
    if not model_ready(models, model):
        note(f"Đang tải mô hình {model} (chỉ tải một lần)...")
        pull_model(model, host, progress=progress, cancel=cancel,
                   opener=opener)
    return (f"AI offline đã sẵn sàng: Ollama + {model}. "
            "Từ giờ viết lại biên bản chạy được cả khi không có mạng.")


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
        "- Chỉ trả về nội dung đã viết lại bằng tiếng Việt, không tiêu đề, "
        "không giải thích, không trình bày quá trình suy nghĩ.\n\n"
        f"Bản chép lời:\n{chunk}\n/no_think"
    )


def _chat_once(host: str, model: str, prompt: str,
               cancel: Optional[threading.Event], opener=None) -> str:
    payload = {
        "model": model,
        "messages": [
            {"role": "system",
             "content": "Bạn là thư ký cuộc họp. Chỉ trả về nội dung biên "
                        "bản bằng tiếng Việt, tuyệt đối không trình bày "
                        "quá trình suy nghĩ hay giải thích."},
            {"role": "user", "content": prompt},
        ],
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
    # Một số bản Ollama cũ bỏ qua "think": false và trả cả khối suy nghĩ
    # trong nội dung; cắt bỏ để biên bản chỉ còn tiếng Việt.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    text = re.sub(r"^<think>.*$", "", text, flags=re.DOTALL).strip()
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
