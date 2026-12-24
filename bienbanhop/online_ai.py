"""AI online MIỄN PHÍ qua Groq Free — tự chuyển đổi với offline.

Nguyên tắc "chỉ dùng cái free":
- Chỉ gọi Groq khi người dùng tự nhập khóa API miễn phí của mình và bật
  cho phép gửi dữ liệu khi có mạng. Không nhập khóa thanh toán thì không
  thể phát sinh phí; hết hạn mức miễn phí Groq trả lỗi 429 và app tự
  quay về xử lý offline trên máy.
- Có bộ đếm hạn mức trong ngày ngay trong app (thấp hơn hạn mức Free của
  Groq) để chủ động chuyển offline trước khi chạm trần: chép lời tối đa
  600 yêu cầu / 21.600 giây âm thanh mỗi ngày, viết lại tối đa 300 yêu cầu.
- Âm thanh luôn được ghi xuống máy trước; online chỉ là đường tăng tốc,
  lỗi mạng không làm mất nội dung cuộc họp.
"""
from __future__ import annotations

import base64
import gzip
import http.client
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import ssl
import urllib.request
import uuid
import wave
from datetime import date
from typing import Callable, Optional

import numpy as np

from .minutes import (
    RewriteCancelled,
    build_chunk_prompt,
    build_discussion_prompt,
    build_incremental_prompt,
    chunk_transcript,
    render_minutes_text,
    split_rewrite_output,
)
from .models import Meeting
from .settings import APP_HOME, DEFAULT_PROXY_URL

GROQ_BASE = "https://api.groq.com/openai/v1"
DEFAULT_GROQ_STT_MODEL = "whisper-large-v3-turbo"
DEFAULT_GROQ_CHAT_MODEL = "qwen/qwen3.8-27b"

# Trần tự đặt trong app, thấp hơn hạn mức Groq Free công bố
# (28.800 giây âm thanh/ngày cho mỗi mô hình Whisper, kiểm tra 12/2026).
# Máy chủ báo hết hạn mức (429) thì app thử mô hình Whisper còn lại,
# hết cả hai mới chuyển offline; trần này chỉ để tránh dùng quá tay.
DAILY_STT_REQUESTS = 600
DAILY_STT_SECONDS = 21600  # 6 giờ âm thanh có tiếng nói mỗi ngày
DAILY_CHAT_REQUESTS = 300

ProgressCallback = Callable[[int, int, str], None]


class OnlineAIError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status

    @property
    def quota_exhausted(self) -> bool:
        return self.status == 429

    @property
    def shared_busy(self) -> bool:
        """API dùng chung đang có người khác sử dụng (máy chủ trả 409)."""
        return self.status == 409


def classify_online_error(message: str, status: int = 0) -> str:
    """Phân loại lỗi online thành nguyên nhân ngắn, dễ hiểu.

    Chỉ trả về nhãn tiếng Việt sạch để hiện trên giao diện; chi tiết
    thô của máy chủ (mã lỗi, JSON...) ghi vào nhật ký chẩn đoán,
    tuyệt đối không chèn vào bản chép lời/biên bản.
    """
    text = str(message or "").lower()
    # Mã HTTP thường nằm trong nội dung lỗi ("HTTP 429: ...") chứ
    # không ở tham số status: phải đọc cả hai, nếu không lỗi Gemini
    # hết hạn mức bị báo "lỗi không xác định" (ảnh v1.0.77).
    code = status
    if not code:
        match = re.search(r"http\s*(\d{3})", text)
        if match:
            code = int(match.group(1))
    if code == 429 or any(k in text for k in (
            "hạn mức", "quota", "rate limit", "neuron", "capacity",
            "too many", "resource_exhausted", "resource exhausted")):
        return "hết hạn mức miễn phí"
    if code in (401, 403) or any(k in text for k in (
            "mã truy cập", "unauthorized", "invalid api key",
            "api key not valid", "permission denied",
            "không khớp", "không hợp lệ", "1010", "từ chối khóa")):
        return "khóa/mã truy cập không đúng"
    if code == 409 or "shared_busy" in text or "đang có người" in text:
        return "API dùng chung đang bận"
    if code == 404 or any(k in text for k in (
            "not found", "không tồn tại", "is not supported",
            "not supported for generatecontent")):
        return "mô hình AI không còn dùng được"
    if code == 400 or "invalid_argument" in text or \
            "invalid argument" in text:
        return "yêu cầu gửi AI không hợp lệ (nội dung quá dài?)"
    if any(k in text for k in (
            "không có kết nối", "mất mạng", "urlerror", "timed out",
            "timeout", "name resolution", "connection", "gaierror",
            "ssl", "eof occurred", "remote end closed",
            "broken pipe", "network is unreachable", "getaddrinfo")):
        return "mất mạng/không kết nối được"
    if any(k in text for k in (
            "không trả về nội dung", "nội dung trống", "safety",
            "blocked", "finishreason", "finish_reason")):
        return "AI không trả nội dung (bị chặn hoặc trả trống)"
    if any(k in text for k in (
            "1006", "1008", "1011", "websocket", "handshake",
            "closed", "đóng phiên", "không kết nối được gemini")):
        return "Gemini đóng phiên Live (mô hình/khóa chưa được cấp quyền Live)"
    if code >= 500 or "workers ai" in text or "5006" in text:
        return "lỗi máy chủ AI"
    return "lỗi không xác định"


def error_kind(message: str, status: int = 0) -> str:
    """Loại lỗi cho bộ điều phối nguồn: lỗi rõ ràng hay tạm thời.

    "quota"/"auth"/"shared_busy"/"model_gone" là lỗi rõ ràng: nguồn
    đó chắc chắn chưa dùng lại được ngay, lùi nguồn lập tức. Còn lại
    là "transient" (mạng chập chờn, máy chủ 5xx...): phải hỏng liên
    tiếp mới lùi, tránh nhảy nguồn vì một cú chập.
    """
    reason = classify_online_error(message, status)
    return {
        "hết hạn mức miễn phí": "quota",
        "khóa/mã truy cập không đúng": "auth",
        "API dùng chung đang bận": "shared_busy",
        "mô hình AI không còn dùng được": "model_gone",
    }.get(reason, "transient")


