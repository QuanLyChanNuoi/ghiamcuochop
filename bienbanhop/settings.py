"""Cài đặt người dùng, lưu cục bộ tại ~/BienBanHop/settings.json."""
from __future__ import annotations

import base64
import json
import os
import sys
import uuid
from dataclasses import asdict, dataclass, field

APP_HOME = os.path.join(os.path.expanduser("~"), "BienBanHop")

# Máy chủ dùng chung của nhóm (3-5 người): địa chỉ điền sẵn khi cài app.
# Mã truy cập chung KHÔNG nằm trong mã nguồn công khai; bản đóng gói
# chính thức kèm file proxy_defaults.json sinh lúc build từ secret
# SHARED_APP_TOKEN trên GitHub Actions (file này bị .gitignore).
DEFAULT_PROXY_URL = "https://tro-ly-bien-ban-hop.qlcn.workers.dev"


def bundled_proxy_token() -> str:
    """Đọc mã truy cập chung đóng gói kèm bản cài (thiếu file -> rỗng)."""
    candidates = []
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(os.path.join(bundle_dir, "proxy_defaults.json"))
    candidates.append(os.path.join(
        os.path.dirname(os.path.abspath(sys.executable)),
        "proxy_defaults.json"))
    candidates.append(os.path.join(os.getcwd(), "proxy_defaults.json"))
    candidates.append(os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "proxy_defaults.json"))
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            token = str(data.get("proxy_token", "")).strip()
            if token:
                return token
        except (OSError, ValueError, AttributeError):
            continue
    return ""

APP_NAME = "Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi"
COPYRIGHT_LINE = (
    "Bản quyền thuộc về: Phòng Quản lý chăn nuôi - "
    "Chi cục Chăn nuôi và Thú y Thành phố Hồ Chí Minh"
)
AUTHOR_LINE = "Tác giả: Nguyễn Luật Định"

DEFAULT_GLOSSARY = (
    "Chi cục Chăn nuôi và Thú y, tổng đàn, cơ sở chăn nuôi, hộ chăn nuôi, "
    "trạm khu vực, kiểm dịch động vật, giết mổ, dịch tả lợn châu Phi, "
    "lở mồm long móng, cúm gia cầm, viêm da nổi cục, tai xanh, "
    "heo, trâu bò, dê cừu, gia cầm, chim yến, chó mèo, "
    "CS1, CS2, CS3, KV1, KV2, KV3, KV4, KV5, KV6, KV7, KV8, KV9"
)


