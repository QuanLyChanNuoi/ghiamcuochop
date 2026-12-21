"""Chuyển lời lai online/offline, tự chuyển đổi.

Mặc định chép lời bằng faster-whisper chạy cục bộ (offline, riêng tư).
Nếu người dùng bật AI online miễn phí (Groq Free) và có mạng, các câu
được gom thành đoạn khoảng 45 giây gửi lên Groq cho nhanh và nhẹ máy;
mất mạng, hết hạn mức miễn phí hoặc lỗi bất kỳ thì đoạn đó tự quay về
chép offline trên máy, không mất câu nào. Âm thanh luôn ghi xuống máy
trước nên online chỉ là đường tăng tốc.
"""
from __future__ import annotations

import math
import os
import queue
import re
import threading
import time
from collections import deque

from . import online_ai
from .audio import Utterance
from .models import Segment

MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo"]

# Cụm từ Whisper hay "bịa" khi gặp khoảng lặng/tiếng ồn.
_HALLUCINATIONS = (
    "cảm ơn các bạn đã theo dõi",
    "hẹn gặp lại các bạn",
    "hãy subscribe",
    "đăng ký kênh",
    "thank you for watching",
    "thanks for watching",
    "subtitles by",
    "amara.org",
)


_GLOSSARY_TOKENS = {
    "kv1", "kv2", "kv3", "kv4", "kv5", "kv6", "kv7", "kv8", "kv9",
    "cs1", "cs2", "cs3", "tổng", "đàn", "cúm", "gia", "cầm", "chim",
    "yến", "chó", "mèo", "trâu", "bò", "dịch", "động", "vật", "kiểm",
    "tả", "lợn", "chăn", "nuôi", "cơ", "sở", "hộ", "trạm", "khu", "vực",
}


def _looks_like_glossary_echo(text: str) -> bool:
    """Đoạn chép chỉ gồm thuật ngữ liệt kê = Whisper bịa khi âm nhỏ/ồn."""
    words = re.findall(r"[\wÀ-ỹ]+", text.lower())
    if len(words) < 5:
        return False
    hits = sum(1 for w in words if w in _GLOSSARY_TOKENS)
    return hits / len(words) >= 0.75


def clean_transcript(text: str) -> str:
    text = re.sub(r"\s+", " ", (text or "")).strip()
    lowered = text.lower().strip(" .!…")
    if any(phrase in lowered for phrase in _HALLUCINATIONS) and len(text) < 90:
        return ""
    if _looks_like_glossary_echo(text):
        return ""
    return text


def cpu_threads_for(cpu_count: int | None = None) -> int:
    """Số luồng CPU cho CTranslate2 trên máy yếu.

    Dùng gần hết nhân logic nhưng chừa 1 nhân cho ghi âm/giao diện khi
    máy có từ 3 nhân trở lên; chặn tối đa 8 để tránh tranh chấp bộ nhớ.
    """
    count = cpu_count if cpu_count is not None else (os.cpu_count() or 4)
    count = max(1, int(count))
    if count <= 2:
        return count
    return max(2, min(8, count - 1))


def adaptive_beam_size(base_beam: int, pending: int) -> int:
    """Giảm beam tạm thời khi hàng đợi realtime bị dồn.

    pending gồm câu đang chép + các câu đang chờ. Không bỏ câu nào;
    khi bắt kịp, beam tự trở lại mức người dùng chọn. Lượt chép lại
    cuối buổi (beam 5) mới là bản quyết định độ chính xác.
    """
    base = max(1, int(base_beam))
    if pending >= 6:
        return 1
    if pending >= 3:
        return min(base, 2)
    return base