def cooldown_for_kind(kind: str) -> float:
    """Thời gian cho nguồn nghỉ theo loại lỗi (giây)."""
    return {
        "quota": 3600.0,
        "auth": 3600.0,
        "shared_busy": 600.0,
        "model_gone": 3600.0,
    }.get(kind, 30.0)


def _redact_secrets(text: str) -> str:
    """Xóa mọi dạng khóa khỏi nhật ký/trạng thái trước khi ghi/hiện."""
    text = re.sub(r"AIza[\w\-]{10,}", "AIza•••", str(text or ""))
    text = re.sub(r"gsk_[\w\-]{10,}", "gsk_•••", text)
    text = re.sub(r"(?i)(bearer\s+)[\w\-\.]+", r"\1•••", text)
    text = re.sub(r"(?i)(key=)[^&\s]+", r"\1•••", text)
    return text


def log_online_error(detail: str, status: int = 0) -> None:
    """Ghi chi tiết lỗi thô vào nhật ký chẩn đoán (không hiện UI,
    khóa API luôn bị che)."""
    try:
        os.makedirs(APP_HOME, exist_ok=True)
        with open(os.path.join(APP_HOME, "online-debug.log"),
                  "a", encoding="utf-8") as handle:
            handle.write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} HTTP {status}: "
                f"{_redact_secrets(str(detail))[:500]}\n")
    except OSError:
        pass


SHARED_BUSY_MESSAGE = (
    "API dùng chung đang có người khác sử dụng. Hãy tạo khóa Groq "
    "miễn phí của riêng bạn để dùng cá nhân, không phải chờ người kia.")


# Thứ tự ưu tiên cố định (Nguyễn chốt 23/12/2026): Gemini trước,
# lỗi/hết hạn mức thì Groq, rồi Cloudflare, cuối cùng offline/luật.
# Nguồn "đang chọn" trong Cài đặt không đổi thứ tự này; nó chỉ còn
# là lựa chọn hiển thị/kiểm tra, chuỗi dự phòng luôn theo ưu tiên.
ONLINE_SOURCES = ("gemini_live", "groq", "cloudflare")
PRIORITY_SOURCES = ONLINE_SOURCES
ONLINE_SOURCE_LABELS = {
    "cloudflare": "Cloudflare Workers AI (máy chủ chung)",
    "groq": "Groq (khóa cá nhân)",
    "gemini_live": "Gemini Transcribe Live (streaming thật)",
}


def gemini_mode(settings) -> str:
    """Gemini chỉ dùng khóa riêng của người dùng trên máy này.

    Chưa nhập khóa riêng thì bước Gemini bị bỏ qua, chuỗi đi tiếp
    Groq -> Cloudflare -> offline. Không có khóa Gemini dùng
    chung trên máy chủ hay điền sẵn trong app.
    """
    if (getattr(settings, "gemini_api_key", "") or "").strip():
        return "own"
    return ""


def gemini_label(settings) -> str:
    if gemini_mode(settings) == "own":
        return "Gemini (khóa riêng)"
    return ONLINE_SOURCE_LABELS["gemini_live"]


def online_source_of(settings) -> str:
    """Nguồn API online đang chọn: "cloudflare" hoặc "groq".

    Cài đặt cũ chưa có online_source thì suy ra từ cờ use_personal_api.
    """
    source = (getattr(settings, "online_source", "") or "").strip().lower()
    if source in ONLINE_SOURCES:
        return source
    return "groq" if getattr(settings, "use_personal_api", False) else "cloudflare"


def online_source_label(settings) -> str:
    return ONLINE_SOURCE_LABELS[online_source_of(settings)]


def source_fields_visible(source: str) -> dict[str, bool]:
    """Trường nhập nào hiện trong Cài đặt theo nguồn API đang chọn.

    Chỉ hiện trường của nguồn đang chọn, ẩn nguồn còn lại (giá trị đã
    nhập vẫn được giữ trong widget, chuyển lại là thấy nguyên).
    """
    # Ưu tiên 1/2/3 là tab gọn trong Cài đặt: chỉ bung trường của
    # tab đang chọn, hai tab còn lại gập lại. Widget của tab gập
    # vẫn tồn tại nên giá trị đã nhập không mất khi bấm Lưu.
    selected = source if source in ONLINE_SOURCES else "gemini_live"
    return {name: name == selected for name in ONLINE_SOURCES}


def resolve_endpoint(settings) -> tuple[str, str, bool]:
    """Đường gọi theo nguồn đã chọn: (khóa/mã, base_url, máy chủ chung?).

    Nguồn Cloudflare dùng địa chỉ + mã truy cập máy chủ chung (điền sẵn
    khi cài); nguồn Groq gọi thẳng Groq bằng khóa cá nhân. Chuyển nguồn
    không xóa thông tin của nguồn còn lại.
    """
    if online_source_of(settings) == "gemini_live":
        # Chép lời đi đường WebSocket riêng (gemini_live.py) bằng
        # khóa Gemini riêng của người dùng, gọi thẳng Google.
        # Chưa có khóa riêng thì Gemini chưa sẵn sàng.
        own = (getattr(settings, "gemini_api_key", "") or "").strip()
        return own, "", False
    if online_source_of(settings) == "groq":
        personal = (getattr(settings, "groq_api_key", "") or "").strip()
        return personal, GROQ_BASE, False
    proxy_url = (getattr(settings, "proxy_url", "") or "").strip() \
        or DEFAULT_PROXY_URL
    token = (getattr(settings, "proxy_token", "") or "").strip()
    return token, proxy_url.rstrip("/") + "/v1", True


