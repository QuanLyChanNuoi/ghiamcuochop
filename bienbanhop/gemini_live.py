"""Chép lời streaming thật qua Gemini Transcribe Live (Live API).

Khác đường chép từng câu (Groq/Cloudflare Whisper: dứt câu mới gửi),
module này mở một WebSocket tới Gemini Live API và gửi âm thanh micro
liên tục theo đoạn ~100 ms; chữ tạm (partial) hiện dần ngay khi người
đang nói, dứt lượt nói (turnComplete) thì chốt thành dòng chép lời.

Giao thức (Live API / BidiGenerateContent):
- Endpoint: wss://generativelanguage.googleapis.com/ws/
  google.ai.generativelanguage.v1beta.GenerativeService.
  BidiGenerateContent?key=<KHÓA GEMINI>
- Tin đầu tiên: {"setup": {"model": "models/gemini-transcribe-live-1",
  "generationConfig": {"responseModalities": ["TEXT"]},
  "inputAudioTranscription": {"languageCodes": ["vi-VN"]},
  "sessionResumption": {}}} — máy chủ trả {"setupComplete": {...}}.
- Âm thanh: {"realtimeInput": {"audio": {"data": <base64 PCM16
  16 kHz mono>, "mimeType": "audio/pcm;rate=16000"}}}
- Nhận: {"serverContent": {"inputTranscription": {"text": ...},
  "turnComplete": true}}; {"goAway": {...}} báo sắp đóng phiên;
  {"sessionResumptionUpdate": {"newHandle": ...}} cho nối phiên.
- Một phiên tối đa ~10 phút: app tự xoay phiên ở phút thứ 9, đệm âm
  thanh trong lúc nối lại để không mất tiếng.

Gói miễn phí Gemini API: mô hình transcribe-live dùng được, hạn mức
theo token/phút; dữ liệu gói miễn phí có thể được Google dùng để cải
thiện sản phẩm (họp nhạy cảm nên cân nhắc). Lỗi kết nối/xác thực/hạn
mức: báo rõ lý do tiếng Việt và báo phía giao diện chuyển về đường
chép từng câu dự phòng, âm thanh vẫn ghi WAV đầy đủ trên máy.
"""
from __future__ import annotations

import base64
import json
import os
import queue
import threading
import time

import numpy as np

WS_ENDPOINT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService."
    "BidiGenerateContent"
)
# Ưu tiên mô hình chép lời streaming chuyên dụng; không có/không được
# cấp quyền thì lùi về tên cũ, cuối cùng là mô hình Live thường kèm
# chép lời đầu vào (âm thanh mô hình trả về bị bỏ qua).
LIVE_MODELS = (
    "gemini-3.8-live",
    "gemini-live-1",
    "gemini-transcribe-live-1",
    "gemini-3.5-transcribe-live",
    "gemini-4-live",
)
SAMPLE_RATE = 16000
CHUNK_SAMPLES = SAMPLE_RATE // 10          # 100 ms mỗi đoạn gửi
SESSION_ROTATE_SEC = 9 * 60                # xoay phiên trước hạn 10 phút
BUFFER_CAP_SEC = 30                        # đệm tối đa khi nối lại
CONNECT_TIMEOUT_SEC = 5.0
# Hạn chót cho phiên ĐẦU TIÊN sau khi bấm ghi: quá hạn này mà chưa
# bắt tay xong thì chuyển dự phòng Groq/Cloudflare ngay và phát lại
# âm thanh đã đệm, không để người dùng chờ vài phút mới có chữ
# (trước đây 3 mô hình x (kết nối 10s + bắt tay 10s) x 3 lần thử lại
# cộng backoff có thể kéo dài nhiều phút).
FIRST_CONNECT_DEADLINE_SEC = 15.0
# Có tiếng nói thật mà quá chừng này giây không nhận được chữ nào thì
# coi như streaming không trả chữ: báo chẩn đoán và chuyển dự phòng
# thay vì để panel chép lời trống im lặng (lỗi v1.0.69).
NO_TEXT_TIMEOUT_SEC = 8.0
# Phiên rớt liên tiếp mà không nhận được chữ nào thì mới chuyển dự
# phòng hẳn; rớt một lần (mạng chập, goAway) thì tự nối lại, giữ
# đệm âm thanh + chữ tạm, không "mất Gemini" giữa buổi họp.
MAX_DROPS_WITHOUT_TEXT = 3
RECONNECT_BACKOFF_SEC = (1.0, 2.0, 4.0, 8.0)
SPEECH_RMS = 0.01          # ngưỡng coi là có tiếng nói trong khối 100ms
SPEECH_SECONDS_NEEDED = 1.0



def debug_log_path() -> str:
    """Đường dẫn nhật ký chẩn đoán streaming (không chứa khóa/chữ)."""
    base = os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "TroLyBienBanHop",
                        "gemini-live-debug.log")


def _model_cache_path(log_path: str | None = None) -> str:
    base = os.path.dirname(log_path or debug_log_path())
    return os.path.join(base, "gemini-live-model.txt")