def assign_speakers(new_segments, old_segments) -> None:
    """Gán tên người nói cho bản chép lại theo chồng lấp thời gian.

    Ưu tiên đoạn cũ chồng lấp nhiều nhất; nếu không chồng lấp (ranh
    giới câu lệch nhau) thì lấy đoạn cũ gần nhất trong vòng 2 giây.
    """
    olds = [seg for seg in old_segments if getattr(seg, "speaker", "")]
    if not olds:
        return
    for segment in new_segments:
        best, best_overlap = None, 0.0
        for old in olds:
            overlap = min(segment.end, old.end) - max(segment.start, old.start)
            if overlap > best_overlap:
                best, best_overlap = old, overlap
        if best is None:
            midpoint = (segment.start + segment.end) / 2
            nearest = min(
                olds,
                key=lambda old: 0.0 if old.start <= midpoint <= old.end
                else min(abs(midpoint - old.start), abs(midpoint - old.end)))
            distance = (0.0 if nearest.start <= midpoint <= nearest.end
                        else min(abs(midpoint - nearest.start),
                                 abs(midpoint - nearest.end)))
            if distance <= 2.0:
                best = nearest
        if best is not None:
            segment.speaker = best.speaker


class TranscriptionCancelled(Exception):
    """Người dùng hủy lượt chép lại; bản chép realtime được giữ nguyên."""


class ModelManager:
    """Giữ một mô hình Whisper dùng chung, nạp ở luồng nền."""

    def __init__(self) -> None:
        self._model = None
        self._key: tuple[str, str] | None = None
        self._lock = threading.Lock()

    def get(self, model_name: str, device: str, on_status=None):
        key = (model_name, device)
        with self._lock:
            if self._model is not None and self._key == key:
                return self._model
            if on_status:
                on_status(
                    f"Đang nạp mô hình {model_name} "
                    "(lần đầu sẽ tải về máy, cần Internet)..."
                )
            from faster_whisper import WhisperModel

            compute = "float16" if device == "cuda" else "int8"
            kwargs = {}
            if device == "cpu":
                # num_workers=1: một câu tại một thời điểm, dành toàn
                # bộ luồng cho câu đó thay vì chạy song song nhiều câu
                # gây tranh CPU/RAM trên máy yếu. (faster-whisper tự
                # đổi num_workers thành inter_threads của ctranslate2;
                # truyền thẳng inter_threads sẽ bị trùng tham số.)
                kwargs = {"cpu_threads": cpu_threads_for(),
                          "num_workers": 1}
            try:
                model = WhisperModel(model_name, device=device,
                                     compute_type=compute, **kwargs)
            except Exception:
                if device != "cuda":
                    raise
                if on_status:
                    on_status("Không dùng được GPU, chuyển sang CPU...")
                model = WhisperModel(
                    model_name, device="cpu", compute_type="int8",
                    cpu_threads=cpu_threads_for(), num_workers=1)
                key = (model_name, "cpu")
            self._model = model
            self._key = key
            if on_status:
                on_status(f"Mô hình {model_name} đã sẵn sàng")
            return model


