"""Cài đặt người dùng, lưu cục bộ tại ~/BienBanHop/settings.json."""
from __future__ import annotations

import base64
import json
import os
from dataclasses import asdict, dataclass, field

APP_HOME = os.path.join(os.path.expanduser("~"), "BienBanHop")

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
    template: str = "co_quan_doanh_nghiep"
    organization: str = "CHI CỤC CHĂN NUÔI VÀ THÚ Y TP.HCM"
    place: str = "TP. Hồ Chí Minh"
    default_chair: str = ""
    default_secretary: str = ""
    glossary: str = DEFAULT_GLOSSARY
    auto_check_update: bool = True
    # Sau khi dừng ghi, tự chép lại toàn bộ WAV ở beam 5 để thay bản
    # realtime (giữ tên người nói theo mốc thời gian). Tắt được trong
    # Cài đặt; hủy giữa chừng thì giữ nguyên bản realtime.
    auto_final_transcribe: bool = True
    # Tự nhận diện người phát biểu theo giọng (offline, chỉ numpy):
    # mỗi người một nhãn "Người nói N" và một màu riêng cho sóng âm +
    # dòng chép lời. Bấm thẻ tên thành phần vẫn thắng và cụm giọng học
    # tên đó. Tắt thì quay về chọn người nói thủ công bằng thẻ tên.
    auto_diarization: bool = True
    # Viết lại biên bản bằng AI. Mặc định dùng AI cục bộ qua Ollama
    # (Qwen3-4B, chạy offline, tối ưu cho máy CPU yếu); Gemini là lựa chọn
    # thay thế cần mạng và khóa API riêng, mặc định tắt.
    ai_provider: str = "auto"  # auto | local | groq | gemini
    local_model: str = "qwen3:4b"
    ollama_host: str = "http://127.0.0.1:11434"
    auto_offline_setup: bool = False  # tự cài ngầm Ollama + mô hình
    ai_enabled: bool = False
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    # AI online MIỄN PHÍ (Groq Free) + tự chuyển đổi offline. Mặc định
    # tắt: chỉ khi người dùng tự nhập khóa miễn phí và bật cho phép thì
    # âm thanh/nội dung mới được gửi ra ngoài khi có mạng. Hết hạn mức
    # miễn phí hoặc mất mạng, app tự quay về xử lý trên máy.
    online_enabled: bool = False
    groq_api_key: str = ""
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_chat_model: str = "qwen/qwen3.8-27b"
    stt_mode: str = "auto"  # auto | offline | online
    # Máy chủ trung gian dùng chung (Cloudflare Worker): khóa Groq nằm
    # trên máy chủ, người dùng chỉ nhập địa chỉ + mã truy cập chung.
    proxy_url: str = ""
    proxy_token: str = ""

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


def settings_path() -> str:
    return os.path.join(APP_HOME, "settings.json")


def load_settings() -> Settings:
    path = settings_path()
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        known = {f.name for f in Settings.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        settings = Settings(**{k: v for k, v in data.items() if k in known})
        for name in SECRET_FIELDS:
            setattr(settings, name, _unprotect_secret(getattr(settings, name)))
        # Nâng cấp một lần: máy đang dùng mặc định cũ "small" chuyển lên
        # large-v3-turbo cho chép lời chính xác hơn.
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
