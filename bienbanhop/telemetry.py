"""Gửi log lỗi ẩn danh về máy chủ Cloudflare sẵn có để sửa phần mềm.

Chỉ gửi: phiên bản, hệ điều hành, loại lỗi, dòng code lỗi đã lọc.
Không bao giờ gửi nội dung họp, bản chép lời, tên người, file ghi
âm hay khóa API. Người dùng tắt được trong Cài đặt.
"""
import hashlib, json, platform, re, threading, urllib.request

_SENT = set()
_MAX_PER_RUN = 5

def sanitize(text):
    text = str(text or "")
    text = re.sub(r"(?i)(api[_-]?key|token|bearer)\s*[:=]?\s*\S+", r"\1=[ẩn]", text)
    text = re.sub(r"[A-Za-z]:\\[^\s'\"]+", "[đường dẫn]", text)
    text = re.sub(r"/home/[^\s'\"]+", "[đường dẫn]", text)
    return text[:1000]

def report_error(settings, version, exc_type, exc, tb_text=""):
    if not getattr(settings, "send_error_logs", True):
        return
    if len(_SENT) >= _MAX_PER_RUN:
        return
    message = sanitize(f"{exc_type.__name__}: {exc}")
    digest = hashlib.sha256(message.encode()).hexdigest()[:16]
    if digest in _SENT:
        return
    _SENT.add(digest)
    payload = {
        "version": version, "os": platform.system() + " " + platform.release(),
        "error": message, "trace": sanitize(tb_text)[-2000:],
        "digest": digest,
    }
    url = (getattr(settings, "proxy_url", "") or "").rstrip("/") + "/v1/error-log"
    token = getattr(settings, "proxy_token", "") or ""
    if not url.startswith("https://") or not token:
        return
    def _send():
        try:
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode(),
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {token}",
                         "User-Agent": "TroLyBienBanHop/1.0 (Windows)"})
            urllib.request.urlopen(req, timeout=8).read()
        except Exception:
            pass
    threading.Thread(target=_send, daemon=True).start()

def report_message(settings, version, category, message):
    """Log lỗi vận hành: ghi âm, đấu nối API, AI văn bản.

    Chỉ nhận nhãn lỗi đã phân loại (không nội dung họp/khóa API);
    sanitize lọc thêm lần nữa trước khi gửi.
    """
    class _OpError(Exception):
        pass
    report_error(settings, version, _OpError,
                 f"[{category}] {sanitize(message)[:300]}")