class StreamingTranscriber:
    """Hàng đợi chuyển lời trực tiếp: câu vào, Segment ra qua callback."""

    def __init__(
        self,
        models: ModelManager,
        on_segment,
        on_status,
        on_error,
        speaker_provider,
        on_shared_busy=None,
    ) -> None:
        self.models = models
        self.on_segment = on_segment
        self.on_status = on_status
        self.on_error = on_error
        self.speaker_provider = speaker_provider
        self.on_shared_busy = on_shared_busy
        self._shared_busy_notified = False
        self.model_name = "large-v3-turbo"
        self.device = "cpu"
        self.beam_size = 3
        self.glossary = ""
        self.online_config: dict | None = None
        self._online_cooldown_until = 0.0
        self._buffer: list[Utterance] = []
        self._accounted: set[int] = set()
        self._buffer_since = 0.0
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._context: deque[str] = deque(maxlen=3)
        self.pending = 0
        self._pending_lock = threading.Lock()

    def configure(self, model_name: str, device: str, beam_size: int,
                  glossary: str, online_config: dict | None = None) -> None:
        self.model_name = model_name
        self.device = device
        self.beam_size = beam_size
        self.glossary = glossary
        self.online_config = online_config
        self._online_cooldown_until = 0.0
        self._shared_busy_notified = False
        self._buffer = []

    def update_online_config(self, online_config: dict | None) -> None:
        """Đổi đường online giữa buổi ghi (vd vừa lưu khóa cá nhân)."""
        self.online_config = online_config
        self._online_cooldown_until = 0.0
        self._shared_busy_notified = False

    def flush(self) -> None:
        """Đẩy nốt đoạn đang gom online khi dừng ghi âm."""
        self._queue.put("flush")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._context.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()
        # Nạp mô hình offline sớm ở luồng nền để câu đầu tiên không phải
        # chờ lâu (kể cả khi ưu tiên online, offline là đường dự phòng).
        threading.Thread(target=self._preload, daemon=True).start()

    def _preload(self) -> None:
        try:
            self.models.get(self.model_name, self.device, self.on_status)
        except Exception as exc:  # báo qua giao diện, không sập app
            self.on_error(f"Không nạp được mô hình Whisper: {exc}")

    def submit(self, utterance: Utterance) -> None:
        with self._pending_lock:
            self.pending += 1
        self._queue.put(utterance)

    def _initial_prompt(self) -> str:
        # Chỉ dùng ngữ cảnh các câu trước. KHÔNG đưa danh sách thuật ngữ
        # vào prompt/hotwords: khi âm nhỏ hoặc ồn, Whisper có xu hướng
        # "đọc lại" chính danh sách thuật ngữ thành nội dung chép lời.
        if self._context:
            return " ".join(self._context)[-400:]
        return ""

    # ------------------------------------------------------------------
    # Lai online (Groq Free) / offline (Whisper trên máy)
    # ------------------------------------------------------------------
    _ONLINE_BATCH_SECONDS = 45.0   # gom đủ ~45 giây mới gửi 1 yêu cầu
    _ONLINE_MAX_WAIT = 25.0        # chờ tối đa 25 giây cho đoạn đang gom

    def _online_usable(self) -> bool:
        cfg = self.online_config or {}
        return bool(
            cfg.get("enabled")
            and (cfg.get("api_key") or cfg.get("proxy_url"))
            and cfg.get("mode", "auto") != "offline"
            and time.monotonic() >= self._online_cooldown_until
        )

    def _buffer_seconds(self) -> float:
        return sum(max(0.0, u.end - u.start) for u in self._buffer)

    def _flush_buffer(self) -> None:
        if not self._buffer:
            return
        buffered, self._buffer = self._buffer, []
        try:
            self._flush_buffer_inner(buffered)
        finally:
            self._accounted.update(id(u) for u in buffered)
            with self._pending_lock:
                self.pending = max(0, self.pending - len(buffered))

    def _flush_buffer_inner(self, buffered) -> None:
        cfg = self.online_config or {}
        # Ghép các câu cùng người nói, chèn 0,25 giây lặng giữa các câu,
        # đồng thời ghi lại mốc để quy đổi thời gian về bản ghi gốc.
        import numpy as np

        pieces = []
        mapping = []  # (offset_trong_doan_ghep, do_dai, moc_goc, nguoi_noi)
        offset = 0.0
        silence = np.zeros(int(16000 * 0.25), dtype=np.float32)
        for utterance in buffered:
            duration = len(utterance.audio) / 16000.0
            mapping.append((offset, duration, utterance.start,
                            utterance.speaker))
            pieces.append(utterance.audio)
            pieces.append(silence)
            offset += duration + 0.25
        audio = np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.float32)
        try:
            self.on_status("🌐 Đang chép lời online miễn phí (Groq)...")
            base_url = cfg.get("base_url") or (
                cfg.get("proxy_url", "").rstrip("/") + "/v1"
                if cfg.get("proxy_url") else online_ai.GROQ_BASE)
            segments = online_ai.transcribe_groq(
                audio,
                api_key=cfg.get("proxy_token") or cfg.get("api_key", ""),
                model=cfg.get("stt_model", online_ai.DEFAULT_GROQ_STT_MODEL),
                prompt=self._initial_prompt(),
                base_url=base_url,
                client_id=cfg.get("client_id", ""),
            )
        except Exception as exc:
            if getattr(exc, "shared_busy", False):
                # API dùng chung đang có người khác dùng: tạm dừng online
                # 10 phút, báo giao diện MỘT lần để hiện khung đăng ký
                # khóa cá nhân; đoạn đã gom vẫn chép offline để không
                # mất chữ, các câu sau hiện rõ trạng thái chờ đăng ký.
                self._online_cooldown_until = time.monotonic() + 600
                self.on_status(
                    "⚠ API dùng chung đang có người sử dụng. "
                    "Hãy đăng ký khóa Groq cá nhân miễn phí trong khung "
                    "hiện lên để chép lời online bằng khóa riêng.")
                if not self._shared_busy_notified:
                    self._shared_busy_notified = True
                    if self.on_shared_busy is not None:
                        self.on_shared_busy()
                for utterance in buffered:
                    self._transcribe_local(utterance)
                return
            # Mất mạng / hết hạn mức free / lỗi khóa: nghỉ online một lúc
            # rồi chép lại chính đoạn này bằng mô hình trên máy.
            quota = getattr(exc, "quota_exhausted", False)
            self._online_cooldown_until = time.monotonic() + (
                3600 if quota else 300)
            self.on_status(
                "🏠 Online không dùng được, đã chuyển về chép lời "
                f"offline trên máy ({exc})")
            for utterance in buffered:
                self._transcribe_local(utterance)
            return
        for seg in segments:
            cleaned = clean_transcript(seg["text"])
            if not cleaned:
                continue
            start, end, speaker = self._map_time(mapping, seg["start"],
                                                 seg["end"])
            confidence = None
            if seg.get("avg_logprob") is not None:
                confidence = math.exp(max(float(seg["avg_logprob"]), -5))
            self._context.append(cleaned)
            self.on_segment(Segment(
                start=start, end=end,
                speaker=speaker or self.speaker_provider(),
                text=cleaned, confidence=confidence))
        self.on_status("🌐 Đang nghe (online miễn phí, tự về offline khi mất mạng)...")

    @staticmethod
    def _map_time(mapping, start: float, end: float):
        """Quy đổi mốc trong đoạn ghép về mốc gốc + người nói tương ứng."""
        def convert(moment: float):
            chosen = mapping[-1]
            for offset, duration, origin, speaker in mapping:
                if moment <= offset + duration + 0.25:
                    chosen = (offset, duration, origin, speaker)
                    break
            offset, duration, origin, speaker = chosen
            return origin + min(max(moment - offset, 0.0), duration), speaker

        start_abs, speaker = convert(start)
        end_abs, _ = convert(end)
        return start_abs, max(end_abs, start_abs), speaker

    def _transcribe_local(self, utterance: Utterance) -> None:
        model = self.models.get(self.model_name, self.device, self.on_status)
        segments, _info = model.transcribe(
            utterance.audio,
            language="vi",
            beam_size=adaptive_beam_size(self.beam_size, self.pending),
            temperature=[0.0, 0.2, 0.4],
            condition_on_previous_text=False,
            repetition_penalty=1.1,
            no_repeat_ngram_size=3,
            initial_prompt=self._initial_prompt() or None,
            vad_filter=False,
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.4,
            log_prob_threshold=-1.0,
        )
        texts: list[str] = []
        confidences: list[float] = []
        for seg in segments:
            cleaned = clean_transcript(seg.text)
            if cleaned:
                texts.append(cleaned)
                if seg.avg_logprob is not None:
                    confidences.append(math.exp(max(seg.avg_logprob, -5)))
        text = clean_transcript(" ".join(texts))
        if text:
            self._context.append(text)
            self.on_segment(
                Segment(
                    start=utterance.start,
                    end=utterance.end,
                    speaker=utterance.speaker or self.speaker_provider(),
                    text=text,
                    confidence=(
                        sum(confidences) / len(confidences)
                        if confidences else None),
                )
            )

    def _worker(self) -> None:
        while True:
            try:
                utterance = self._queue.get(timeout=2.0)
            except queue.Empty:
                if (self._buffer
                        and time.monotonic() - self._buffer_since
                        >= self._ONLINE_MAX_WAIT):
                    try:
                        self._flush_buffer()
                    except Exception as exc:
                        self.on_error(f"Lỗi chuyển lời: {exc}")
                continue
            try:
                if utterance is None:
                    self._flush_buffer()
                    return
                if utterance == "flush":
                    self._flush_buffer()
                    continue
                if self._online_usable():
                    if (self._buffer
                            and utterance.speaker
                            and self._buffer[0].speaker
                            and utterance.speaker != self._buffer[0].speaker):
                        self._flush_buffer()
                    if not self._buffer:
                        self._buffer_since = time.monotonic()
                    self._buffer.append(utterance)
                    if self._buffer_seconds() >= self._ONLINE_BATCH_SECONDS:
                        self._flush_buffer()
                    else:
                        self.on_status(
                            "🌐 Đang gom đoạn để chép online miễn phí...")
                else:
                    if self._buffer:
                        self._flush_buffer()
                    self.on_status("🏠 Đang chuyển lời offline trên máy...")
                    self._transcribe_local(utterance)
                    self.on_status("🏠 Đang nghe (offline)...")
            except Exception as exc:
                self.on_error(f"Lỗi chuyển lời: {exc}")
            finally:
                # Câu gom online được trừ pending khi flush xong; câu
                # offline trừ ngay tại đây.
                if isinstance(utterance, Utterance):
                    if id(utterance) in self._accounted:
                        self._accounted.discard(id(utterance))
                    elif utterance not in self._buffer:
                        with self._pending_lock:
                            self.pending = max(0, self.pending - 1)
                self._queue.task_done()

