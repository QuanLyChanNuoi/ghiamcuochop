"""Tự chọn mô hình Gemini miễn phí tốt nhất cho viết lại biên bản.

Trước đây app cố định một tên mô hình (``gemini-2.5-flash``); Google
đổi tên/ngừng mô hình là viết lại lỗi. Nay chế độ mặc định là
``"auto"``: app hỏi danh sách mô hình khóa của người dùng dùng được
(``GET /v1beta/models``), lọc các mô hình Flash/Flash-Lite phù hợp
gói miễn phí, xếp hạng mô hình mới/tốt nhất trước và nhớ kết quả
trong ngày. Mô hình đầu lỗi (không tồn tại/hết hạn mức) thì tự lùi
mô hình kế tiếp. Người dùng vẫn tự nhập tên mô hình được nếu muốn.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

from .settings import APP_HOME

AUTO = "auto"
MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"

# Danh sách dự phòng khi không hỏi được danh sách mô hình (mất mạng,
# khóa chưa dùng được...): các mô hình Flash hiện hành, mới trước.
# Mô hình nào không tồn tại/hết hạn mức sẽ bị bỏ qua khi viết lại.
BUILTIN_CANDIDATES = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
]

# Mô hình không dùng cho viết lại biên bản bằng gói miễn phí: bản Pro
# (thường trả phí/hạn mức rất thấp), tạo ảnh, đọc tiếng, streaming,
# nhúng vector, chép lời chuyên dụng...
_EXCLUDED_PARTS = (
    "pro", "image", "tts", "live", "embedding", "embed", "audio",
    "transcribe", "vision", "robotics", "computer-use", "deep-research",
)
_VERSION_RE = re.compile(r"gemini-(\d+)(?:\.(\d+))?")
_PLAIN_RE = re.compile(r"^gemini-[\d.]+-flash(-lite)?$")


def ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def is_auto(model: str | None) -> bool:
    return (model or "").strip().lower() in ("", AUTO)


def _model_name(entry) -> str:
    if isinstance(entry, str):
        name = entry
    elif isinstance(entry, dict):
        name = str(entry.get("name") or entry.get("id") or "")
    else:
        return ""
    return name.strip().removeprefix("models/")


def _supports_generate_content(entry) -> bool:
    if not isinstance(entry, dict):
        return True
    methods = entry.get("supportedGenerationMethods")
    if not methods:
        return True
    return "generateContent" in methods


def _rank_key(name: str) -> tuple:
    """Khóa xếp hạng: bản ổn định > preview, Flash > Flash-Lite,
    phiên bản cao trước, tên gọn (không hậu tố ngày/snapshot) trước."""
    lowered = name.lower()
    stable = 0 if ("preview" in lowered or "-exp" in lowered) else 1
    not_lite = 0 if "flash-lite" in lowered else 1
    if lowered in ("gemini-flash-latest", "gemini-flash-lite-latest"):
        version = (999, 0)  # bí danh luôn trỏ tới bản Flash mới nhất
    else:
        match = _VERSION_RE.search(lowered)
        version = (int(match.group(1)), int(match.group(2) or 0)) \
            if match else (0, 0)
    plain = 1 if _PLAIN_RE.match(lowered) or lowered.endswith("-latest") else 0
    return (stable, not_lite, version, plain)


def rank_free_flash_models(entries) -> list[str]:
    """Lọc + xếp hạng mô hình Flash miễn phí từ danh sách của Google.

    Nhận danh sách dict (đáp ứng API) hoặc tên mô hình; trả về tên mô
    hình tốt nhất trước, không trùng lặp.
    """
    usable: dict[str, bool] = {}
    for entry in entries or []:
        name = _model_name(entry)
        lowered = name.lower()
        if not name or "flash" not in lowered:
            continue
        if any(part in lowered for part in _EXCLUDED_PARTS):
            continue
        usable[name] = usable.get(name, False) \
            or _supports_generate_content(entry)
    names = [name for name, ok in usable.items() if ok]
    stable = [n for n in names if _rank_key(n)[0] == 1]
    pool = stable or names  # có bản ổn định thì bỏ hẳn preview/exp
    return sorted(pool, key=_rank_key, reverse=True)


def fetch_model_entries(api_key: str, timeout: float = 15,
                        opener=None) -> list[dict]:
    """Hỏi Google danh sách mô hình khóa này dùng được (có phân trang)."""
    entries: list[dict] = []
    page_token = ""
    for _ in range(5):
        query = {"pageSize": "1000"}
        if page_token:
            query["pageToken"] = page_token
        request = urllib.request.Request(
            f"{MODELS_URL}?{urllib.parse.urlencode(query)}",
            headers={"x-goog-api-key": api_key.strip()},
            method="GET")
        open_fn = opener or (
            lambda req, timeout=timeout: urllib.request.urlopen(
                req, timeout=timeout, context=ssl_context()))
        with open_fn(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        entries.extend(data.get("models") or [])
        page_token = str(data.get("nextPageToken") or "")
        if not page_token:
            break
    return entries


def _cache_path(cache_path: str | None = None) -> str:
    return cache_path or os.path.join(APP_HOME, "gemini_model_cache.json")


def _key_hash(api_key: str) -> str:
    return hashlib.sha256(api_key.strip().encode("utf-8")).hexdigest()[:16]


def _load_cache(api_key: str, cache_path: str | None,
                today: str) -> list[str]:
    try:
        with open(_cache_path(cache_path), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    if data.get("key_hash") != _key_hash(api_key) \
            or data.get("date") != today:
        return []
    candidates = [str(c) for c in data.get("candidates") or [] if c]
    return candidates


def _save_cache(api_key: str, candidates: list[str],
                cache_path: str | None, today: str) -> None:
    try:
        path = _cache_path(cache_path)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"key_hash": _key_hash(api_key), "date": today,
                       "candidates": candidates}, handle)
        os.replace(tmp, path)
    except OSError:
        pass


def resolve_candidates(api_key: str, model: str | None = AUTO,
                       timeout: float = 15, opener=None,
                       cache_path: str | None = None,
                       today: str | None = None) -> list[str]:
    """Danh sách mô hình sẽ thử, tốt nhất trước.

    Tự nhập tên mô hình thì chỉ dùng đúng mô hình đó. Chế độ tự động:
    dùng bộ nhớ đệm trong ngày theo khóa, chưa có thì hỏi Google;
    hỏi không được thì lùi danh sách dự phòng có sẵn, không chặn.
    """
    chosen = (model or "").strip()
    if not is_auto(chosen):
        return [chosen.removeprefix("models/")]
    today = today or date.today().isoformat()
    if api_key.strip():
        cached = _load_cache(api_key, cache_path, today)
        if cached:
            return cached
        try:
            ranked = rank_free_flash_models(
                fetch_model_entries(api_key, timeout=timeout,
                                    opener=opener))
        except Exception:
            ranked = []
        if ranked:
            _save_cache(api_key, ranked, cache_path, today)
            return ranked
    return list(BUILTIN_CANDIDATES)


def resolved_label(settings) -> str:
    """Dòng "Đang dùng: ..." cho Cài đặt/huy hiệu."""
    model = (getattr(settings, "gemini_model", "") or "").strip()
    if not is_auto(model):
        return f"Đang dùng: {model} (tự nhập)"
    resolved = (getattr(settings, "gemini_model_resolved", "") or "").strip()
    if resolved:
        return f"Đang dùng: {resolved} (tự động)"
    return "Đang dùng: tự động chọn mô hình Flash miễn phí tốt nhất " \
           "khi viết lại lần đầu"


def fetch_model_entries_via_proxy(proxy_url: str, proxy_token: str,
                                  client_id: str = "",
                                  timeout: float = 15,
                                  opener=None) -> list[dict]:
    """Hỏi danh sách mô hình Gemini dùng chung qua máy chủ trung gian.

    Khóa Gemini thật nằm trên Cloudflare Worker; app chỉ gửi mã truy
    cập chung. Worker trả {models: [{name, supportedGenerationMethods}]}.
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
        proxy_url.rstrip("/") + "/gemini/models",
        data=b"{}", headers=headers, method="POST")
    open_fn = opener or (
        lambda req, timeout=timeout: urllib.request.urlopen(
            req, timeout=timeout, context=ssl_context()))
    with open_fn(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data.get("models") or []


def resolve_candidates_via_proxy(proxy_url: str, proxy_token: str,
                                 model: str | None = AUTO,
                                 client_id: str = "",
                                 timeout: float = 15,
                                 opener=None) -> list[str]:
    """Mô hình sẽ thử cho Gemini dùng chung (tự động = Flash tốt nhất)."""
    chosen = (model or "").strip()
    if not is_auto(chosen):
        return [chosen.removeprefix("models/")]
    try:
        ranked = rank_free_flash_models(fetch_model_entries_via_proxy(
            proxy_url, proxy_token, client_id=client_id,
            timeout=timeout, opener=opener))
    except Exception:
        ranked = []
    return ranked or list(BUILTIN_CANDIDATES)