@dataclass
class Settings:
    model: str = "large-v3-turbo"
    device: str = "cpu"  # cpu | cuda
    quality: str = "balanced"  # fast | balanced | accurate
    microphone: str = ""  # tên thiết bị, rỗng = mặc định hệ thống
    theme: str = "light"  # light | dark | system
    # Cỡ giao diện/chữ người dùng tự chọn trong Cài đặt mục 5, nhân
    # vào tỷ lệ tự thích ứng theo màn hình (10-32 inch): 0.85 Nhỏ,
    # 1.0 Vừa (mặc định, chữ đã +2 size), 1.15 Lớn, 1.30 Rất lớn.
    ui_scale: float = 1.0
    template: str = "co_quan_doanh_nghiep"
    organization: str = "CHI CỤC CHĂN NUÔI VÀ THÚ Y TP.HCM"
    place: str = "TP. Hồ Chí Minh"
    default_chair: str = ""
    default_secretary: str = ""
    glossary: str = DEFAULT_GLOSSARY
    auto_check_update: bool = True
    send_error_logs: bool = True  # log lỗi ẩn danh, tắt được trong Cài đặt
    # Sau khi dừng ghi, tự chép lại toàn bộ WAV ở beam 5 để thay bản
    # realtime (giữ tên người nói theo mốc thời gian). Tắt được trong
    # Cài đặt; hủy giữa chừng thì giữ nguyên bản realtime.
    auto_final_transcribe: bool = True
    # Tự viết lại biên bản bằng AI trong lúc họp (công tắc ở cột phải
    # đồng bộ với mục 3 trong Cài đặt).
    auto_rewrite_minutes: bool = True
    # Dừng ghi là tự xuất ngay file Word biên bản vào Documents/
    # BienBanHop (hoặc thư mục tự chọn ở export_folder) để họp xong
    # có file dùng luôn, không phải bấm Xuất Word nữa.
    auto_export_word: bool = True
    export_folder: str = ""  # rỗng = Documents/BienBanHop
    # Tự nhận diện người phát biểu theo giọng (offline, chỉ numpy):
    # mỗi người một nhãn "Người nói N" và một màu riêng cho sóng âm +
    # dòng chép lời. Bấm thẻ tên thành phần vẫn thắng và cụm giọng học
    # tên đó. Tắt thì quay về chọn người nói thủ công bằng thẻ tên.
    auto_diarization: bool = True
    # Viết lại biên bản bằng AI online miễn phí (Groq). Máy cơ quan yếu
    # không chạy AI cục bộ nữa; Gemini là lựa chọn thay thế.
    ai_provider: str = "auto"  # auto | groq | gemini ("local" cũ -> auto)
    # Cờ tương thích bản cũ, nay suy ra từ việc đã có khóa Gemini
    # riêng của người dùng trên máy này hay chưa: một khóa riêng cho
    # cả Transcribe Live (streaming) và viết lại biên bản.
    ai_enabled: bool = False
    # Đã hiện hộp nhắc nhập khóa Gemini riêng lần đầu (hoặc bấm
    # "Để sau"): không nhắc lại nữa, nhập sau trong Cài đặt mục 1.
    gemini_prompt_dismissed: bool = False
    gemini_api_key: str = ""
    # Mô hình Gemini viết lại biên bản: "auto" (mặc định, khuyên dùng)
    # = tự chọn mô hình Flash miễn phí tốt nhất khóa dùng được, lỗi
    # thì tự lùi mô hình kế tiếp; hoặc tự nhập tên mô hình cụ thể.
    # Cài đặt cũ đã tự nhập tên mô hình vẫn giữ nguyên.
    gemini_model: str = "auto"
    # Mô hình tự động đã chọn/viết thành công gần nhất (để hiện trong
    # Cài đặt "Đang dùng: ... (tự động)").
    gemini_model_resolved: str = ""
    # AI online MIỄN PHÍ (Groq Free) + tự chuyển đổi offline. Mặc định
    # tắt: chỉ khi người dùng tự nhập khóa miễn phí và bật cho phép thì
    # âm thanh/nội dung mới được gửi ra ngoài khi có mạng. Hết hạn mức
    # miễn phí hoặc mất mạng, app tự quay về xử lý trên máy.
    online_enabled: bool = True  # điền sẵn máy chủ dùng chung khi cài
    # Nguồn API online miễn phí đang chọn, chuyển qua lại trong Cài đặt:
    # "cloudflare" = máy chủ chung Cloudflare Workers AI (địa chỉ + mã
    # truy cập chung), "groq" = gọi thẳng Groq bằng khóa cá nhân,
    # "gemini_live" = Gemini Transcribe Live streaming thật (khóa
    # Gemini ở gemini_api_key, chữ hiện ngay khi đang nói).
    # Chuyển nguồn không xóa địa chỉ/mã/khóa của nguồn còn lại.
    online_source: str = "cloudflare"  # cloudflare | groq | gemini_live
    # Nguồn người dùng TỰ chọn trong Cài đặt (đổi thẻ nguồn rồi Lưu):
    # nguồn đó được dùng trước ngay từ câu kế tiếp, lỗi thì dự phòng
    # theo thứ tự còn lại. Rỗng = tự động theo ưu tiên cố định
    # Gemini -> Groq -> Cloudflare. Tách khỏi online_source (giá trị
    # mặc định cũ "cloudflare") để mặc định không phá thứ tự ưu tiên.
    online_preferred_source: str = ""
    groq_api_key: str = ""
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_chat_model: str = "qwen/qwen3.8-27b"
    stt_mode: str = "auto"  # auto | offline | online
    # Máy chủ trung gian dùng chung (Cloudflare Worker): khóa Groq nằm
    # trên máy chủ, người dùng chỉ nhập địa chỉ + mã truy cập chung.
    proxy_url: str = DEFAULT_PROXY_URL
    proxy_token: str = ""

    # API dùng chung chỉ phục vụ 1 máy tại một thời điểm: mỗi máy có một
    # mã định danh ổn định để máy chủ nhận biết ai đang dùng.
    client_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    # Cờ cũ: True khi đã đăng ký khóa Groq cá nhân. Nay nguồn đang chọn
    # nằm ở online_source; cờ này chỉ giữ đồng bộ để bản cũ đọc được.
    use_personal_api: bool = False

    def __post_init__(self) -> None:
        # Snap về một mốc preset hợp lệ (file cũ chưa có trường này
        # thì mặc định 1.0; giá trị lạ cũng về mốc gần nhất).
        from .display import clamp_user_ui_scale
        self.ui_scale = clamp_user_ui_scale(self.ui_scale)
        self.gemini_api_key = (self.gemini_api_key or "").strip()
        # Gemini chỉ sẵn sàng khi người dùng đã nhập khóa riêng
        # của họ trên máy này; không có khóa Gemini dùng chung.
        self.ai_enabled = bool(self.gemini_api_key)
        if not (self.gemini_model or "").strip():
            self.gemini_model = "auto"
        if self.online_source not in ("cloudflare", "groq", "gemini_live"):
            self.online_source = "groq" if self.use_personal_api else "cloudflare"
        self.use_personal_api = self.online_source == "groq"
        if self.online_preferred_source not in (
                "", "cloudflare", "groq", "gemini_live"):
            self.online_preferred_source = ""
        if not self.proxy_url:
            self.proxy_url = DEFAULT_PROXY_URL
        if not self.proxy_token:
            self.proxy_token = bundled_proxy_token()
        self.ai_enabled = bool(self.gemini_api_key)

    @property
    def beam_size(self) -> int:
        return {"fast": 1, "balanced": 3, "accurate": 5}.get(self.quality, 3)

