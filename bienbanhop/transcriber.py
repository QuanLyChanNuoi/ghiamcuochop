"""Chuyển lời lai online/offline, tự chuyển đổi, độ trễ thấp.

Mặc định chép lời bằng faster-whisper chạy cục bộ (offline, riêng tư).
Nếu người dùng bật AI online miễn phí và có mạng, MỖI câu vừa dứt lời
được gửi ngay lên Whisper online (large-v3-turbo) — không gom đoạn chờ
đủ giây như bản cũ (gom 45 giây là nguyên nhân chữ hiện chậm hàng chục
giây). Tối đa 2 yêu cầu online chạy song song nhưng kết quả luôn hiển
thị đúng thứ tự phát biểu. Mất mạng, hết hạn mức miễn phí hoặc lỗi bất
kỳ thì câu đó tự quay về chép offline trên máy, không mất câu nào và
không chặn các câu sau. Âm thanh luôn ghi xuống máy trước nên online
chỉ là đường tăng tốc; lượt chép lại cuối buổi vẫn là bản chính xác nhất.
"""
from __future__ import annotations

import math
import os
import re
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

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
    if pending >= 5:
        return 1
    if pending >= 2:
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


# ----------------------------------------------------------------------
# Cắt câu dài + hằng số độ trễ
# ----------------------------------------------------------------------
ONLINE_MAX_CHUNK_SEC = 15.0     # câu dài hơn mức này sẽ bị cắt nhỏ
ONLINE_TARGET_CHUNK_SEC = 12.0  # cắt quanh mốc này, tại điểm lặng nhất
ONLINE_CONCURRENCY = 2          # yêu cầu online song song tối đa
ONLINE_TIMEOUT_SEC = 30.0       # một câu <=15 giây không cần chờ 60 giây
BACKLOG_HINT_PENDING = 6        # dồn từ 6 câu thì gợi ý đổi cách chép
BACKLOG_HINT_WAIT_SEC = 20.0    # hoặc câu cũ nhất chờ quá 20 giây


def split_utterance(utterance: Utterance,
                    max_sec: float = ONLINE_MAX_CHUNK_SEC,
                    target_sec: float = ONLINE_TARGET_CHUNK_SEC,
                    sample_rate: int = 16000) -> list[Utterance]:
    """Cắt câu quá dài thành đoạn ~12 giây tại điểm lặng nhất gần mốc cắt.

    Cắt tại khung 30 ms có năng lượng thấp nhất trong cửa sổ ±2 giây
    quanh mốc 12 giây để tránh cắt giữa từ; không chồng lấp nên không
    bị lặp chữ. Mốc thời gian và người nói được giữ nguyên theo đoạn.
    """
    audio = utterance.audio
    total_sec = len(audio) / sample_rate
    if total_sec <= max_sec:
        return [utterance]
    import numpy as np

    frame = int(sample_rate * 0.03)
    chunks: list[Utterance] = []
    offset = 0  # mẫu
    while (len(audio) - offset) / sample_rate > max_sec:
        target = offset + int(target_sec * sample_rate)
        lo = max(offset + frame, target - int(2.0 * sample_rate))
        hi = min(len(audio) - frame, target + int(2.0 * sample_rate))
        best, best_rms = target, None
        pos = lo
        while pos <= hi:
            seg = audio[pos:pos + frame]
            rms = float(np.sqrt(np.mean(np.square(seg)))) if seg.size else 0.0
            if best_rms is None or rms < best_rms:
                best, best_rms = pos, rms
            pos += frame
        chunks.append(Utterance(
            start=utterance.start + offset / sample_rate,
            end=utterance.start + best / sample_rate,
            audio=audio[offset:best],
            speaker=utterance.speaker))
        offset = best
    chunks.append(Utterance(
        start=utterance.start + offset / sample_rate,
        end=utterance.end,
        audio=audio[offset:],
        speaker=utterance.speaker))
    return chunks


@dataclass
class _Job:
    seq: int
    utterance: Utterance
    submitted_at: float