def priority_chain(settings) -> list[dict]:
    """Chuỗi API theo ưu tiên Gemini -> Groq -> Cloudflare.

    Chỉ gồm nguồn đã có khóa/mã; nguồn đang chọn trong Cài đặt
    không đổi thứ tự. Mỗi mục: source, label, api_key, base_url,
    using_proxy. Gemini là streaming riêng (gemini_live.py), Groq/
    Cloudflare dùng chung giao thức OpenAI-compatible.
    """
    chain = []
    gemini_key = (getattr(settings, "gemini_api_key", "") or "").strip()
    if gemini_key:
        # Ưu tiên 1 là Gemini bằng khóa riêng của người dùng trên
        # máy này; chưa nhập khóa thì bỏ qua bước Gemini.
        chain.append({
            "source": "gemini_live",
            "label": gemini_label(settings),
            "api_key": gemini_key,
            "base_url": "",
            "using_proxy": False,
            "gemini_mode": "own",
        })
    groq_key = (getattr(settings, "groq_api_key", "") or "").strip()
    if groq_key:
        chain.append({"source": "groq",
                      "label": ONLINE_SOURCE_LABELS["groq"],
                      "api_key": groq_key, "base_url": GROQ_BASE,
                      "using_proxy": False})
    proxy_token = (getattr(settings, "proxy_token", "") or "").strip()
    if proxy_token:
        proxy_url = (getattr(settings, "proxy_url", "") or "").strip() \
            or DEFAULT_PROXY_URL
        chain.append({"source": "cloudflare",
                      "label": ONLINE_SOURCE_LABELS["cloudflare"],
                      "api_key": proxy_token,
                      "base_url": proxy_url.rstrip("/") + "/v1",
                      "using_proxy": True})
    return chain


def first_priority_source(settings) -> str:
    """Nguồn sẽ dùng đầu tiên theo chuỗi ưu tiên (rỗng nếu chưa có)."""
    chain = priority_chain(settings)
    return chain[0]["source"] if chain else ""


def mask_secret(value: str) -> str:
    """Che khóa: chỉ hiện dấu chấm cố định, không lộ độ dài/nội dung."""
    return "••••••••" if (value or "").strip() else ""


def run_priority_chain(attempts, router=None):
    """Thử lần lượt (source, label, hàm) theo thứ tự đã sắp ưu tiên.

    Có ``router`` (source_router.SourceRouter) thì thứ tự theo nguồn
    dính trước, nguồn đang nghỉ bị bỏ qua, và kết quả được ghi vào
    bộ điều phối để lần sau không thử lại nguồn vừa hỏng (trước đây
    mỗi lượt viết lại biên bản đều thử Gemini hỏng trước, chờ hết
    giờ rồi mới tới Groq, huy hiệu nhảy qua lại). Thứ tự được chụp
    một lần lúc bắt đầu: đổi nguồn giữa chừng không ảnh hưởng lượt
    đang chạy.
    Trả (kết quả, source đã dùng, [(source, lý do lỗi đã phân loại)]).
    Hết chuỗi mới ném OnlineAIError tóm tắt cả chuỗi để tầng trên
    chuyển offline/biên bản theo luật.
    """
    if router is not None:
        by_source = {source: (source, label, fn)
                     for source, label, fn in attempts}
        ordered = [by_source[s] for s in router.order(
            allowed=set(by_source)) if s in by_source]
        # Mọi nguồn đều đang nghỉ: vẫn thử theo ưu tiên thay vì bỏ
        # cuộc ngay (viết lại biên bản không gấp như chép từng câu).
        attempts = ordered or attempts
    failures = []
    for source, _label, fn in attempts:
        try:
            result = fn()
        except RewriteCancelled:
            raise
        except Exception as exc:
            reason = classify_online_error(
                str(exc), getattr(exc, "status", 0))
            failures.append((source, reason))
            log_online_error(f"{source}: {exc}",
                             getattr(exc, "status", 0))
            if router is not None:
                kind = error_kind(str(exc), getattr(exc, "status", 0))
                router.record_failure(
                    source, kind, reason, cooldown_for_kind(kind))
            continue
        if router is not None:
            router.record_success(source)
        return result, source, failures
    detail = "; ".join(f"{src}: {reason}" for src, reason in failures)
    raise OnlineAIError(
        "Cả chuỗi API ưu tiên đều chưa dùng được "
        f"(Gemini -> Groq -> Cloudflare): {detail}")


# ----------------------------------------------------------------------
# Bộ đếm hạn mức miễn phí trong ngày
# ----------------------------------------------------------------------

def _usage_path() -> str:
    return os.path.join(APP_HOME, "online_usage.json")


def _load_usage() -> dict:
    today = date.today().isoformat()
    try:
        with open(_usage_path(), encoding="utf-8") as handle:
            data = json.load(handle)
        if data.get("date") == today:
            return data
    except (OSError, ValueError):
        pass
    return {"date": today, "stt_requests": 0, "stt_seconds": 0,
            "chat_requests": 0, "gemini_live_seconds": 0}


def _save_usage(data: dict) -> None:
    try:
        os.makedirs(APP_HOME, exist_ok=True)
        tmp = _usage_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(tmp, _usage_path())
    except OSError:
        pass


def stt_quota_left(seconds: float = 0) -> bool:
    usage = _load_usage()
    return (
        usage["stt_requests"] < DAILY_STT_REQUESTS
        and usage["stt_seconds"] + seconds <= DAILY_STT_SECONDS
    )


def chat_quota_left() -> bool:
    return _load_usage()["chat_requests"] < DAILY_CHAT_REQUESTS


def _fmt_minutes(seconds: float) -> str:
    minutes = seconds / 60
    return f"{minutes:.0f}" if minutes >= 10 or minutes == int(minutes) \
        else f"{minutes:.1f}"


def format_usage_summary(usage: dict, source: str = "",
                         rate_limit: dict | None = None) -> str:
    """Dòng hạn mức đã dùng/cho phép, nói rõ nguồn gốc con số.

    Số đã dùng là bộ đếm trên chính máy này; trần 600/300 là giới hạn
    app tự đặt theo gói Free (nhà cung cấp không công bố số còn lại
    qua các cổng này), trừ khi Groq trả header x-ratelimit-* thì hiện
    thêm số còn lại do Groq báo.
    """
    if source == "gemini_live":
        return (
            "Gemini Transcribe Live gói miễn phí: hôm nay máy này đã "
            f"streaming {_fmt_minutes(usage.get('gemini_live_seconds', 0))} "
            "phút (app tự đếm). Google giới hạn theo token/phút của "
            "dự án (khoảng 50.000 token/phút ở gói Free) và phiên "
            "tối đa 10 phút, app tự nối phiên mới. Dữ liệu gói miễn "
            "phí có thể được Google dùng để cải thiện sản phẩm; hết "
            "hạn mức/mất mạng app tự chuyển về đường chép dự phòng, "
            "không phát sinh phí.")
    text = (
        "Đã dùng hôm nay trên máy này (app tự đếm; trần là giới hạn "
        "app tự đặt theo gói Free): chép lời "
        f"{usage.get('stt_requests', 0)}/{DAILY_STT_REQUESTS} lượt "
        f"({_fmt_minutes(usage.get('stt_seconds', 0))}/"
        f"{DAILY_STT_SECONDS // 60} phút âm thanh), viết lại "
        f"{usage.get('chat_requests', 0)}/{DAILY_CHAT_REQUESTS} lượt."
    )
    if source == "cloudflare":
        text += (" Máy chủ chung còn phục vụ máy khác nên hạn mức "
                 "chung thực tế có thể hết sớm hơn số trên.")
    if rate_limit:
        parts = []
        if rate_limit.get("remaining_requests") is not None:
            limit = rate_limit.get("limit_requests")
            parts.append(
                f"{rate_limit['remaining_requests']}"
                + (f"/{limit}" if limit else "") + " yêu cầu")
        if rate_limit.get("remaining_tokens") is not None:
            limit = rate_limit.get("limit_tokens")
            parts.append(
                f"{rate_limit['remaining_tokens']}"
                + (f"/{limit}" if limit else "") + " token")
        if parts:
            text += (" Groq báo còn lại trong cửa sổ giới hạn hiện "
                     "tại: " + ", ".join(parts) + ".")
    text += " Hết hạn mức app tự chuyển offline, không phát sinh phí."
    return text