SECRET_FIELDS = ("gemini_api_key", "groq_api_key", "proxy_token")
_DPAPI_PREFIX = "dpapi:"


def _dpapi(data: bytes, protect: bool) -> bytes | None:
    """Windows DPAPI: mã hóa gắn với tài khoản Windows hiện tại."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD),
                        ("pbData", ctypes.POINTER(ctypes.c_char))]

        crypt32 = ctypes.windll.crypt32
        kernel32 = ctypes.windll.kernel32
        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = Blob()
        fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        if not fn(ctypes.byref(blob_in), None, None, None, None, 0,
                  ctypes.byref(blob_out)):
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _protect_secret(value: str) -> str:
    if not value or value.startswith(_DPAPI_PREFIX):
        return value
    encrypted = _dpapi(value.encode("utf-8"), True)
    if encrypted is None:
        return value  # không phải Windows: giữ nguyên như cũ
    return _DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")


def _unprotect_secret(value: str) -> str:
    if not value or not value.startswith(_DPAPI_PREFIX):
        return value
    try:
        raw = base64.b64decode(value[len(_DPAPI_PREFIX):])
    except Exception:
        return ""
    decrypted = _dpapi(raw, False)
    return decrypted.decode("utf-8") if decrypted else ""


def resolve_shared_gemini_key(values: dict) -> str:
    """Gộp khóa Gemini cũ/mới thành một khóa riêng duy nhất trên máy.

    Bản cũ từng hiển thị hai ô khóa Gemini (streaming và viết lại biên
    bản). Nếu file cài đặt còn trường khóa riêng cho streaming, ô nào
    đã được điền sẽ được giữ; khi cả hai đều có và khác nhau, ưu tiên
    khóa của tính năng đang được chọn để không làm hỏng cấu hình hiện
    tại. Giá trị trả về luôn lưu vào ``gemini_api_key``.
    """
    shared = _unprotect_secret(str(values.get("gemini_api_key") or "")).strip()
    legacy = ""
    for name in ("gemini_live_api_key", "gemini_streaming_api_key"):
        candidate = _unprotect_secret(str(values.get(name) or "")).strip()
        if candidate:
            legacy = candidate
            break
    if shared and legacy and shared != legacy:
        if values.get("online_source") == "gemini_live":
            return legacy
        return shared
    return shared or legacy



def should_prompt_gemini_key(settings) -> bool:
    """Hiện hộp nhắc nhập khóa Gemini riêng đúng một lần.

    Chỉ khi chưa có khóa riêng, chưa từng bấm "Để sau"/đóng hộp
    nhắc và AI online đang bật. Có khóa rồi hoặc đã từ chối thì
    không bao giờ nhắc lại; muốn nhập sau vào Cài đặt mục 1.
    """
    return bool(getattr(settings, "online_enabled", False)
                and not (getattr(settings, "gemini_api_key", "") or "").strip()
                and not getattr(settings, "gemini_prompt_dismissed", False))


def settings_path() -> str:
    return os.path.join(APP_HOME, "settings.json")


def load_settings() -> Settings:
    path = settings_path()
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        known = {f.name for f in Settings.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        values = {k: v for k, v in data.items() if k in known}
        # Nâng cấp: file cài đặt cũ chưa có online_source thì suy ra từ
        # cờ use_personal_api cũ (đã đăng ký khóa cá nhân -> Groq).
        if values.get("online_source") not in ("cloudflare", "groq", "gemini_live"):
            values["online_source"] = (
                "groq" if values.get("use_personal_api") else "cloudflare")
        # Một khóa Gemini riêng cho streaming + viết lại biên bản;
        # khóa điền ở bất kỳ ô cũ nào cũng được chuyển về trường này.
        values["gemini_api_key"] = resolve_shared_gemini_key(
            {**data, "online_source": values["online_source"]})
        settings = Settings(**values)
        for name in SECRET_FIELDS:
            setattr(settings, name, _unprotect_secret(getattr(settings, name)))
        # Nâng cấp một lần: máy đang dùng mặc định cũ "small" chuyển lên
        # large-v3-turbo cho chép lời chính xác hơn.
        if settings.ai_provider not in ("auto", "groq", "gemini"):
            settings.ai_provider = "auto"  # "local" (Ollama) đã bị gỡ bỏ
        if not settings.client_id:
            settings.client_id = str(uuid.uuid4())
        # Địa chỉ/mã máy chủ chung luôn điền sẵn để chuyển về nguồn
        # Cloudflare là dùng ngay, kể cả đang chọn nguồn Groq.
        if not settings.proxy_url:
            settings.proxy_url = DEFAULT_PROXY_URL
        if not settings.proxy_token:
            settings.proxy_token = bundled_proxy_token()
        if settings.model == "small" and not data.get("model_upgraded_v2"):
            settings.model = "large-v3-turbo"
        return settings
    except (OSError, ValueError, TypeError):
        return Settings()


def save_settings(settings: Settings) -> None:
    os.makedirs(APP_HOME, exist_ok=True)
    path = settings_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        payload = asdict(settings)
        for name in SECRET_FIELDS:
            payload[name] = _protect_secret(payload[name])
        payload["model_upgraded_v2"] = True
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