class StreamingTranscriber:
    """Hàng đợi chuyển lời độ trễ thấp: câu vào, Segment ra đúng thứ tự.

    Online: gửi ngay từng câu, tối đa 2 yêu cầu song song. Offline:
    một câu tại một thời điểm (dành toàn bộ CPU cho câu đó) với beam
    thích ứng khi dồn hàng đợi. Kết quả hoàn thành lệch thứ tự được
    giữ lại và chỉ hiển thị khi các câu trước đã hiện xong.
    """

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
        self._context: deque[str] = deque(maxlen=3)
        self.pending = 0
        self._lock = threading.Lock()
        self._next_seq = 0
        self._next_emit = 0
        self._results: dict[int, list[Segment]] = {}
        self._submitted_at: dict[int, float] = {}
        self._online_pool: ThreadPoolExecutor | None = None
        self._local_pool: ThreadPoolExecutor | None = None
        self._backlog_hint_at = 0.0
        self._started = False

    def configure(self, model_name: str, device: str, beam_size: int,
                  glossary: str, online_config: dict | None = None) -> None:
        self.model_name = model_name
        self.device = device
        self.beam_size = beam_size
        self.glossary = glossary
        self.online_config = online_config
        self._online_cooldown_until = 0.0
        self._shared_busy_notified = False
        self._backlog_hint_at = 0.0

    def update_online_config(self, online_config: dict | None) -> None:
        """Đổi đường online giữa buổi ghi (vd vừa lưu khóa cá nhân)."""
        self.online_config = online_config
        self._online_cooldown_until = 0.0
        self._shared_busy_notified = False

    def flush(self) -> None:
        """Không còn đoạn gom online: mọi câu đã được gửi ngay khi dứt lời."""

    def start(self) -> None:
        self._ensure_pools()
        if self._started:
            return
        self._started = True
        with self._lock:
            if self.pending == 0:
                self._context.clear()
                self._next_seq = 0
                self._next_emit = 0
                self._results.clear()
                self._submitted_at.clear()
        # Nạp mô hình offline sớm ở luồng nền để câu đầu tiên không phải
        # chờ lâu (kể cả khi ưu tiên online, offline là đường dự phòng).
        threading.Thread(target=self._preload, daemon=True).start()

    def _ensure_pools(self) -> None:
        with self._lock:
            if self._online_pool is None:
                self._online_pool = ThreadPoolExecutor(
                    max_workers=ONLINE_CONCURRENCY,
                    thread_name_prefix="stt-online")
            if self._local_pool is None:
                self._local_pool = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="stt-local")

    def _preload(self) -> None:
        try:
            self.models.get(self.model_name, self.device, self.on_status)
        except Exception as exc:  # báo qua giao diện, không sập app
            self.on_error(f"Không nạp được mô hình Whisper: {exc}")

    def submit(self, utterance: Utterance) -> None:
        """Nhận một câu vừa dứt lời và gửi đi chép NGAY, không gom chờ."""
        self._ensure_pools()
        for chunk in split_utterance(utterance):
            with self._lock:
                job = _Job(seq=self._next_seq, utterance=chunk,
                           submitted_at=time.monotonic())
                self._next_seq += 1
                self._submitted_at[job.seq] = job.submitted_at
                self.pending += 1
                pending = self.pending
            if self._online_usable():
                self._online_pool.submit(self._run_online, job)
            else:
                self._local_pool.submit(self._run_local, job)
            self._maybe_backlog_hint(pending)

    def queue_status(self) -> tuple[int, float]:
        """(số câu chưa hiện chữ, thời gian chờ của câu cũ nhất - giây)."""
        with self._lock:
            if not self._submitted_at:
                return self.pending, 0.0
            oldest = min(self._submitted_at.values())
            return self.pending, max(0.0, time.monotonic() - oldest)

    def _maybe_backlog_hint(self, pending: int) -> None:
        """Dồn hàng đợi kéo dài thì gợi ý MỘT lần, không tự đổi mô hình."""
        _pending, oldest_wait = self.queue_status()
        if (pending < BACKLOG_HINT_PENDING
                and oldest_wait < BACKLOG_HINT_WAIT_SEC):
            return
        now = time.monotonic()
        if now - self._backlog_hint_at < 180:
            return
        self._backlog_hint_at = now
        if self._online_usable():
            hint = ("Chữ đang dồn hàng đợi. Mạng online có thể đang chậm; "
                    "app vẫn chép đủ, không bỏ câu nào.")
        else:
            hint = ("Chữ đang dồn hàng đợi vì máy chép offline không kịp "
                    "tốc độ họp. Hãy bật AI online miễn phí trong Cài đặt "
                    "(nhanh và chính xác hơn), hoặc chuyển chất lượng sang "
                    "Cân bằng / mô hình nhỏ hơn (medium/small). Lượt chép "
                    "lại cuối buổi vẫn giữ độ chính xác cao nhất.")
        self.on_status(f"⚠ Đang dồn {pending} câu. {hint}")

    def _initial_prompt(self) -> str:
        # Chỉ dùng ngữ cảnh các câu trước. KHÔNG đưa danh sách thuật ngữ
        # vào prompt/hotwords: khi âm nhỏ hoặc ồn, Whisper có xu hướng
        # "đọc lại" chính danh sách thuật ngữ thành nội dung chép lời.
        if self._context:
            return " ".join(self._context)[-400:]
        return ""

    # ------------------------------------------------------------------
    # Lai online / offline
    # ------------------------------------------------------------------
    def _online_usable(self) -> bool:
        cfg = self.online_config or {}
        return bool(
            cfg.get("enabled")
            and (cfg.get("api_key") or cfg.get("proxy_url"))
            and cfg.get("mode", "auto") != "offline"
            and time.monotonic() >= self._online_cooldown_until
        )

    def _complete(self, job: _Job, segments: list[Segment]) -> None:
        """Ghi nhận kết quả và hiển thị đúng thứ tự phát biểu."""
        with self._lock:
            self._results[job.seq] = segments
            ready: list[Segment] = []
            while self._next_emit in self._results:
                ready.extend(self._results.pop(self._next_emit))
                self._submitted_at.pop(self._next_emit, None)
                self._next_emit += 1
                self.pending = max(0, self.pending - 1)
        for segment in ready:
            self._context.append(segment.text)
            self.on_segment(segment)

    def _run_online(self, job: _Job) -> None:
        cfg = self.online_config or {}
        utterance = job.utterance
        try:
            base_url = cfg.get("base_url") or (
                cfg.get("proxy_url", "").rstrip("/") + "/v1"
                if cfg.get("proxy_url") else online_ai.GROQ_BASE)
            raw_segments = online_ai.transcribe_groq(
                utterance.audio,
                api_key=cfg.get("proxy_token") or cfg.get("api_key", ""),
                model=cfg.get("stt_model", online_ai.DEFAULT_GROQ_STT_MODEL),
                prompt=self._initial_prompt(),
                timeout=ONLINE_TIMEOUT_SEC,
                base_url=base_url,
                client_id=cfg.get("client_id", ""),
            )
        except Exception as exc:
            self._online_failed(job, exc)
            return
        segments: list[Segment] = []
        for seg in raw_segments:
            cleaned = clean_transcript(seg["text"])
            if not cleaned:
                continue
            confidence = None
            if seg.get("avg_logprob") is not None:
                confidence = math.exp(max(float(seg["avg_logprob"]), -5))
            segments.append(Segment(
                start=utterance.start + float(seg.get("start", 0.0)),
                end=utterance.start + float(seg.get("end", 0.0)),
                speaker=utterance.speaker or self.speaker_provider(),
                text=cleaned, confidence=confidence))
        self._complete(job, segments)

    def _online_failed(self, job: _Job, exc: Exception) -> None:
        """Online lỗi: câu này về offline, các câu sau không bị chặn."""
        if getattr(exc, "shared_busy", False):
            self._online_cooldown_until = time.monotonic() + 600
            self.on_status(
                "⚠ API dùng chung đang có người sử dụng. "
                "Hãy đăng ký khóa Groq cá nhân miễn phí trong khung "
                "hiện lên để chép lời online bằng khóa riêng.")
            if not self._shared_busy_notified:
                self._shared_busy_notified = True
                if self.on_shared_busy is not None:
                    self.on_shared_busy()
        else:
            quota = getattr(exc, "quota_exhausted", False)
            self._online_cooldown_until = time.monotonic() + (
                3600 if quota else 300)
            self.on_status(
                "🏠 Online không dùng được, đã chuyển về chép lời "
                f"offline trên máy ({exc})")
        # Chạy offline ở pool riêng để không giữ chỗ của yêu cầu online.
        self._ensure_pools()
        self._local_pool.submit(self._run_local, job)

    def _run_local(self, job: _Job) -> None:
        try:
            segments = self._transcribe_local(job.utterance)
        except Exception as exc:
            self.on_error(f"Lỗi chuyển lời: {exc}")
            segments = []
        self._complete(job, segments)

    def _transcribe_local(self, utterance: Utterance) -> list[Segment]:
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
        if not text:
            return []
        return [Segment(
            start=utterance.start,
            end=utterance.end,
            speaker=utterance.speaker or self.speaker_provider(),
            text=text,
            confidence=(
                sum(confidences) / len(confidences)
                if confidences else None),
        )]

    @staticmethod
    def _map_time(mapping, start: float, end: float):
        """Quy đổi mốc trong đoạn ghép về mốc gốc + người nói (tương thích cũ)."""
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