def record_gemini_live_seconds(seconds: float) -> None:
    """Cộng thời lượng streaming Gemini Live hôm nay (app tự đếm)."""
    if seconds <= 0:
        return
    usage = _load_usage()
    usage["gemini_live_seconds"] = (
        usage.get("gemini_live_seconds", 0) + int(seconds))
    _save_usage(usage)


def usage_counts() -> dict:
    """Số đã dùng hôm nay trên máy này (cho huy hiệu góc trên)."""
    usage = _load_usage()
    return {"stt_requests": usage.get("stt_requests", 0),
            "stt_seconds": usage.get("stt_seconds", 0),
            "chat_requests": usage.get("chat_requests", 0),
            "gemini_live_seconds": usage.get("gemini_live_seconds", 0)}


def usage_summary(source: str = "",
                  rate_limit: dict | None = None) -> str:
    return format_usage_summary(_load_usage(), source, rate_limit)

def _badge_source(settings, actual_source: str = "") -> str:
    """Nguồn hiện trên huy hiệu; Gemini chỉ hiện khi có khóa riêng."""
    source = actual_source if actual_source in ONLINE_SOURCES else (
        first_priority_source(settings) or online_source_of(settings))
    if source == "gemini_live" and not gemini_mode(settings):
        source = first_priority_source(settings) or "cloudflare"
    return source


def badge_model_label(settings, actual_source: str = "") -> str:
    """Tên nguồn + mô hình ngắn gọn cho huy hiệu góc trên.

    actual_source là nguồn THẬT đang dùng (sau dự phòng); chưa biết
    thì hiện nguồn đầu chuỗi ưu tiên Gemini -> Groq -> Cloudflare.
    """
    source = _badge_source(settings, actual_source)
    if source == "gemini_live":
        return f"{gemini_label(settings)} streaming"
    if source == "groq":
        model = (getattr(settings, "groq_stt_model", "") or "").strip() \
            or DEFAULT_GROQ_STT_MODEL
        return f"Groq {model}"
    return "Cloudflare Workers AI (Whisper+Qwen)"


def badge_usage_text(settings, usage: dict | None = None,
                     actual_source: str = "") -> str:
    """Lượt miễn phí đã dùng/cho phép hôm nay, đủ ngắn cho huy hiệu."""
    counts = usage if usage is not None else usage_counts()
    source = _badge_source(settings, actual_source)
    if source == "gemini_live":
        minutes = counts.get("gemini_live_seconds", 0) / 60
        shown = f"{minutes:.1f}".replace(".", ",")
        return f"hôm nay đã streaming {shown} phút"
    return (f"hôm nay chép {counts.get('stt_requests', 0)}/"
            f"{DAILY_STT_REQUESTS}, viết lại "
            f"{counts.get('chat_requests', 0)}/{DAILY_CHAT_REQUESTS} lượt")


def badge_text(settings, state: str = "idle",
               usage: dict | None = None, phase: bool = True,
               compact: bool = False, actual_source: str = "",
               fallback_reason: str = "",
               router_status: str = "") -> str:
    """Chữ huy hiệu góc trên: LUÔN có trạng thái + nguồn/mô hình +
    lượt dùng miễn phí, kể cả khi đang gửi/kiểm tra/lỗi/offline.

    Trước đây các trạng thái đèn (ok/error/đang gửi) ghi đè huy hiệu
    bằng dòng ngắn nên mất tên mô hình và số lượt đã dùng.
    """
    source = _badge_source(settings, actual_source)
    ready = bool(getattr(settings, "online_enabled", False)
                 and priority_chain(settings))
    fallback = ("lỗi tự về đường dự phòng" if source == "gemini_live"
                else "lỗi tự về offline")
    if state == "ok":
        status, suffix = "🟢 ONLINE THÀNH CÔNG", fallback
    elif state == "sending":
        status = f"{'🟢' if phase else '⚪'} ĐANG GỬI ONLINE"
        suffix = fallback
    elif state == "checking":
        status = f"{'🟢' if phase else '⚪'} ĐANG KIỂM TRA"
        suffix = fallback
    elif state == "error" and router_status.startswith("Đang dùng"):
        # Nguồn chính lỗi nhưng đường dự phòng đang chạy thật:
        # đèn xanh dự phòng, không báo LỖI gây hiểu nhầm.
        status, suffix = "🟢 ONLINE DỰ PHÒNG", router_status
    elif state == "error":
        status = "🔴 ONLINE LỖI"
        suffix = ("đang dùng đường dự phòng" if source == "gemini_live"
                  else "đang dự phòng offline")
    elif ready:
        status, suffix = "🌐 ONLINE MIỄN PHÍ", fallback
    else:
        status = "🏠 OFFLINE"
        suffix = ("chưa bật AI online trong Cài đặt"
                  if not getattr(settings, "online_enabled", False)
                  else "chưa có khóa/mã API nào")
    if router_status:
        # "Đang dùng X · dự phòng Y sẵn sàng" rõ hơn lý do dự phòng
        # đổi theo từng câu (nguyên nhân huy hiệu nhảy chữ).
        suffix = router_status
    elif fallback_reason:
        suffix = f"dự phòng do {fallback_reason}"
    if compact:
        # Màn hình 13.3 inch: rút gọn nhưng vẫn đủ trạng thái +
        # mô hình + lượt dùng, không cắt chữ huy hiệu/tiêu đề.
        short_status = {
            "🟢 ONLINE THÀNH CÔNG": "🟢 ONLINE",
            "🌐 ONLINE MIỄN PHÍ": "🌐 ONLINE",
            "🔴 ONLINE LỖI": "🔴 LỖI",
            "🟢 ONLINE DỰ PHÒNG": "🟢 DỰ PHÒNG",
            "🏠 OFFLINE": "🏠 OFFLINE",
        }.get(status, status)
        model = badge_model_label(settings, source).replace(
            "Cloudflare Workers AI (Whisper+Qwen)", "Cloudflare AI"
        ).replace(" streaming", "")
        usage_text = badge_usage_text(settings, usage, source).replace(
            "hôm nay chép ", "chép ").replace(
            "hôm nay đã streaming ", "streaming ")
        tail = f" · {suffix}" if (fallback_reason
                                   or router_status) else ""
        return f"  {short_status} · {model} · {usage_text}{tail}  "
    return (f"  {status} · {badge_model_label(settings, source)} · "
            f"{badge_usage_text(settings, usage, source)} · {suffix}  ")