def cached_live_model(log_path: str | None = None) -> str:
    """Mô hình Live đã bắt tay thành công lần gần nhất (nếu có).

    Nhớ mô hình dùng được để lần ghi sau thử đúng mô hình đó trước,
    khỏi mất thời gian thử lần lượt các tên mô hình không dùng được.
    Chỉ lưu tên mô hình, không lưu khóa/nội dung.
    """
    try:
        with open(_model_cache_path(log_path), encoding="utf-8") as fh:
            model = fh.read().strip()
    except Exception:
        return ""
    return model if model in LIVE_MODELS else ""


def remember_live_model(model: str,
                        log_path: str | None = None) -> None:
    if model not in LIVE_MODELS:
        return
    try:
        path = _model_cache_path(log_path)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(model)
    except Exception:
        pass


def slice_speech_utterances(audio, start_sec: float = 0.0,
                            sample_rate: int = SAMPLE_RATE):
    """Cắt PCM đệm thành câu theo năng lượng (dự phòng khi VAD trống).

    Trả về [(audio_float32, start, end)]: gộp khoảng lặng ngắn,
    câu tối thiểu 0,4 giây, tối đa 15 giây.
    """
    data = np.asarray(audio, dtype=np.float32).reshape(-1)
    if data.size == 0:
        return []
    frame = sample_rate // 10
    frames = [data[i:i + frame] for i in range(0, data.size, frame)]
    rms = [float(np.sqrt(np.mean(np.square(f)))) if f.size else 0.0
           for f in frames]
    peak = max(rms) if rms else 0.0
    threshold = max(0.004, peak * 0.12)
    speech = [r >= threshold for r in rms]
    if not any(speech):
        return []
    spans, i = [], 0
    while i < len(frames):
        if not speech[i]:
            i += 1
            continue
        j, gap = i, 0
        while j + 1 < len(frames):
            if speech[j + 1]:
                j += 1
                gap = 0
            elif gap < 7:      # lặng < 0,7 giây vẫn cùng một câu
                j += 1
                gap += 1
            else:
                break
        end = j - gap
        if end - i + 1 >= 4:    # tối thiểu 0,4 giây
            spans.append((i, end))
        i = j + 1
    out = []
    for a, b in spans:
        seg_start = a * frame
        seg_end = min(data.size, (b + 1) * frame)
        while seg_end - seg_start > 15 * sample_rate:
            cut = seg_start + 15 * sample_rate
            out.append((data[seg_start:cut].copy(),
                        start_sec + seg_start / sample_rate,
                        start_sec + cut / sample_rate))
            seg_start = cut
        out.append((data[seg_start:seg_end].copy(),
                    start_sec + seg_start / sample_rate,
                    start_sec + seg_end / sample_rate))
    return out


class GeminiLiveError(Exception):
    """Lỗi Gemini Live đã dịch sang tiếng Việt để hiện cho người dùng."""


def build_setup_message(model: str, resumption_handle: str = "") -> dict:
    """Tin setup đầu phiên theo đúng dạng dây của Live API."""
    setup: dict = {
        "model": f"models/{model}",
        "generationConfig": {
            # Mô hình transcribe trả chữ; mô hình Live thường chỉ trả
            # âm thanh nên phải xin AUDIO và lấy inputTranscription.
            "responseModalities": (
                ["AUDIO"] if model == "gemini-4-live" else ["TEXT"]),
        },
        # Đúng dạng dây đã kiểm chứng của mô hình transcribe-live:
        # inputAudioTranscription nằm ở cấp setup (không lồng trong
        # generationConfig), mode VERBATIM để chữ chốt là từng câu
        # riêng (SMART trả bản tích lũy cả phiên, dễ nhân đôi).
        # Không gửi realtimeInputConfig/activityHandling: dạng lạ có
        # thể khiến máy chủ im lặng không trả chữ.
        "inputAudioTranscription": {
            "languageCodes": ["vi-VN"], "mode": "VERBATIM"},
        "sessionResumption": (
            {"handle": resumption_handle} if resumption_handle else {}),
    }
    if model == "gemini-4-live":
        setup["systemInstruction"] = {"parts": [{"text": (
            "Bạn chỉ lắng nghe cuộc họp tiếng Việt. Không trả lời, "
            "không bình luận; giữ im lặng tuyệt đối.")}]}
    return {"setup": setup}


def build_audio_message(pcm16: bytes) -> dict:
    """Một đoạn PCM16 16 kHz mono đóng gói realtimeInput.audio."""
    return {"realtimeInput": {"audio": {
        "data": base64.b64encode(pcm16).decode("ascii"),
        "mimeType": "audio/pcm;rate=16000",
    }}}