def transcribe_file(
    models: ModelManager,
    path: str,
    model_name: str,
    device: str,
    beam_size: int,
    glossary: str,
    on_segment,
    on_status,
    cancel_event=None,
) -> float:
    """Chuyển toàn bộ file ghi âm có sẵn; trả về thời lượng (giây).

    Dùng VAD tích hợp của faster-whisper để bỏ khoảng lặng dài.
    """
    model = models.get(model_name, device, on_status)
    prompt = None  # xem ghi chú ở StreamingTranscriber._initial_prompt
    segments, info = model.transcribe(
        path,
        language="vi",
        beam_size=max(beam_size, 5),
        best_of=max(beam_size, 5),
        temperature=[0.0, 0.2, 0.4],
        condition_on_previous_text=True,
        initial_prompt=prompt,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        no_speech_threshold=0.6,
        compression_ratio_threshold=2.4,
        log_prob_threshold=-1.0,
    )
    for seg in segments:
        if cancel_event is not None and cancel_event.is_set():
            raise TranscriptionCancelled()
        text = clean_transcript(seg.text)
        if not text:
            continue
        on_segment(
            Segment(
                start=float(seg.start),
                end=float(seg.end),
                speaker="Chưa xác định",
                text=text,
                confidence=(
                    math.exp(max(seg.avg_logprob, -5))
                    if seg.avg_logprob is not None
                    else None
                ),
            )
        )
        on_status(f"Đang chuyển file... {seg.end:.0f}/{info.duration:.0f} giây")
    return float(info.duration or 0)