def parse_rate_limit_headers(headers) -> dict:
    """Lấy x-ratelimit-* (Groq) từ header phản hồi, thiếu thì bỏ qua."""
    if headers is None:
        return {}
    try:
        items = headers.items()
    except AttributeError:
        return {}
    raw = {str(k).lower(): str(v).strip() for k, v in items}
    result = {}
    for field, header in (
            ("limit_requests", "x-ratelimit-limit-requests"),
            ("remaining_requests", "x-ratelimit-remaining-requests"),
            ("limit_tokens", "x-ratelimit-limit-tokens"),
            ("remaining_tokens", "x-ratelimit-remaining-tokens")):
        value = raw.get(header, "")
        if value.isdigit():
            result[field] = int(value)
    return result


def _record(kind: str, seconds: float = 0) -> None:
    usage = _load_usage()
    if kind == "stt":
        usage["stt_requests"] += 1
        usage["stt_seconds"] += int(seconds)
    else:
        usage["chat_requests"] += 1
    _save_usage(usage)


# ----------------------------------------------------------------------
# Gọi Groq (OpenAI-compatible)
# ----------------------------------------------------------------------

_SSL_CONTEXT = None
_SSL_CONTEXT_LOCK = threading.Lock()


def _ssl_context():
    """Windows may lack CA roots for Python; certifi bundle fixes verify.

    Tạo context một lần rồi dùng lại: đo cục bộ việc nạp CA tốn hàng
    chục mili giây, làm lại ở mỗi câu là tự cộng độ trễ vô ích.
    """
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        with _SSL_CONTEXT_LOCK:
            if _SSL_CONTEXT is None:
                try:
                    import certifi
                    _SSL_CONTEXT = ssl.create_default_context(
                        cafile=certifi.where())
                except Exception:
                    _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


class _PooledResponse(io.BytesIO):
    """Phản hồi JSON nhỏ đã đọc hết để trả kết nối về pool ngay."""

    def __init__(self, body: bytes, headers, status: int):
        super().__init__(body)
        self.headers = headers
        self.status = status

    def info(self):
        return self.headers

    def getcode(self):
        return self.status


# Pool kết nối HTTP/1.1 keep-alive theo máy chủ. Trước đây mỗi câu
# gọi urllib.urlopen nên phải bắt tay TCP+TLS lại từ đầu; với câu
# ngắn, phần bắt tay này có thể ngang thời gian chép lời. Pool giữ
# tối đa vài kết nối rảnh cho 2-3 yêu cầu song song.
_CONNECTION_POOL: dict[tuple, list] = {}
_CONNECTION_POOL_LOCK = threading.Lock()
_POOL_MAX_IDLE = 4


def _checkout_connection(key, parsed, timeout):
    with _CONNECTION_POOL_LOCK:
        idle = _CONNECTION_POOL.get(key) or []
        conn = idle.pop() if idle else None
    if conn is not None:
        conn.timeout = timeout
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        return conn, True
    if parsed.scheme == "https":
        conn = http.client.HTTPSConnection(
            parsed.hostname, parsed.port or 443, timeout=timeout,
            context=_ssl_context())
    else:
        conn = http.client.HTTPConnection(
            parsed.hostname, parsed.port or 80, timeout=timeout)
    return conn, False


def _checkin_connection(key, conn, reusable: bool) -> None:
    if not reusable:
        try:
            conn.close()
        except Exception:
            pass
        return
    with _CONNECTION_POOL_LOCK:
        idle = _CONNECTION_POOL.setdefault(key, [])
        if len(idle) < _POOL_MAX_IDLE:
            idle.append(conn)
            return
    try:
        conn.close()
    except Exception:
        pass


