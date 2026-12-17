"""Chuyển lời bằng faster-whisper chạy cục bộ (offline, riêng tư).

Mô hình được tải một lần và dùng lại cho mọi câu, thay vì nạp lại mỗi lần
chuyển văn bản như bản cũ. Câu nói được chuyển ngay khi người nói ngừng
một nhịp, nên transcript hiện dần trong lúc họp.
"""
from __future__ import annotations

import math
import queue
import re
import threading
from collections import deque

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
            try:
                model = WhisperModel(model_name, device=device, compute_type=compute)
            except Exception:
                if device != "cuda":
                    raise
                if on_status:
                    on_status("Không dùng được GPU, chuyển sang CPU...")
                model = WhisperModel(model_name, device="cpu", compute_type="int8")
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
    ) -> None:
        self.models = models
        self.on_segment = on_segment
        self.on_status = on_status
        self.on_error = on_error
        self.speaker_provider = speaker_provider
        self.model_name = "large-v3-turbo"
        self.device = "cpu"
        self.beam_size = 3
        self.glossary = ""
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._context: deque[str] = deque(maxlen=3)
        self.pending = 0
        self._pending_lock = threading.Lock()

    def configure(self, model_name: str, device: str, beam_size: int,
                  glossary: str) -> None:
        self.model_name = model_name
        self.device = device
        self.beam_size = beam_size
        self.glossary = glossary

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._context.clear()
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()
        # Nạp mô hình sớm ở luồng nền để câu đầu tiên không phải chờ lâu.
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

    def _worker(self) -> None:
        while True:
            utterance = self._queue.get()
            try:
                if utterance is None:
                    return
                self.on_status("Đang chuyển lời trực tiếp...")
                model = self.models.get(
                    self.model_name, self.device, self.on_status
                )
                segments, _info = model.transcribe(
                    utterance.audio,
                    language="vi",
                    beam_size=self.beam_size,
                    temperature=[0.0, 0.2, 0.4],
                    # Câu ngắn độc lập: không điều kiện theo văn bản trước
                    # (ngữ cảnh đã đưa qua initial_prompt) để tránh lặp/bịa
                    # nội dung của câu trước sang câu sau.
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
                                if confidences
                                else None
                            ),
                        )
                    )
                self.on_status("Đang nghe...")
            except Exception as exc:
                self.on_error(f"Lỗi chuyển lời: {exc}")
            finally:
                if utterance is not None:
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
        temperature=0.0,
        initial_prompt=prompt,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        no_speech_threshold=0.6,
        compression_ratio_threshold=2.4,
        log_prob_threshold=-1.0,
    )
    for seg in segments:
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