def float_to_pcm16(block) -> bytes:
    audio = np.asarray(block, dtype=np.float32).reshape(-1)
    return (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()


def _get(data, *names):
    """Lấy trường theo cả camelCase lẫn snake_case (API đổi dạng dây)."""
    if not isinstance(data, dict):
        return None
    for name in names:
        if name in data:
            return data[name]
    return None


def _transcription_text(node) -> tuple[str, bool]:
    """(chữ, đã chốt?) từ một nút inputTranscription/outputTranscription."""
    if isinstance(node, str):
        return node, False
    if not isinstance(node, dict):
        return "", False
    text = _get(node, "text", "transcript", "content") or ""
    if not text and isinstance(node.get("parts"), list):
        text = "".join(str(part.get("text", ""))
                       for part in node["parts"]
                       if isinstance(part, dict))
    finished = bool(_get(node, "finished", "final", "isFinal",
                         "is_final"))
    return str(text), finished


def _find_interim(node, depth: int = 0) -> str:
    """Tìm interimInputTranscription ở bất kỳ độ sâu nào.

    Dạng dây thật có thể lồng interim trong serverContent, ở cấp cao
    nhất, hoặc trong một nút con khác tùy mô hình/phiên bản API;
    chỉ đọc đúng một vị trí là chữ tạm không bao giờ hiện (v1.0.77:
    nhận 120 tin, chốt 8 câu mà chữ tạm vẫn 0).
    """
    if depth > 4 or not isinstance(node, dict):
        return ""
    for key, value in node.items():
        if key in ("interimInputTranscription",
                   "interim_input_transcription"):
            text, _ = _transcription_text(value)
            if text:
                return text
    for value in node.values():
        if isinstance(value, dict):
            found = _find_interim(value, depth + 1)
            if found:
                return found
    return ""


def parse_server_message(message: dict) -> list[tuple[str, object]]:
    """Bóc một tin máy chủ thành các sự kiện (loại, dữ liệu).

    Loại: setup_complete | partial | final | turn_complete | go_away |
    resumption | error. Chấp nhận mọi dạng dây đã gặp của Live API:
    camelCase (serverContent.inputTranscription) và snake_case
    (server_content.input_transcription), chữ trong modelTurn.parts,
    outputTranscription, và transcription nằm ở cấp cao nhất. Bản
    v1.0.69 trên máy thật: phiên báo thành công, có tiếng nói nhưng
    panel chép lời trống — nhiều khả năng chữ đến ở dạng khác với
    dạng duy nhất bản cũ đọc được, nên nay đọc tất cả.
    """
    events: list[tuple[str, object]] = []
    if not isinstance(message, dict):
        return events
    if _get(message, "setupComplete", "setup_complete") is not None:
        events.append(("setup_complete",
                       _get(message, "setupComplete", "setup_complete")))
    if _get(message, "goAway", "go_away") is not None:
        events.append(("go_away", _get(message, "goAway", "go_away")))
    update = _get(message, "sessionResumptionUpdate",
                  "session_resumption_update") or {}
    handle = _get(update, "newHandle", "new_handle")
    if handle:
        events.append(("resumption", handle))
    error = message.get("error")
    if error:
        events.append(("error", error))

    content = _get(message, "serverContent", "server_content") or {}
    # Chữ tạm khi đang nói nằm ở interimInputTranscription — trường
    # bản cũ không đọc, nên panel trống suốt lúc phát biểu. Chữ chốt
    # cả câu nằm ở inputTranscription, kèm generationComplete.
    interim = _find_interim(message)
    if interim:
        events.append(("interim", interim))
    texts: list[tuple[str, bool]] = []
    for node, is_input in (
            (_get(content, "inputTranscription",
                  "input_transcription"), True),
            (_get(message, "inputTranscription",
                  "input_transcription"), True),
            (_get(content, "outputTranscription",
                  "output_transcription"), False)):
        text, finished = _transcription_text(node)
        if text:
            # inputTranscription là bản chốt cả câu, không phải mảnh.
            texts.append((text, True if is_input else finished))
            break  # một nguồn chữ là đủ, tránh nhân đôi cùng câu
    if not texts:
        turn = _get(content, "modelTurn", "model_turn") or {}
        parts = turn.get("parts") or [] if isinstance(turn, dict) else []
        model_text = "".join(
            str(part.get("text", "")) for part in parts
            if isinstance(part, dict))
        if model_text:
            texts.append((model_text, False))
    for text, finished in texts:
        events.append(("final" if finished else "partial", text))
    if _get(content, "turnComplete", "turn_complete") or \
            _get(content, "generationComplete", "generation_complete"):
        events.append(("turn_complete", None))
    return events


def _friendly_error(exc: Exception) -> str:
    text = str(exc)
    lowered = text.lower()
    if any(code in text for code in ("401", "403")) or \
            "api key" in lowered or "permission" in lowered:
        return ("Gemini từ chối khóa API (khóa sai, chưa bật Gemini "
                "API, hoặc dự án chưa được dùng mô hình Live). Kiểm "
                "tra khóa trong Cài đặt hoặc tạo khóa mới tại "
                "aistudio.google.com/apikey.")
    if "429" in text or "quota" in lowered or "resource_exhausted" in lowered:
        return ("Gemini báo hết hạn mức miễn phí của phút này/ngày "
                "này (429). App chuyển về đường chép dự phòng; thử "
                "lại sau ít phút hoặc đổi nguồn API trong Cài đặt.")
    if "1008" in text or "policy" in lowered:
        return ("Gemini đóng phiên streaming (1008: phiên im lặng "
                "quá lâu hoặc vi phạm chính sách). App chuyển về "
                "đường chép dự phòng.")
    return f"Không kết nối được Gemini Transcribe Live: {text}"



def _connect_ws(api_key: str, timeout: float = CONNECT_TIMEOUT_SEC):
    """Mở WebSocket thẳng tới Google bằng khóa riêng của người dùng.

    Khóa chỉ lưu trên máy người dùng (mã hóa DPAPI); không có
    khóa Gemini dùng chung trên máy chủ trung gian.
    """
    try:
        import websocket
    except ImportError as exc:
        raise GeminiLiveError(
            "Bản app này thiếu thư viện WebSocket cho Gemini Live. "
            "Hãy cập nhật app lên bản mới nhất.") from exc
    headers = ["User-Agent: TroLyBienBanHop/1.0 (Windows)"]
    if not (api_key or "").strip():
        raise GeminiLiveError(
            "Chưa có khóa API Gemini riêng trên máy này. Tạo khóa "
            "miễn phí tại aistudio.google.com/apikey rồi dán vào "
            "Cài đặt mục 1.")
    url = f"{WS_ENDPOINT}?key={api_key.strip()}"
    try:
        return websocket.create_connection(
            url, timeout=timeout, header=headers)
    except Exception as exc:
        raise GeminiLiveError(_friendly_error(exc)) from exc


def _handshake(ws, model: str, resumption_handle: str = "",
               timeout: float = CONNECT_TIMEOUT_SEC) -> None:
    """Gửi setup và chờ setupComplete; lỗi thì ném GeminiLiveError."""
    ws.settimeout(timeout)
    ws.send(json.dumps(build_setup_message(model, resumption_handle)))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            raw = ws.recv()
        except Exception as exc:
            raise GeminiLiveError(_friendly_error(exc)) from exc
        if not raw:
            continue
        try:
            message = json.loads(raw)
        except ValueError:
            continue
        for kind, data in parse_server_message(message):
            if kind == "setup_complete":
                return
            if kind == "error":
                raise GeminiLiveError(_friendly_error(
                    Exception(json.dumps(data, ensure_ascii=False))))
    raise GeminiLiveError(
        f"Gemini không xác nhận phiên streaming (mô hình {model}) "
        f"sau {timeout:.0f} giây.")


def check_gemini_live(api_key: str,
                      timeout: float = CONNECT_TIMEOUT_SEC,
                      connect_fn=None) -> str:
    """Kiểm tra kết nối: bắt tay một phiên ngắn, không gửi âm thanh.

    Trả về tên mô hình dùng được; lỗi ném GeminiLiveError tiếng Việt.
    """
    if not (api_key or "").strip():
        raise GeminiLiveError(
            "Chưa có khóa API Gemini riêng trên máy này. Tạo khóa "
            "miễn phí tại aistudio.google.com/apikey rồi dán vào "
            "ô khóa Gemini trong Cài đặt mục 1; chưa có khóa thì "
            "app dùng Groq -> Cloudflare -> offline.")
    if connect_fn is not None:
        connect = connect_fn
    else:
        def connect(key, timeout=timeout):
            return _connect_ws(key, timeout)
    last_error: Exception | None = None
    preferred = cached_live_model()
    models = ((preferred,) + tuple(
        m for m in LIVE_MODELS if m != preferred)) if preferred \
        else LIVE_MODELS
    for model in models:
        ws = None
        try:
            ws = connect(api_key, timeout)
            _handshake(ws, model, timeout=timeout)
            remember_live_model(model)
            return model
        except GeminiLiveError as exc:
            last_error = exc
            # Khóa sai/hết hạn mức thì đổi mô hình cũng vậy: dừng ngay.
            if any(word in str(exc) for word in
                   ("từ chối khóa", "hết hạn mức", "đang bận",
                    "chưa được gắn khóa")):
                raise
        finally:
            if ws is not None:
                try:
                    ws.close()
                except Exception:
                    pass
    raise last_error or GeminiLiveError(
        "Không kết nối được Gemini Transcribe Live.")


class GeminiLiveStreamer:
    """Luồng streaming: nhận PCM từ micro, phát partial/final ra ngoài.

    Callback (gọi từ luồng nền, phía giao diện tự đưa vào hàng đợi):
    - on_partial(text, start_sec): chữ tạm của câu đang nói.
    - on_final(text, start_sec, end_sec): câu đã chốt.
    - on_status(text): trạng thái kết nối/xoay phiên.
    - on_fallback(reason): streaming chết hẳn, giao diện chuyển về
      đường chép từng câu dự phòng (âm thanh vẫn còn trong WAV).
    clock(): giây đã ghi hiện tại (đồng hồ ghi âm của giao diện).
    """

    def __init__(self, api_key: str, *, on_partial, on_final,
                 on_status, on_fallback, clock, connect_fn=None,
                 rotate_sec: float = SESSION_ROTATE_SEC,
                 on_fallback_audio=None, log_path: str | None = None,
                 on_ready=None,
                 first_connect_deadline: float =
                 FIRST_CONNECT_DEADLINE_SEC,
                 ) -> None:
        self.api_key = (api_key or "").strip()
        # Chỉ khóa riêng của người dùng, gọi thẳng Google.
        self.mode = "own"
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_status = on_status
        self.on_fallback = on_fallback
        self.clock = clock
        if connect_fn is not None:
            self._connect_fn = connect_fn
        else:
            def _default_connect(key, timeout=CONNECT_TIMEOUT_SEC):
                return _connect_ws(key, timeout)
            self._connect_fn = _default_connect
        self.rotate_sec = rotate_sec
        self.on_ready = on_ready
        self.first_connect_deadline = first_connect_deadline
        self._started_at = 0.0
        self._ever_healthy = False
        self.model = cached_live_model(log_path)
        self.healthy = False
        self._stopped = threading.Event()
        self._queue: queue.Queue = queue.Queue(
            maxsize=BUFFER_CAP_SEC * 10)  # đoạn 100 ms
        self._pending = np.zeros(0, dtype=np.float32)
        self._partial_text = ""
        self._partial_start = 0.0
        self._resumption_handle = ""
        self._ws = None
        self._sender: threading.Thread | None = None
        self._receiver: threading.Thread | None = None
        self._session_started = 0.0
        self._lock = threading.Lock()
        self._speech_seconds = 0.0     # giây có tiếng nói đã gửi
        self._first_speech_at = 0.0    # mốc monotonic tiếng nói đầu
        self._last_text_at = 0.0       # mốc monotonic chữ gần nhất
        self._no_text_reported = False
        self._dead = False  # fallback hẳn: không tự nối lại nữa
        # Ổn định phiên: thế hệ phiên (luồng nhận cũ không phát chữ
        # trùng), cờ phiên chết do luồng nhận báo, đếm rớt không chữ.
        self._generation = 0
        self._session_dead = threading.Event()
        self._rotate_requested = threading.Event()
        self._drops_without_text = 0
        self._no_text_reconnects = 0
        self._session_text_received = False
        self._session_speech_sent = 0.0
        self._last_committed_text = ""
        self._last_committed_at = 0.0
        self.on_fallback_audio = on_fallback_audio
        self.log_path = log_path or debug_log_path()
        # Bộ đếm chẩn đoán hiện trực tiếp trên dòng trạng thái.
        self.sent_seconds = 0.0
        self.received_messages = 0
        self.message_types: dict[str, int] = {}
        self.partial_chars = 0  # dài nhất từng nhận, không reset
        self.interim_count = 0  # số tin chữ tạm đã nhận
        self.final_count = 0
        self.last_rms = 0.0
        self.last_peak = 0.0
        self._gain = 1.0
        # Đệm PCM đã khuếch đại (tối đa 90 giây) để cắt câu dự
        # phòng nếu streaming không trả chữ mà VAD cũng không có câu.
        self._ring = np.zeros(0, dtype=np.float32)
        self._ring_start_sec = 0.0
        self._log("session_start")

    # -- chẩn đoán --------------------------------------------------
    def _log(self, event: str, **fields) -> None:
        """Ghi nhật ký chẩn đoán: không khóa API, không nội dung chữ."""
        try:
            os.makedirs(os.path.dirname(self.log_path) or ".",
                        exist_ok=True)
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            detail = " ".join(f"{k}={v}" for k, v in fields.items())
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp} {event} {detail}\n")
        except Exception:
            pass

    def stats(self) -> dict:
        return {
            "model": self.model,
            "sent_seconds": round(self.sent_seconds, 1),
            "received_messages": self.received_messages,
            "message_types": dict(self.message_types),
            "partial_chars": self.partial_chars,
            "interim_count": self.interim_count,
            "final_count": self.final_count,
            "gain": round(self._gain, 2),
            "rms": round(self.last_rms, 4),
            "peak": round(self.last_peak, 4),
            "log_path": self.log_path,
        }

    def status_text(self) -> str:
        # Đếm tích lũy: trước đây chữ tạm reset về 0 sau mỗi câu
        # chốt nên giữa hai câu luôn hiện 0, tưởng interim không đến.
        return (f"Gemini Live: gửi {self.sent_seconds:.0f}s · "
                f"nhận {self.received_messages} tin · "
                f"chữ tạm {self.interim_count} lần · "
                f"chốt {self.final_count} câu")

    # -- phía micro -------------------------------------------------
    def feed(self, block) -> None:
        """Nhận khối float32 16 kHz từ callback micro (không chặn)."""
        if self._stopped.is_set():
            return
        audio = np.asarray(block, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return
        self._pending = np.concatenate([self._pending, audio])
        while self._pending.size >= CHUNK_SAMPLES:
            raw = self._pending[:CHUNK_SAMPLES]
            self._pending = self._pending[CHUNK_SAMPLES:]
            # Khuếch đại riêng cho đường gửi Gemini: micro rất nhỏ
            # (đỉnh dưới ngưỡng 0,02 của bộ ghi) vẫn được nâng tới
            # đỉnh ~0,6, tối đa 20 lần, hạ nhanh khi tiếng to.
            raw_peak = float(np.max(np.abs(raw))) if raw.size else 0.0
            if raw_peak > 0.003:
                target = min(20.0, max(1.0, 0.6 / raw_peak))
                if target < self._gain:
                    self._gain = max(target, self._gain * 0.6)
                else:
                    self._gain = min(target, self._gain * 1.25 + 0.1)
            chunk = np.clip(raw * self._gain, -1.0, 1.0)
            self.last_peak = float(np.max(np.abs(chunk))) \
                if chunk.size else 0.0
            rms = float(np.sqrt(np.mean(np.square(chunk)))) \
                if chunk.size else 0.0
            self.last_rms = rms
            if self._ring.size == 0:
                self._ring_start_sec = max(
                    0.0, float(self.clock())
                    - CHUNK_SAMPLES / SAMPLE_RATE)
            self._ring = np.concatenate([self._ring, chunk])
            cap = 90 * SAMPLE_RATE
            if self._ring.size > cap:
                drop = self._ring.size - cap
                self._ring = self._ring[drop:]
                self._ring_start_sec += drop / SAMPLE_RATE
            if rms >= SPEECH_RMS:
                self._speech_seconds += CHUNK_SAMPLES / SAMPLE_RATE
                if not self._first_speech_at:
                    self._first_speech_at = time.monotonic()
            try:
                self._queue.put_nowait(
                    (float_to_pcm16(chunk), rms >= SPEECH_RMS))
            except queue.Full:
                # Đệm đầy (mất mạng lâu): bỏ đoạn cũ nhất, giữ đoạn
                # mới để khi nối lại chữ bám sát cuộc họp; phần bị bỏ
                # vẫn còn trong WAV cho lượt chép lại cuối buổi.
                try:
                    self._queue.get_nowait()
                    self._queue.put_nowait(
                        (float_to_pcm16(chunk), rms >= SPEECH_RMS))
                except queue.Empty:
                    pass

    # -- vòng đời ---------------------------------------------------
    def start(self) -> None:
        self._started_at = time.monotonic()
        self._sender = threading.Thread(
            target=self._run, daemon=True, name="gemini-live")
        self._sender.start()

    def stop(self) -> None:
        """Dừng sạch: chốt chữ tạm còn dở, đóng phiên."""
        self._stopped.set()
        self._generation += 1  # luồng nhận cũ không phát chữ nữa
        self._commit_partial()
        ws = self._ws
        if ws is not None:
            try:
                ws.send(json.dumps(
                    {"realtimeInput": {"audioStreamEnd": True}}))
            except Exception:
                pass
            try:
                ws.close()
            except Exception:
                pass

    # -- nội bộ -----------------------------------------------------
    def _open_session(self):
        """Kết nối + bắt tay, mô hình đã dùng được thử trước.

        Phiên đầu tiên bị giới hạn bởi hạn chót tổng: mỗi mô hình
        chỉ được dùng phần thời gian còn lại, hết hạn thì ném lỗi
        để vòng chạy chuyển dự phòng và phát lại âm thanh đã đệm.
        """
        last_error: Exception | None = None
        models = ((self.model,) + tuple(
            m for m in LIVE_MODELS if m != self.model)) \
            if self.model else LIVE_MODELS
        for model in models:
            timeout = CONNECT_TIMEOUT_SEC
            if not self._ever_healthy and self._started_at:
                remaining = (self._started_at
                             + self.first_connect_deadline
                             - time.monotonic())
                if remaining <= 0.5:
                    raise GeminiLiveError(
                        "Gemini Live kết nối quá chậm ở đầu buổi; "
                        "app chuyển dự phòng ngay để có chữ sớm, "
                        "âm thanh đã đệm được phát lại.")
                timeout = max(1.0, min(timeout, remaining / 2))
            ws = None
            try:
                ws = self._connect_fn(self.api_key, timeout)
                _handshake(ws, model,
                           resumption_handle=self._resumption_handle,
                           timeout=timeout)
                self.model = model
                remember_live_model(model, self.log_path)
                self._session_started = time.monotonic()
                self._log("setup_complete", model=model)
                return ws
            except GeminiLiveError as exc:
                last_error = exc
                if ws is not None:
                    try:
                        ws.close()
                    except Exception:
                        pass
                if any(word in str(exc) for word in
                       ("từ chối khóa", "hết hạn mức", "đang bận",
                        "chưa được gắn khóa")):
                    raise
        raise last_error or GeminiLiveError(
            "Không kết nối được Gemini Transcribe Live.")

    def _run(self) -> None:
        failures = 0
        while not self._stopped.is_set() and not self._dead:
            try:
                ws = self._open_session()
            except Exception as exc:  # lỗi lạ cũng không chết lặng
                if not isinstance(exc, GeminiLiveError):
                    exc = GeminiLiveError(_friendly_error(exc))
                failures += 1
                if not self._ever_healthy and self._started_at and \
                        time.monotonic() - self._started_at >= \
                        self.first_connect_deadline:
                    self._fallback_now(str(exc))
                    return
                if failures >= 3 or any(
                        word in str(exc) for word in
                        ("từ chối khóa", "hết hạn mức")):
                    self._fallback_now(str(exc))
                    return
                self.on_status(
                    f"Gemini Live chưa kết nối được ({exc}); đang thử "
                    f"lại, âm thanh vẫn ghi xuống máy...")
                backoff = RECONNECT_BACKOFF_SEC[
                    min(failures - 1, len(RECONNECT_BACKOFF_SEC) - 1)]
                self._stopped.wait(backoff)
                continue
            failures = 0
            self._ws = ws
            self.healthy = True
            self._ever_healthy = True
            if self.on_ready is not None:
                try:
                    self.on_ready(self.model)
                except Exception:
                    pass
            self._generation += 1
            generation = self._generation
            self._session_dead.clear()
            self._rotate_requested.clear()
            self._session_text_received = False
            self._session_speech_sent = 0.0
            # Sau bắt tay phải bỏ timeout 10 giây của handshake:
            # để nguyên thì recv() ném timeout sau ~10 giây im lặng,
            # luồng nhận chết lặng, người gửi vẫn gửi vào phiên đã
            # chết và Gemini "mất" ngay sau khi bấm ghi âm.
            try:
                ws.settimeout(1.0)
            except Exception:
                pass
            mode_label = "khóa riêng"
            self.on_status(
                f"🌐 Đang chép lời streaming thật bằng Gemini "
                f"({mode_label}, {self.model}) - chữ hiện ngay khi "
                "đang nói.")
            # Chữ tạm của phiên trước còn dở: hiện lại ngay, không
            # để dòng chữ đang nghe biến mất khi nối lại.
            with self._lock:
                partial = self._partial_text.strip()
                partial_start = self._partial_start
            if partial:
                self.on_partial(partial, partial_start)
            self._receiver = threading.Thread(
                target=self._receive_loop, args=(ws, generation),
                daemon=True, name="gemini-live-recv")
            self._receiver.start()
            outcome = "rotate"
            try:
                outcome = self._send_loop(ws, generation)
            except Exception as exc:
                if self._stopped.is_set():
                    return
                outcome = "dropped"
                drop_reason = _friendly_error(exc)
            else:
                drop_reason = ""
            try:
                ws.close()
            except Exception:
                pass
            if self._stopped.is_set() or self._dead:
                return
            if outcome == "rotate":
                # Xoay phiên theo lịch/goAway: mở phiên mới kèm
                # handle nối phiên, đệm âm thanh + chữ tạm giữ nguyên.
                self.on_status(
                    "Đang nối phiên Gemini Live mới, chữ vẫn hiện "
                    "liên tục...")
                continue
            if outcome == "no_text_reconnect":
                self.on_status(
                    "Gemini Live nhận tiếng nhưng chưa trả chữ; đang "
                    "nối lại phiên mới, âm thanh được đệm lại...")
                continue
            # Phiên rớt thật: nối lại với backoff, chỉ chuyển dự
            # phòng hẳn khi rớt liên tiếp mà không có chữ nào.
            self.healthy = False
            if self._session_text_received:
                self._drops_without_text = 0
            else:
                self._drops_without_text += 1
            self._log("session_dropped", reason=drop_reason[:120],
                      drops=self._drops_without_text)
            if self._drops_without_text >= MAX_DROPS_WITHOUT_TEXT:
                self._fallback_now(
                    "Phiên Gemini Live bị ngắt liên tục "
                    f"({drop_reason or 'mất kết nối'}) và không trả "
                    "chữ. App tự chuyển về chép từng câu dự phòng; "
                    "phần đã nói vẫn còn trong file ghi âm.")
                return
            self.on_status(
                "Phiên Gemini Live bị ngắt"
                + (f" ({drop_reason})" if drop_reason else "")
                + "; đang nối lại, âm thanh được đệm lại, chữ tạm "
                  "được giữ nguyên...")
            backoff = RECONNECT_BACKOFF_SEC[
                min(self._drops_without_text,
                    len(RECONNECT_BACKOFF_SEC) - 1)]
            self._stopped.wait(backoff)

    def _fallback_now(self, reason: str) -> None:
        """Chuyển dự phòng hẳn, kèm phát lại âm thanh đã đệm."""
        if self._dead:
            return
        self._dead = True
        self.healthy = False
        self._log("fallback", reason=reason[:160])
        if self.on_fallback_audio is not None:
            try:
                utterances = slice_speech_utterances(
                    self._ring, self._ring_start_sec)
                if utterances:
                    self.on_fallback_audio(utterances)
            except Exception:
                pass
        self.on_fallback(reason)

    def _send_loop(self, ws, generation: int = 0) -> str:
        """Gửi âm thanh; trả rotate|no_text_reconnect|dropped."""
        while not self._stopped.is_set():
            if generation and generation != self._generation:
                return "dropped"
            if self._rotate_requested.is_set():
                return "rotate"
            if self._session_dead.is_set():
                return "dropped"
            if time.monotonic() - self._session_started >= self.rotate_sec:
                return "rotate"
            watchdog = self._check_no_text_watchdog()
            if watchdog:
                return watchdog
            try:
                item = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if isinstance(item, tuple):
                chunk, is_speech = item
            else:  # tương thích đệm cũ
                chunk, is_speech = item, False
            ws.send(json.dumps(build_audio_message(chunk)))
            self.sent_seconds += CHUNK_SAMPLES / SAMPLE_RATE
            if is_speech:
                self._session_speech_sent += CHUNK_SAMPLES / SAMPLE_RATE
        return "dropped"

    def _check_no_text_watchdog(self) -> str:
        """"" nếu ổn; "no_text_reconnect" nối lại một lần trước khi
        "fallback" hẳn. Chỉ tính tiếng nói ĐÃ GỬI trong phiên này
        và thời gian từ lúc phiên mở/chữ gần nhất: trước đây tiếng
        nói đệm trước khi kết nối xong cũng tính, nên kết nối chậm
        là watchdog bắn ngay khi vừa bấm ghi, Gemini biến mất."""
        if self._no_text_reported:
            return ""
        if self._session_speech_sent < SPEECH_SECONDS_NEEDED:
            return ""
        anchor = max(self._session_started, self._last_text_at)
        if not anchor:
            return ""
        if time.monotonic() - anchor < NO_TEXT_TIMEOUT_SEC:
            return ""
        if self._session_text_received:
            # Đã có chữ trong phiên này mà im lặng lâu: có thể chỉ
            # là khoảng lặng họp; không giết phiên đang tốt.
            return ""
        self._log("watchdog_no_text", model=self.model,
                  sent_seconds=round(self.sent_seconds, 1),
                  received=self.received_messages,
                  types=self.message_types,
                  gain=round(self._gain, 2),
                  rms=round(self.last_rms, 4),
                  peak=round(self.last_peak, 4),
                  reconnects=self._no_text_reconnects)
        if self._no_text_reconnects < 1:
            self._no_text_reconnects += 1
            return "no_text_reconnect"
        self._no_text_reported = True
        self._fallback_now(
            "Gemini Live đã kết nối và nhận tiếng nói nhưng "
            f"{NO_TEXT_TIMEOUT_SEC:.0f} giây không trả chữ nào, "
            "kể cả sau khi nối lại phiên mới. App tự chuyển về "
            "chép từng câu dự phòng để chữ vẫn hiện; phần đã nói "
            "vẫn còn trong file ghi âm.")
        return "fallback"

    def _receive_loop(self, ws, generation: int = 0) -> None:
        while not self._stopped.is_set():
            if generation and generation != self._generation:
                return  # phiên cũ: không phát chữ trùng
            try:
                raw = ws.recv()
            except Exception as exc:
                # Timeout recv là bình thường lúc im lặng: chờ tiếp,
                # tuyệt đối không chết lặng như trước.
                if isinstance(exc, TimeoutError) or \
                        "timeout" in type(exc).__name__.lower() or \
                        "timed out" in str(exc).lower():
                    continue
                if generation == self._generation:
                    # Báo cho luồng gửi biết phiên đã chết để nối
                    # lại ngay thay vì gửi vào hư không.
                    self._session_dead.set()
                    try:
                        ws.close()
                    except Exception:
                        pass
                return
            if not raw:
                continue
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            self.received_messages += 1
            events = parse_server_message(message)
            if not events:
                self.message_types["unknown"] = \
                    self.message_types.get("unknown", 0) + 1
                if self.message_types["unknown"] <= 5:
                    self._log("unknown_message",
                              keys=",".join(sorted(message)[:6]))
            for kind, data in events:
                self.message_types[kind] = \
                    self.message_types.get(kind, 0) + 1
                if kind == "interim":
                    self._session_text_received = True
                    self._drops_without_text = 0
                    self._set_interim(str(data))
                elif kind == "partial":
                    self._session_text_received = True
                    self._drops_without_text = 0
                    self._append_partial(str(data))
                elif kind == "final":
                    self._session_text_received = True
                    self._drops_without_text = 0
                    self._append_partial(str(data))
                    self._commit_partial()
                elif kind == "turn_complete":
                    self._commit_partial()
                elif kind == "resumption":
                    self._resumption_handle = str(data)
                elif kind == "go_away":
                    # Máy chủ sắp đóng: giữ chữ tạm + đệm, đóng để
                    # vòng gửi nối phiên mới ngay (xoay phiên).
                    self._log("go_away")
                    try:
                        ws.close()
                    except Exception:
                        pass
                    if generation == self._generation:
                        self._rotate_requested.set()
                        self._session_dead.set()
                    return
                elif kind == "error":
                    server_text = json.dumps(
                        data, ensure_ascii=False)[:300]
                    self._log("server_error", detail=server_text)
                    self.on_status(
                        "Gemini Live báo lỗi từ máy chủ: "
                        + _friendly_error(Exception(server_text)))

    def _set_interim(self, text: str) -> None:
        """Chữ tạm interim: bản sửa mới nhất thay bản cũ, không nối."""
        self._last_text_at = time.monotonic()
        with self._lock:
            if not self._partial_text:
                self._partial_start = float(self.clock())
            self._partial_text = text
            start = self._partial_start
        self.interim_count += 1
        self.partial_chars = max(self.partial_chars, len(text.strip()))
        if text.strip():
            self.on_partial(text.strip(), start)

    def _append_partial(self, fragment: str) -> None:
        if not self._last_text_at:
            self._log("first_text", chars=len(fragment),
                      sent_seconds=round(self.sent_seconds, 1))
        self._last_text_at = time.monotonic()
        self.partial_chars = max(self.partial_chars, len(fragment))
        with self._lock:
            if not self._partial_text:
                self._partial_start = float(self.clock())
            # Mảnh chữ có thể là phần nối tiếp hoặc bản đầy đủ của
            # câu đang nói; nhận diện bản đầy đủ để không nhân đôi.
            if fragment.startswith(self._partial_text):
                self._partial_text = fragment
            elif not self._partial_text.endswith(fragment):
                self._partial_text += fragment
            text = self._partial_text.strip()
            start = self._partial_start
        if text:
            self.on_partial(text, start)

    def _commit_partial(self) -> None:
        with self._lock:
            text = self._partial_text.strip()
            start = self._partial_start
            self._partial_text = ""
        if text:
            now = time.monotonic()
            if text == self._last_committed_text and \
                    now - self._last_committed_at < 30.0:
                return  # phiên nối lại gửi trùng câu đã chốt
            self._last_committed_text = text
            self._last_committed_at = now
            self.final_count += 1
            self._log("final", chars=len(text),
                      interim=self.interim_count,
                      types=self.message_types)
            self.on_final(text, start, float(self.clock()))