def _urlopen(request, timeout=30):
    """Gửi yêu cầu qua kết nối keep-alive dùng lại (JSON nhỏ).

    Đọc hết thân phản hồi rồi trả kết nối về pool trước khi trả về,
    nên người gọi không giữ kết nối. Kết nối rảnh bị máy chủ đóng
    lặng lẽ thì thử lại đúng một lần bằng kết nối mới.
    """
    parsed = urllib.parse.urlsplit(request.full_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return urllib.request.urlopen(
            request, timeout=timeout, context=_ssl_context())
    key = (parsed.scheme, parsed.hostname,
           parsed.port or (443 if parsed.scheme == "https" else 80))
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    headers = dict(request.header_items())
    headers.setdefault("Connection", "keep-alive")
    headers.setdefault("Accept-Encoding", "gzip")
    body = request.data
    if body is not None:
        headers["Content-Length"] = str(len(body))
    method = request.get_method()
    last_exc = None
    for attempt in range(2):
        conn, reused = _checkout_connection(key, parsed, timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            status = response.status
            resp_headers = response.headers
            reusable = not response.will_close
            _checkin_connection(key, conn, reusable)
            if (resp_headers.get("Content-Encoding", "").lower()
                    == "gzip" and raw):
                raw = gzip.decompress(raw)
            pooled = _PooledResponse(raw, resp_headers, status)
            if status >= 400:
                raise urllib.error.HTTPError(
                    request.full_url, status, response.reason,
                    resp_headers, pooled)
            return pooled
        except urllib.error.HTTPError:
            raise
        except (http.client.HTTPException, OSError) as exc:
            last_exc = exc
            _checkin_connection(key, conn, False)
            # Chỉ thử lại khi kết nối tái dùng đã chết trước lúc gửi;
            # kết nối mới mà lỗi là lỗi mạng thật, báo ngay.
            if not (reused and attempt == 0):
                raise
    raise last_exc  # pragma: no cover - vòng lặp luôn trả/ném


def _open(request, timeout: float, opener=None):
    open_fn = opener or _urlopen
    try:
        return open_fn(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "ignore")[:300]
        except Exception:
            pass
        log_online_error(detail, exc.code)
        if exc.code == 409:
            raise OnlineAIError(SHARED_BUSY_MESSAGE, status=409) from exc
        if exc.code == 429:
            raise OnlineAIError(
                "Đã hết hạn mức miễn phí của Groq hôm nay, app chuyển "
                "về xử lý offline trên máy.", status=429) from exc
        if exc.code in (401, 403):
            if "Mã truy cập" in detail:
                raise OnlineAIError(
                    "Mã truy cập chung không khớp với máy chủ. Kiểm tra "
                    "mã trong Cài đặt có đúng mã APP_TOKEN trên "
                    "Cloudflare không (không gửi mã qua chat).",
                    status=exc.code) from exc
            raise OnlineAIError(
                "Kết nối online bị từ chối: khóa/mã truy cập không "
                "đúng hoặc chưa được cấp quyền.",
                status=exc.code) from exc
        raise OnlineAIError(
            f"Máy chủ AI báo lỗi ({classify_online_error(detail, exc.code)}), "
            "app chuyển về đường dự phòng.",
            status=exc.code) from exc
    except (urllib.error.URLError, OSError) as exc:
        log_online_error(str(exc))
        raise OnlineAIError(
            "Không có kết nối tới máy chủ AI (mất mạng?).") from exc


def _headers(api_key: str, client_id: str = "",
             extra: dict | None = None) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key.strip()}",
        # Cloudflare chặn User-Agent mặc định của Python (lỗi 1010).
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/131.0.0.0 Safari/537.36 TroLyBienBanHop/1.0"),
        "Accept": "application/json",
    }
    if client_id:
        # Máy chủ dùng chung dùng mã này để biết máy nào đang dùng API.
        headers["X-Client-Id"] = client_id
    if extra:
        headers.update(extra)
    return headers


def check_online(api_key: str, timeout: float = 8, opener=None,
                 base_url: str = GROQ_BASE,
                 client_id: str = "") -> tuple[list[str], dict]:
    """Kiểm tra kết nối: (danh sách mô hình, header x-ratelimit-*)."""
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/models",
        headers=_headers(api_key, client_id),
        method="GET",
    )
    with _open(request, timeout, opener) as response:
        data = json.loads(response.read().decode("utf-8"))
        headers = getattr(response, "headers", None)
        if headers is None and hasattr(response, "info"):
            headers = response.info()
    models = [str(item.get("id", "")) for item in data.get("data", [])]
    return models, parse_rate_limit_headers(headers)


def check_groq(api_key: str, timeout: float = 8, opener=None,
               base_url: str = GROQ_BASE, client_id: str = "") -> list[str]:
    return check_online(api_key, timeout, opener, base_url, client_id)[0]


def wav_bytes(audio: np.ndarray, sample_rate: int = 16000) -> bytes:
    pcm = np.clip(audio, -1.0, 1.0)
    pcm16 = (pcm * 32767).astype("<i2")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(pcm16.tobytes())
    return buffer.getvalue()


