"""Chuyển lời lai online/offline, tự chuyển đổi, độ trễ thấp.

Mặc định chép lời bằng faster-whisper chạy cục bộ (offline, riêng tư).
Nếu người dùng bật AI online miễn phí và có mạng, MỖI câu vừa dứt lời
được gửi ngay lên Whisper online (large-v3-turbo) — không gom đoạn chờ
đủ giây như bản cũ (gom 45 giây là nguyên nhân chữ hiện chậm hàng chục
giây). Tối đa 3 yêu cầu online chạy song song nhưng kết quả luôn hiển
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
from .source_router import SourceRouter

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


def model_is_cached(model_name: str,
                    cache_roots: list[str] | None = None) -> bool:
    """Mô hình đã có sẵn trong cache máy chưa (chỉ kiểm tra đĩa).

    Biết trước để nạp thẳng từ đĩa (local_files_only), không chờ
    Hugging Face kiểm tra mạng mỗi lần nạp — trên mạng cơ quan chậm
    bước kiểm tra đó có thể kéo dài hàng chục giây tới vài phút.
    """
    if cache_roots is None:
        roots = []
        for env in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
            if os.environ.get(env):
                roots.append(os.environ[env])
        hf_home = os.environ.get("HF_HOME") or os.path.join(
            os.path.expanduser("~"), ".cache", "huggingface")
        roots.append(os.path.join(hf_home, "hub"))
        cache_roots = roots
    import glob as _glob
    short = model_name.rsplit("/", 1)[-1]
    for root in cache_roots:
        for pattern in (
                os.path.join(root, f"models--*faster-whisper-{short}",
                             "snapshots", "*", "model.bin"),
                os.path.join(root, f"models--*{short}",
                             "snapshots", "*", "model.bin")):
            if _glob.glob(pattern):
                return True
    return False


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
            if model_is_cached(model_name):
                # Đã có trên đĩa: nạp thẳng, không chờ kiểm tra mạng.
                kwargs["local_files_only"] = True
            try:
                model = WhisperModel(model_name, device=device,
                                     compute_type=compute, **kwargs)
            except Exception:
                if kwargs.pop("local_files_only", None):
                    # Cache hỏng/thiếu file: cho phép tải bổ sung.
                    model = WhisperModel(
                        model_name, device=device,
                        compute_type=compute, **kwargs)
                    self._model = model
                    self._key = key
                    if on_status:
                        on_status(f"Mô hình {model_name} đã sẵn sàng")
                    return model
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
ONLINE_MAX_CHUNK_SEC = 12.0     # câu dài hơn mức này sẽ bị cắt nhỏ
ONLINE_TARGET_CHUNK_SEC = 9.0   # cắt quanh mốc này, tại điểm lặng nhất
ONLINE_CONCURRENCY = 3          # yêu cầu online song song tối đa
ONLINE_TIMEOUT_SEC = 12.0       # trần tuyệt đối cho một câu online
ONLINE_TRANSIENT_COOLDOWN_SEC = 30.0   # lỗi mạng tạm thời: thử lại sớm
ONLINE_QUOTA_COOLDOWN_SEC = 3600.0     # hết hạn mức: chờ lâu hơn
ONLINE_SHARED_BUSY_COOLDOWN_SEC = 600.0
STUCK_JOB_SEC = 15.0            # câu đầu hàng đợi không được chặn quá mức này
PLACEHOLDER_TEXT = "[chưa chép được câu này]"
BACKLOG_HINT_PENDING = 6        # dồn từ 6 câu thì gợi ý đổi cách chép
BACKLOG_HINT_WAIT_SEC = 20.0    # hoặc câu cũ nhất chờ quá 20 giây


def online_timeout_for(source: str, duration_sec: float,
                       has_next_source: bool) -> float:
    """Hạn chờ một câu theo nguồn + độ dài; chậm quá thì dự phòng sớm.

    Trước đây mọi câu chờ tới 12 giây mới coi như treo: Cloudflare
    xếp hàng chậm là chữ đứng im cả chục giây dù còn nguồn dự phòng.
    Nay hạn chờ tỉ lệ độ dài câu (câu ngắn phải trả nhanh), còn
    nguồn kế tiếp thì cắt sớm hơn để câu được nguồn sau cứu; là
    nguồn cuối thì cho thêm thời gian trước khi về offline.
    """
    duration = max(0.0, float(duration_sec or 0.0))
    if source == "cloudflare":
        budget = 4.5 + 0.45 * duration
    else:  # Groq nhanh hơn hẳn ở cùng độ dài
        budget = 3.5 + 0.35 * duration
    cap = 8.0 if has_next_source else ONLINE_TIMEOUT_SEC
    return max(4.0, min(cap, budget))


def cached_smaller_model(selected: str,
                         cache_roots: list[str] | None = None) -> str | None:
    """Mô hình nhỏ hơn ĐÃ tải sẵn trong cache Hugging Face (nếu có).

    Chỉ dùng cho chép dự phòng realtime khi online chết và mô hình đang
    chọn là large-v3-turbo (quá nặng cho CPU yếu). Tuyệt đối không kích
    hoạt tải mô hình mới giữa cuộc họp: chưa có trong cache thì trả None
    và đường dự phòng dùng chính turbo với beam 1. Lượt chép lại cuối
    buổi vẫn dùng mô hình đã chọn ở beam 5.
    """
    if selected != "large-v3-turbo":
        return None
    if cache_roots is None:
        roots = []
        for env in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
            if os.environ.get(env):
                roots.append(os.environ[env])
        hf_home = os.environ.get("HF_HOME") or os.path.join(
            os.path.expanduser("~"), ".cache", "huggingface")
        roots.append(os.path.join(hf_home, "hub"))
        cache_roots = roots
    import glob as _glob
    for name in ("medium", "small"):
        for root in cache_roots:
            pattern = os.path.join(
                root, f"models--*faster-whisper-{name}", "snapshots", "*",
                "model.bin")
            if _glob.glob(pattern):
                return name
    return None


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
    fast_local: bool = False  # dự phòng khi online chết: beam 1, mô hình nhẹ
    # Chụp thứ tự nguồn + cấu hình lúc nhận câu: đổi nguồn giữa
    # chừng (tự động hay người dùng chọn) không ảnh hưởng câu đang
    # chép, câu kế tiếp mới dùng nguồn mới; hàng đợi không mất câu.
    online_order: tuple = ()
    online_cfg: dict | None = None


class StreamingTranscriber:
    """Hàng đợi chuyển lời độ trễ thấp: câu vào, Segment ra đúng thứ tự.

    Online: gửi ngay từng câu, tối đa 3 yêu cầu song song. Offline:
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
        on_source=None,
    ) -> None:
        self.models = models
        self.on_segment = on_segment
        self.on_status = on_status
        self.on_error = on_error
        self.speaker_provider = speaker_provider
        self.on_shared_busy = on_shared_busy
        # Báo nguồn THẬT đang dùng + lý do dự phòng cho huy hiệu.
        self.on_source = on_source
        self.actual_source = ""
        self.fallback_reason = ""
        # Bộ điều phối nguồn dính: chống nhảy Groq<->Cloudflare mỗi
        # khi nguồn lỗi hết 30 giây nghỉ rồi lại được thử và hỏng.
        self.router = SourceRouter()
        self._probe_running = False
        self._source_cooldown_until: dict[str, float] = {}
        self._shared_busy_notified = False
        self.model_name = "large-v3-turbo"
        self.device = "cpu"
        self.beam_size = 3
        self.glossary = ""
        self.online_config: dict | None = None
        self._online_cooldown_until = 0.0
        self._last_online_error = ""
        self._context: deque[str] = deque(maxlen=3)
        self.pending = 0
        self._lock = threading.Lock()
        self._next_seq = 0
        self._next_emit = 0
        self._results: dict[int, list[Segment]] = {}
        self._submitted_at: dict[int, float] = {}
        self._jobs: dict[int, _Job] = {}
        self._online_pool: ThreadPoolExecutor | None = None
        self._local_pool: ThreadPoolExecutor | None = None
        self._backlog_hint_at = -1e9
        self._started = False

    def configure(self, model_name: str, device: str, beam_size: int,
                  glossary: str, online_config: dict | None = None) -> None:
        self.model_name = model_name
        self.device = device
        self.beam_size = beam_size
        self.glossary = glossary
        self.online_config = online_config
        self._online_cooldown_until = 0.0
        self._source_cooldown_until = {}
        self._last_online_error = ""
        self._shared_busy_notified = False
        self._backlog_hint_at = -1e9
        # Buổi họp mới: nguồn dính sạch theo ưu tiên/nguồn tự chọn.
        # Giao diện có thể đưa bộ điều phối dùng chung (cả viết lại
        # biên bản) qua online_config["router"].
        shared = (online_config or {}).get("router")
        if shared is not None:
            self.router = shared
        # Giữ cả Gemini trong bộ điều phối dùng chung (chép từng
        # câu chỉ dùng Groq/Cloudflare, nhưng huy hiệu/viết lại
        # cần trạng thái Gemini để không nhảy nguồn).
        union = (online_config or {}).get("all_sources") or \
            [item["source"] for item in self._chain()]
        self.router.reset(
            union,
            preferred=(online_config or {}).get(
                "preferred_source", ""))
        self.actual_source = self.router.sticky
        self.fallback_reason = ""

    def update_online_config(self, online_config: dict | None) -> None:
        """Đổi đường online giữa buổi ghi, áp dụng ngay câu kế tiếp.

        Không xóa sạch trạng thái nghỉ như trước: xóa sạch làm nguồn
        vừa hỏng được thử lại ngay và vòng nhảy nguồn bắt đầu lại.
        Chỉ nguồn nào đổi khóa/địa chỉ mới được thử lại; người dùng
        tự chọn nguồn thì nguồn đó thành nguồn dính ngay lập tức.
        Câu đang chép giữ nguyên thứ tự đã chụp lúc nhận câu.
        """
        old_chain = {item["source"]: item for item in self._chain()}
        self.online_config = online_config
        shared = (online_config or {}).get("router")
        if shared is not None:
            self.router = shared
        new_chain = self._chain()
        self.router.set_sources(
            (online_config or {}).get("all_sources")
            or [item["source"] for item in new_chain])
        for item in new_chain:
            old = old_chain.get(item["source"])
            if old is None or old.get("api_key") != item.get("api_key") \
                    or old.get("base_url") != item.get("base_url"):
                self.router.clear_down(item["source"])
                self._source_cooldown_until.pop(item["source"], None)
        preferred = (online_config or {}).get("preferred_source", "")
        if preferred and preferred != self.router.preferred:
            self.router.manual_select(preferred)
        self._shared_busy_notified = False
        if self.router.sticky:
            self._note_actual_source(self.router.sticky, "")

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
                self._jobs.clear()
        # Nạp mô hình offline sớm ở luồng nền để câu đầu tiên không phải
        # chờ lâu (kể cả khi ưu tiên online, offline là đường dự phòng).
        threading.Thread(target=self._preload, daemon=True).start()

    def prewarm(self) -> None:
        """Làm nóng ngay khi mở app, ở luồng nền, không chặn giao diện.

        Tạo sẵn hàng đợi, nạp mô hình dự phòng nhẹ (nếu đã tải) và
        tự kiểm tra chuỗi online để DNS/TLS/kết nối đã ấm; bấm ghi
        âm ngay sau khi mở app không phải chờ các bước này nữa.
        Gọi nhiều lần chỉ chạy một lần.
        """
        if getattr(self, "_prewarmed", False):
            return
        self._prewarmed = True
        self._ensure_pools()
        threading.Thread(target=self._preload, daemon=True,
                         name="stt-preload").start()
        if self._online_configured():
            threading.Thread(
                target=lambda: self.run_online_self_test(timeout=4.0),
                daemon=True, name="stt-prewarm-online").start()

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
        # Online là đường chính thì không nạp turbo nặng ngay đầu buổi
        # (tranh CPU với ghi âm); chỉ nạp sẵn mô hình nhẹ đã tải để dự
        # phòng. Offline thuần thì nạp mô hình đã chọn như trước.
        model_name = self.model_name
        if self._online_configured():
            smaller = cached_smaller_model(self.model_name)
            if smaller is None:
                return
            model_name = smaller
        try:
            self.models.get(model_name, self.device, self.on_status)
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
                self._jobs[job.seq] = job
                self.pending += 1
                pending = self.pending
            watchdog = threading.Timer(
                STUCK_JOB_SEC, self._unblock_if_stuck, args=(job.seq,))
            watchdog.daemon = True
            watchdog.start()
            # Ranh giới câu: chụp thứ tự nguồn cho câu này và xét
            # kiểm tra nhẹ nguồn ưu tiên cao hơn ở luồng nền (không
            # chặn câu này, không đổi nguồn giữa câu).
            job.online_cfg = dict(self.online_config or {})
            job.online_order = tuple(self.router.order(
                allowed={"groq", "cloudflare"}))
            self._maybe_probe_higher_source()
            if self._online_usable():
                self._online_pool.submit(self._run_online, job)
            else:
                # Online đã bật nhưng đang chờ thử lại (hoặc tự kiểm tra
                # đầu buổi thất bại): chép dự phòng NHANH, không dùng
                # turbo beam cao làm dồn hàng đợi trên máy yếu.
                job.fast_local = self._online_configured()
                self._local_pool.submit(self._run_local, job)
            self._maybe_backlog_hint(pending)

    def queue_status(self) -> tuple[int, float]:
        """(số câu chưa hiện chữ, thời gian chờ của câu cũ nhất - giây)."""
        with self._lock:
            if not self._submitted_at:
                return self.pending, 0.0
            oldest = min(self._submitted_at.values())
            return self.pending, max(0.0, time.monotonic() - oldest)

    def _chain(self) -> list[dict]:
        """Chuỗi dự phòng từng câu Groq -> Cloudflare (Gemini là
        streaming riêng ở giao diện, đứng đầu chuỗi ưu tiên)."""
        cfg = self.online_config or {}
        chain = [dict(item) for item in cfg.get("chain") or []
                 if item.get("source") in ("groq", "cloudflare")
                 and item.get("api_key")]
        if chain:
            return chain
        if cfg.get("api_key") or cfg.get("proxy_url"):
            source = "cloudflare" if cfg.get("proxy_url") else "groq"
            return [{"source": source,
                     "label": cfg.get("source_label") or source,
                     "api_key": cfg.get("proxy_token")
                     or cfg.get("api_key", ""),
                     "base_url": cfg.get("base_url") or (
                         cfg.get("proxy_url", "").rstrip("/") + "/v1"
                         if cfg.get("proxy_url")
                         else online_ai.GROQ_BASE)}]
        return []

    def _online_configured(self) -> bool:
        """Online đã bật + có ít nhất một nguồn trong chuỗi."""
        cfg = self.online_config or {}
        return bool(cfg.get("enabled") and self._chain()
                    and cfg.get("mode", "auto") != "offline")

    def _online_source_label(self) -> str:
        actual = getattr(self, "actual_source", "")
        if actual:
            return online_ai.ONLINE_SOURCE_LABELS.get(actual, actual)
        chain = self._chain()
        if chain:
            return str(chain[0].get("label") or chain[0]["source"])
        cfg = self.online_config or {}
        if cfg.get("source_label"):
            return str(cfg["source_label"])
        return "Groq (khóa cá nhân)"

    def _note_actual_source(self, source: str, reason: str = "") -> None:
        # Chỉ báo khi NGUỒN thật sự đổi: lý do dự phòng đổi theo từng
        # câu song song là nguyên nhân huy hiệu nhảy chữ liên tục.
        changed = source != getattr(self, "actual_source", "")
        self.actual_source = source
        if reason:
            self.fallback_reason = reason
        elif changed:
            self.fallback_reason = ""
        if changed and getattr(self, "on_source", None) is not None:
            try:
                self.on_source(source, reason)
            except Exception:
                pass

    def online_diagnostic(self) -> str:
        """Lỗi online gần nhất + trạng thái thử lại, hiện bền trên UI."""
        if not self._last_online_error:
            return ""
        source = self._online_source_label()
        # Chỉ hiện nguyên nhân đã phân loại bằng tiếng Việt sạch;
        # chi tiết thô của máy chủ nằm trong nhật ký chẩn đoán,
        # không bao giờ lọt vào panel chép lời/biên bản.
        from .online_ai import classify_online_error
        reason = classify_online_error(self._last_online_error)
        remaining = self._online_cooldown_until - time.monotonic()
        if remaining > 0:
            return (f"Online {source} lỗi ({reason}) · "
                    f"đang chép offline dự phòng, thử lại chuỗi "
                    f"Gemini -> Groq -> Cloudflare sau "
                    f"{remaining:.0f} giây")
        return (f"Online {source} lỗi gần nhất ({reason}) · "
                "sẽ thử lại online ở câu tiếp theo")

    def _maybe_backlog_hint(self, pending: int) -> None:
        """Dồn hàng đợi kéo dài thì gợi ý MỘT lần, đúng nguyên nhân thật."""
        _pending, oldest_wait = self.queue_status()
        if (pending < BACKLOG_HINT_PENDING
                and oldest_wait < BACKLOG_HINT_WAIT_SEC):
            return
        now = time.monotonic()
        if now - self._backlog_hint_at < 180:
            return
        self._backlog_hint_at = now
        diagnostic = self.online_diagnostic()
        if diagnostic:
            # Online ĐÃ bật nhưng đang lỗi: không khuyên "bật AI online".
            hint = (f"{diagnostic}. Kiểm tra khóa Gemini/Groq và "
                    "mã Cloudflare trong Cài đặt.")
        elif self._online_usable():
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
        if not self._online_configured():
            return False
        return bool(self.router.order(allowed={"groq", "cloudflare"}))

    def _maybe_probe_higher_source(self) -> None:
        """Kiểm tra nhẹ nguồn cao hơn ở nền; tốt mới quay lại.

        Trước đây hết 30 giây nghỉ là câu kế tiếp tự thử lại nguồn
        hỏng và trả giá tới 12 giây chờ; nay nguồn dự phòng cứ chép
        tiếp, việc thử lại diễn ra song song và chỉ chuyển khi đã
        chứng minh nguồn cao hơn dùng được.
        """
        if self._probe_running or not self._online_configured():
            return
        candidate = self.router.probe_candidate(
            allowed={"groq", "cloudflare"})
        if not candidate:
            return
        item = next((i for i in self._chain()
                     if i["source"] == candidate), None)
        if item is None:
            self.router.record_probe(candidate, False)
            return
        self._probe_running = True
        cfg = dict(self.online_config or {})

        def probe() -> None:
            try:
                online_ai.check_online(
                    item["api_key"], timeout=4.0,
                    base_url=item["base_url"],
                    client_id=cfg.get("client_id", ""))
            except Exception as exc:
                kind = online_ai.error_kind(
                    str(exc), getattr(exc, "status", 0))
                self.router.record_probe(
                    candidate, False, kind,
                    online_ai.classify_online_error(
                        str(exc), getattr(exc, "status", 0)),
                    online_ai.cooldown_for_kind(kind))
            else:
                if self.router.record_probe(candidate, True):
                    self._note_actual_source(candidate, "")
                    self.on_status(
                        "🌐 Nguồn ưu tiên cao hơn đã dùng lại được: "
                        f"{item['label']}. App chuyển về nguồn này "
                        "từ câu kế tiếp.")
            finally:
                self._probe_running = False

        threading.Thread(target=probe, daemon=True,
                         name="stt-source-probe").start()

    def _placeholder(self, job: _Job) -> list[Segment]:
        utterance = job.utterance
        return [Segment(
            start=utterance.start, end=utterance.end,
            speaker=utterance.speaker or self.speaker_provider(),
            text=PLACEHOLDER_TEXT)]

    def _unblock_if_stuck(self, seq: int) -> None:
        """Câu đầu hàng đợi chờ quá STUCK_JOB_SEC: hiện placeholder để
        các câu sau không bị chặn vô hạn. Âm thanh vẫn còn trong WAV,
        lượt chép lại cuối buổi sẽ chép lại câu này đầy đủ."""
        with self._lock:
            job = self._jobs.get(seq)
            stuck = (
                job is not None and seq == self._next_emit
                and seq in self._submitted_at
                and time.monotonic() - job.submitted_at >= STUCK_JOB_SEC - 0.05)
        if stuck:
            self.on_status(
                "⚠ Một câu chép quá lâu nên tạm hiện "
                f"“{PLACEHOLDER_TEXT}” để không chặn các câu sau; "
                "lượt chép lại cuối buổi sẽ bổ sung đầy đủ.")
            self._complete(job, self._placeholder(job))

    def _complete(self, job: _Job, segments: list[Segment]) -> None:
        """Ghi nhận kết quả và hiển thị đúng thứ tự phát biểu.

        Idempotent: kết quả đến muộn của câu đã bị placeholder giải tỏa
        (seq đã qua) bị bỏ qua, không hiện trùng/lệch thứ tự.
        """
        with self._lock:
            if job.seq < self._next_emit or job.seq in self._results:
                return
            self._results[job.seq] = segments
            ready: list[Segment] = []
            while True:
                while self._next_emit in self._results:
                    ready.extend(self._results.pop(self._next_emit))
                    self._submitted_at.pop(self._next_emit, None)
                    self._jobs.pop(self._next_emit, None)
                    self._next_emit += 1
                    self.pending = max(0, self.pending - 1)
                # Câu kế tiếp cũng đã chờ quá lâu mà chưa có kết quả:
                # giải tỏa luôn thay vì chờ watchdog của riêng nó.
                nxt = self._jobs.get(self._next_emit)
                if (nxt is not None
                        and time.monotonic() - nxt.submitted_at
                        >= STUCK_JOB_SEC):
                    self._results[nxt.seq] = self._placeholder(nxt)
                    continue
                break
        for segment in ready:
            if segment.text != PLACEHOLDER_TEXT:
                self._context.append(segment.text)
            self.on_segment(segment)

    def _run_online(self, job: _Job) -> None:
        if job.seq < self._next_emit:
            return
        # Cấu hình + thứ tự nguồn chụp lúc nhận câu: câu đang chép
        # xong bằng nguồn cũ dù người dùng vừa đổi nguồn trong
        # Cài đặt; câu kế tiếp mới dùng nguồn mới.
        cfg = job.online_cfg if job.online_cfg is not None \
            else (self.online_config or {})
        chain = [dict(item) for item in cfg.get("chain") or []
                 if item.get("source") in ("groq", "cloudflare")
                 and item.get("api_key")] or self._chain()
        by_source = {item["source"]: item for item in chain}
        order = [by_source[src] for src in job.online_order
                 if src in by_source] or chain
        utterance = job.utterance
        failures: list[tuple[str, str]] = []
        raw_segments = None
        used = None
        demoted = False
        for index, item in enumerate(order):
            source = item["source"]
            try:
                raw_segments = online_ai.transcribe_groq(
                    utterance.audio, api_key=item["api_key"],
                    model=cfg.get("stt_model",
                                  online_ai.DEFAULT_GROQ_STT_MODEL),
                    prompt=self._initial_prompt(),
                    timeout=online_timeout_for(
                        source, len(utterance.audio) / 16000.0,
                        has_next_source=index + 1 < len(order)),
                    base_url=item["base_url"],
                    client_id=cfg.get("client_id", ""),
                    source=source)
                used = item
                break
            except Exception as exc:
                kind = online_ai.error_kind(
                    str(exc), getattr(exc, "status", 0))
                reason = online_ai.classify_online_error(
                    str(exc), getattr(exc, "status", 0))
                cooldown = self._cooldown_for(exc)
                self._source_cooldown_until[source] = (
                    time.monotonic() + cooldown)
                # Lỗi rõ ràng lùi nguồn dính ngay; lỗi tạm thời phải
                # hỏng 2 lần liên tiếp. Câu này vẫn được nguồn kế
                # tiếp cứu ngay, không mất chữ.
                demoted = self.router.record_failure(
                    source, kind, reason, cooldown) or demoted
                failures.append((source, reason))
                online_ai.log_online_error(
                    f"{source}: {exc}", getattr(exc, "status", 0))
                if getattr(exc, "shared_busy", False) \
                        and not self._shared_busy_notified:
                    self._shared_busy_notified = True
                    if self.on_shared_busy is not None:
                        self.on_shared_busy()
        if used is None:
            detail = "; ".join(f"{src}: {why}" for src, why in failures)
            self._online_failed(job, online_ai.OnlineAIError(
                "Chuỗi Groq -> Cloudflare chưa dùng được: " + detail))
            return
        self.router.record_success(used["source"])
        reason = ""
        if failures:
            reason = "; ".join(
                f"{online_ai.ONLINE_SOURCE_LABELS.get(src, src)} {why}"
                for src, why in failures)
            if demoted:
                # Chỉ báo một lần khi nguồn dính thật sự lùi, không
                # báo lại ở mọi câu được cứu (chống nhảy trạng thái).
                self.on_status(
                    f"⚠ {reason} · đã chuyển dự phòng "
                    f"{used['label']} và giữ nguồn này cho các câu "
                    "sau, không nhảy qua lại.")
        # Huy hiệu theo nguồn dính, không theo nguồn cứu từng câu:
        # hai câu song song xong lệch thứ tự không còn làm huy
        # hiệu nhảy Groq/Cloudflare qua lại.
        self._note_actual_source(
            self.router.sticky or used["source"], reason)
        segments: list[Segment] = []
        for seg in raw_segments or []:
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
        self._last_online_error = ""
        self._complete(job, segments)

    def _cooldown_for(self, exc: Exception) -> float:
        kind = online_ai.error_kind(str(exc), getattr(exc, "status", 0))
        return online_ai.cooldown_for_kind(kind)

    def note_online_failure(self, exc: Exception) -> float:
        cooldown = self._cooldown_for(exc)
        self._online_cooldown_until = time.monotonic() + cooldown
        self._last_online_error = str(exc) or exc.__class__.__name__
        return cooldown

    def run_online_self_test(self, timeout: float = 5.0) -> tuple[bool, str]:
        """Kiểm tra chuỗi Groq -> Cloudflare đầu buổi (Gemini streaming
        tự báo lỗi riêng). Nguồn đầu lỗi thì thử nguồn kế tiếp."""
        if not self._online_configured():
            return True, ""
        cfg = self.online_config or {}
        failures = []
        by_source = {i["source"]: i for i in self._chain()}
        ordered = [by_source[src] for src in self.router.order(
            allowed=set(by_source)) if src in by_source] \
            or self._chain()
        for item in ordered:
            try:
                online_ai.check_online(
                    item["api_key"], timeout=timeout,
                    base_url=item["base_url"],
                    client_id=cfg.get("client_id", ""))
            except Exception as exc:
                cooldown = self._cooldown_for(exc)
                self._source_cooldown_until[item["source"]] = (
                    time.monotonic() + cooldown)
                reason = online_ai.classify_online_error(
                    str(exc), getattr(exc, "status", 0))
                # Tự kiểm tra đầu buổi là bằng chứng rõ: lùi nguồn
                # ngay, không để câu đầu họp trả giá thử lại.
                self.router.record_failure(
                    item["source"],
                    online_ai.error_kind(
                        str(exc), getattr(exc, "status", 0)),
                    reason, cooldown, force_demote=True)
                failures.append(f"{item['label']}: {reason}")
                continue
            reason = "; ".join(failures)
            self.router.record_success(item["source"])
            self._note_actual_source(
                self.router.sticky or item["source"], reason)
            self._last_online_error = ""
            return True, (f"⚠ {reason} · đang dùng dự phòng "
                          f"{item['label']}." if reason else "")
        exc = online_ai.OnlineAIError("; ".join(failures))
        cooldown = self.note_online_failure(exc)
        return False, (
            f"⚠ Chuỗi online Groq -> Cloudflare chưa dùng được: "
            f"{'; '.join(failures)}. App chép offline dự phòng ngay "
            f"và tự thử lại sau {cooldown:.0f} giây.")

    def _online_failed(self, job: _Job, exc: Exception) -> None:
        """Cả chuỗi online lỗi: câu này về offline nhanh."""
        cooldown = self.note_online_failure(exc)
        # Giữ nguyên nguồn trên huy hiệu kèm lý do: xóa nguồn làm
        # huy hiệu "biến mất"/nhảy về nguồn mặc định giữa buổi họp.
        self._note_actual_source(
            self.router.sticky or self.actual_source,
            online_ai.classify_online_error(str(exc)))
        self.on_status(
            f"🏠 {exc} · đang chép offline dự phòng, tự thử lại "
            f"chuỗi Gemini -> Groq -> Cloudflare sau "
            f"{cooldown:.0f} giây.")
        job.fast_local = True
        self._ensure_pools()
        self._local_pool.submit(self._run_local, job)

    def _run_local(self, job: _Job) -> None:
        if job.seq < self._next_emit:
            return  # đã placeholder: không đốt CPU chép câu đã qua
        try:
            segments = self._transcribe_local(
                job.utterance, fast=job.fast_local)
        except Exception as exc:
            self.on_error(f"Lỗi chuyển lời: {exc}")
            segments = []
        self._complete(job, segments)

    def _transcribe_local(self, utterance: Utterance,
                          fast: bool = False) -> list[Segment]:
        # Dự phòng nhanh khi online chết: mô hình nhẹ đã tải sẵn (nếu
        # có) + beam 1, thay vì large-v3-turbo làm dồn hàng đợi máy yếu.
        model_name = self.model_name
        if fast:
            model_name = cached_smaller_model(self.model_name) or model_name
        model = self.models.get(model_name, self.device, self.on_status)
        segments, _info = model.transcribe(
            utterance.audio,
            language="vi",
            beam_size=(1 if fast else
                       adaptive_beam_size(self.beam_size, self.pending)),
            temperature=[0.0, 0.2, 0.4],
            condition_on_previous_text=False,
            repetition_penalty=1.1,
            no_repeat_ngram_size=3,
            initial_prompt=self._initial_prompt() or None,
            vad_filter=fast,
            vad_parameters=({"min_silence_duration_ms": 300}
                            if fast else None),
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