def trim_silence(audio: np.ndarray, sample_rate: int = 16000,
                 pad_sec: float = 0.15) -> tuple[np.ndarray, float]:
    """Cắt lặng đầu/cuối câu trước khi gửi online; trả (audio, lệch giây).

    Câu từ VAD mang ~0,3 giây đệm đầu + ~0,65 giây lặng cuối. Gửi cả
    phần lặng làm tốn băng thông và thời gian mô hình xử lý. Chỉ cắt
    khi tiết kiệm ít nhất 0,25 giây, luôn chừa đệm 0,15 giây hai đầu
    để không mất âm đầu/cuối; mốc thời gian đoạn chép được cộng lại
    phần lệch nên không sai vị trí trong cuộc họp.
    """
    data = np.asarray(audio, dtype=np.float32).reshape(-1)
    if data.size < sample_rate // 2:
        return data, 0.0
    frame = max(1, int(sample_rate * 0.02))  # khung 20 ms
    usable = (data.size // frame) * frame
    frames = data[:usable].reshape(-1, frame)
    rms = np.sqrt(np.mean(np.square(frames), axis=1))
    peak = float(rms.max()) if rms.size else 0.0
    if peak <= 0:
        return data, 0.0
    threshold = max(0.0035, peak * 0.06)
    voiced = np.flatnonzero(rms >= threshold)
    if voiced.size == 0:
        return data, 0.0
    pad = int(pad_sec * sample_rate)
    start = max(0, int(voiced[0]) * frame - pad)
    end = min(data.size, (int(voiced[-1]) + 1) * frame + pad)
    # Không cắt quá 1,2 giây mỗi đầu: lặng dài bất thường có thể là
    # tiếng nói rất nhỏ mà ngưỡng khung bỏ sót.
    start = min(start, int(1.2 * sample_rate))
    end = max(end, data.size - int(1.2 * sample_rate))
    if (start + (data.size - end)) < int(0.25 * sample_rate):
        return data, 0.0
    return data[start:end], start / sample_rate


# Máy chủ nào đã từ chối Opus/đường raw thì nhớ để không thử lại mỗi
# câu (tránh tốn một lượt lỗi cho từng câu khi Worker chưa cập nhật).
_OPUS_UNSUPPORTED: set[str] = set()
_RAW_UNSUPPORTED: set[str] = set()


def opus_bytes(audio: np.ndarray,
               sample_rate: int = 16000) -> bytes | None:
    """Mã hóa Ogg/Opus 24 kbps bằng PyAV đi kèm faster-whisper.

    Câu 8 giây: WAV 16 kHz mono ~256 KB, Opus 24 kbps ~24 KB, tải
    lên nhanh hơn rõ trên mạng yếu; 24 kbps cho giọng nói mono vẫn
    giữ chất lượng nhận dạng tốt. Không có PyAV/libopus hoặc mã hóa
    lỗi thì trả None để người gọi gửi WAV như cũ.
    """
    try:
        import av
        buffer = io.BytesIO()
        container = av.open(buffer, mode="w", format="ogg")
        try:
            try:
                stream = container.add_stream(
                    "libopus", rate=sample_rate, layout="mono")
            except Exception:
                stream = container.add_stream(
                    "opus", rate=sample_rate, layout="mono")
                try:
                    stream.codec_context.options["strict"] = "-2"
                except Exception:
                    pass
            stream.bit_rate = 24000
            pcm16 = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
            frame = av.AudioFrame.from_ndarray(
                pcm16.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = sample_rate
            for packet in stream.encode(frame):
                container.mux(packet)
            for packet in stream.encode(None):
                container.mux(packet)
        finally:
            container.close()
        data = buffer.getvalue()
        return data if len(data) > 200 else None
    except Exception:
        return None


def encode_audio_payload(audio: np.ndarray, base_url: str,
                         prefer_opus: bool = True
                         ) -> tuple[bytes, str, str]:
    """(bytes, tên file, content-type) nhỏ nhất gửi được cho máy chủ."""
    if prefer_opus and base_url not in _OPUS_UNSUPPORTED:
        encoded = opus_bytes(audio)
        if encoded is not None and len(encoded) < len(audio) * 2:
            return encoded, "doan-hop.ogg", "audio/ogg"
    return wav_bytes(audio), "doan-hop.wav", "audio/wav"


def _multipart(fields: dict[str, str], filename: str,
               file_bytes: bytes,
               file_content_type: str = "audio/wav") -> tuple[bytes, str]:
    boundary = f"----BienBanHop{uuid.uuid4().hex}"
    body = io.BytesIO()
    for name, value in fields.items():
        body.write(f"--{boundary}\r\n".encode())
        body.write(
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        body.write(value.encode("utf-8") + b"\r\n")
    body.write(f"--{boundary}\r\n".encode())
    body.write(
        (f'Content-Disposition: form-data; name="file"; '
         f'filename="{filename}"\r\n').encode())
    body.write(f"Content-Type: {file_content_type}\r\n\r\n".encode())
    body.write(file_bytes + b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    return body.getvalue(), f"multipart/form-data; boundary={boundary}"


def _transcribe_once(
    audio: np.ndarray,
    api_key: str,
    model: str = DEFAULT_GROQ_STT_MODEL,
    prompt: str = "",
    timeout: float = 60,
    opener=None,
    base_url: str = GROQ_BASE,
    client_id: str = "",
    source: str = "",
) -> list[dict]:
    """Chép lời một đoạn âm thanh; trả về các đoạn {start, end, text}.

    Tối ưu độ trễ: cắt lặng đầu/cuối, nén Opus 24 kbps khi mã hóa
    được (WAV dự phòng), Cloudflare đi đường raw body thay vì
    multipart để Worker khỏi phân tích form. Worker cũ chưa hỗ trợ
    raw/Opus thì tự lùi multipart/WAV ngay trong câu này và nhớ để
    các câu sau khỏi thử lại.
    """
    trimmed, offset = trim_silence(np.asarray(audio, dtype=np.float32))
    seconds = len(trimmed) / 16000.0
    if not stt_quota_left(seconds):
        raise OnlineAIError(
            "Đã chạm trần tự đặt của gói miễn phí hôm nay, app chuyển "
            "về chép lời offline.", status=429)
    url = f"{base_url.rstrip('/')}/audio/transcriptions"
    payload, filename, audio_type = encode_audio_payload(trimmed, base_url)
    is_opus = audio_type == "audio/ogg"
    use_raw = source == "cloudflare" and base_url not in _RAW_UNSUPPORTED

    def build_request(raw: bool, data: bytes, name: str,
                      ctype: str) -> urllib.request.Request:
        if raw:
            extra = {"Content-Type": ctype, "X-Language": "vi"}
            if prompt:
                extra["X-Initial-Prompt-B64"] = base64.b64encode(
                    prompt[-400:].encode("utf-8")).decode("ascii")
            return urllib.request.Request(
                url, data=data,
                headers=_headers(api_key, client_id, extra),
                method="POST")
        fields = {
            "model": model,
            "language": "vi",
            "response_format": "verbose_json",
            "temperature": "0",
        }
        if prompt:
            fields["prompt"] = prompt[-400:]
        body, content_type = _multipart(fields, name, data, ctype)
        return urllib.request.Request(
            url, data=body,
            headers=_headers(api_key, client_id,
                             {"Content-Type": content_type}),
            method="POST")

    try:
        request = build_request(use_raw, payload, filename, audio_type)
        with _open(request, timeout, opener) as response:
            data = json.loads(response.read().decode("utf-8"))
    except OnlineAIError as exc:
        # Worker cũ (chưa dán bản mới) không hiểu raw body, hoặc máy
        # chủ không nhận Opus: lùi một lần sang multipart/WAV, câu
        # này không mất chữ. Lỗi khác (quota/khóa/mạng) báo ngay.
        if exc.status not in (400, 404, 415, 422) or not (use_raw or is_opus):
            raise
        if use_raw:
            _RAW_UNSUPPORTED.add(base_url)
        if is_opus:
            _OPUS_UNSUPPORTED.add(base_url)
        request = build_request(False, wav_bytes(trimmed),
                                "doan-hop.wav", "audio/wav")
        with _open(request, timeout, opener) as response:
            data = json.loads(response.read().decode("utf-8"))
    _record("stt", seconds)
    segments = []
    for seg in data.get("segments") or []:
        text = str(seg.get("text", "")).strip()
        if text:
            segments.append({
                "start": offset + float(seg.get("start", 0)),
                "end": offset + float(seg.get("end", 0)),
                "text": text,
                "avg_logprob": seg.get("avg_logprob"),
            })
    if not segments and str(data.get("text", "")).strip():
        segments.append({"start": offset, "end": offset + seconds,
                         "text": str(data["text"]).strip(),
                         "avg_logprob": None})
    return segments


STT_FALLBACK_MODEL = "whisper-large-v3"


def transcribe_groq(audio, api_key, model=DEFAULT_GROQ_STT_MODEL, prompt="",
                    timeout=60, opener=None, base_url=GROQ_BASE,
                    client_id="", source=""):
    """Chép lời online; mô hình chính hết hạn mức thì thử mô hình Whisper
    còn lại (hạn mức Free tính riêng theo từng mô hình) trước khi về offline."""
    try:
        return _transcribe_once(audio, api_key, model, prompt, timeout,
                                opener, base_url, client_id, source)
    except OnlineAIError as exc:
        if exc.status != 429 or model == STT_FALLBACK_MODEL:
            raise
        # Trần tự đặt trong app cũng báo 429: chỉ thử tiếp khi máy chủ
        # thật sự từ chối, nhận biết qua thông điệp không chứa "trần tự đặt".
        if "trần tự đặt" in str(exc):
            raise
        return _transcribe_once(audio, api_key, STT_FALLBACK_MODEL, prompt,
                                timeout, opener, base_url, client_id, source)

def chat_groq(
    prompt: str,
    api_key: str,
    model: str = DEFAULT_GROQ_CHAT_MODEL,
    timeout: float = 120,
    opener=None,
    base_url: str = GROQ_BASE,
    client_id: str = "",
) -> str:
    if not chat_quota_left():
        raise OnlineAIError(
            "Đã chạm trần tự đặt của gói miễn phí hôm nay.", status=429)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
        "max_tokens": 2000,
    }
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=_headers(api_key, client_id,
                         {"Content-Type": "application/json"}),
        method="POST",
    )
    with _open(request, timeout, opener) as response:
        data = json.loads(response.read().decode("utf-8"))
    _record("chat")
    try:
        text = str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise OnlineAIError("Groq không trả về nội dung.") from exc
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if not text:
        raise OnlineAIError("Groq trả về nội dung trống.")
    return text


def rewrite_minutes_groq(
    meeting: Meeting,
    organization: str = "",
    place: str = "TP. Hồ Chí Minh",
    api_key: str = "",
    model: str = DEFAULT_GROQ_CHAT_MODEL,
    progress: Optional[ProgressCallback] = None,
    cancel: Optional[threading.Event] = None,
    opener=None,
    base_url: str = GROQ_BASE,
    client_id: str = "",
    current_minutes: str = "",
    new_segments=None,
) -> str:
    """Viết lại biên bản bằng AI online miễn phí (Cloudflare hoặc Groq).

    Cuộc họp ngắn: một lượt viết thẳng phần diễn biến + kết luận theo
    đúng cấu trúc biên bản. Cuộc họp dài: chắt lọc từng phần thành ghi
    chú (ý chính, ý kiến theo người, kết luận thật sự nêu) rồi tổng
    hợp một lượt cuối, thay vì nối các đoạn chép lại với nhau.
    """
    if not api_key.strip():
        raise OnlineAIError(
            "Chưa có khóa/mã truy cập của nguồn API online đang chọn "
            "trong Cài đặt.")
    if not meeting.speech_segments:
        raise OnlineAIError("Chưa có nội dung phát biểu để viết biên bản.")
    if current_minutes.strip() and new_segments:
        # Lượt tăng dần: một yêu cầu duy nhất với biên bản hiện tại +
        # câu mới nhất, thay vì chắt lọc lại toàn bộ cuộc họp.
        new_text = "\n".join(
            f"{seg.speaker}: {seg.text}" for seg in new_segments)
        output = chat_groq(
            build_incremental_prompt(meeting, current_minutes, new_text),
            api_key, model, opener=opener, base_url=base_url,
            client_id=client_id)
        discussion, conclusion = split_rewrite_output(output)
        return render_minutes_text(
            meeting, organization=organization, place=place,
            discussion_override=discussion,
            conclusion_override=conclusion)
    chunks = chunk_transcript(meeting, max_words=1500)  # online: đoạn lớn, ít yêu cầu
    total_steps = len(chunks) if len(chunks) == 1 else len(chunks) + 1

    def ask(prompt: str, step: int, message: str) -> str:
        if cancel is not None and cancel.is_set():
            raise RewriteCancelled("Đã hủy viết lại biên bản.")
        if progress is not None:
            progress(step - 1, total_steps, message)
        try:
            return chat_groq(prompt, api_key, model, opener=opener,
                             base_url=base_url, client_id=client_id)
        except OnlineAIError as exc:
            if exc.status != 429 or "trần tự đặt" in str(exc):
                raise
            # Chạm trần token/phút: chờ một nhịp rồi thử lại một lần.
            if progress is not None:
                progress(step - 1, total_steps,
                         "Chạm hạn mức phút của gói miễn phí, "
                         "chờ 20 giây rồi viết tiếp...")
            for _ in range(20):
                if cancel is not None and cancel.is_set():
                    raise RewriteCancelled("Đã hủy viết lại biên bản.")
                time.sleep(1)
            return chat_groq(prompt, api_key, model, opener=opener,
                             base_url=base_url, client_id=client_id)

    if len(chunks) == 1:
        output = ask(
            build_discussion_prompt(meeting, chunks[0]), 1,
            "Đang viết biên bản bằng AI online miễn phí...")
    else:
        notes: list[str] = []
        for index, chunk in enumerate(chunks, 1):
            notes.append(ask(
                build_chunk_prompt(meeting, chunk, index, len(chunks)),
                index,
                f"Đang chắt lọc phần {index}/{len(chunks)} "
                "bằng AI online miễn phí..."))
            if progress is not None:
                progress(index, total_steps,
                         f"Đã chắt lọc xong phần {index}/{len(chunks)}.")
        output = ask(
            build_discussion_prompt(
                meeting, "\n\n".join(notes), is_notes=True),
            total_steps,
            "Đang tổng hợp biên bản từ các phần đã chắt lọc...")
    if progress is not None:
        progress(total_steps, total_steps, "Đã viết xong biên bản.")
    discussion, conclusion = split_rewrite_output(output)
    return render_minutes_text(
        meeting, organization=organization, place=place,
        discussion_override=discussion,
        conclusion_override=conclusion)
