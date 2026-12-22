"""Tự nhận diện người phát biểu (diarization) nhẹ, chạy offline.

Chỉ dùng numpy (đã có sẵn trong gói cài đặt) nên không thêm thư viện
nặng và không ảnh hưởng đóng gói PyInstaller. Cách làm:

1. Mỗi câu nói hoàn chỉnh được trích một "dấu vân giọng" gọn: MFCC rút
   gọn (lọc mel + DCT tự cài bằng numpy) lấy trung bình/độ lệch trên các
   khung có tiếng, cộng thêm cao độ (F0) ước lượng bằng tự tương quan.
2. Dấu vân được so với các cụm người nói đã biết bằng độ tương đồng
   cosine; giống đủ ngưỡng thì thuộc về người đó, khác hẳn thì tạo
   người nói mới ("Người nói 1", "Người nói 2", ...), tối đa 9 người.
3. Câu quá ngắn hoặc quá nhỏ tiếng thì giữ nguyên người nói trước đó,
   tránh nhảy nhãn lung tung vì một tiếng "ừ", "dạ" ngắn.

Giới hạn thực tế: đây là nhận diện nhẹ trên máy yếu, không phải mô hình
diarization chuyên dụng. Hai giọng rất giống nhau, nói chồng nhau, hoặc
micro xa/ồn có thể bị gộp nhầm hoặc tách nhầm. Người dùng luôn sửa được
bằng cách bấm thẻ tên thành phần: tên đó thắng và cụm giọng học tên đó.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

import numpy as np

# Bảng màu cố định theo thứ tự người nói xuất hiện (khớp SPEAKER_COLORS
# trong ui.py để sóng âm, thẻ tên và dòng chép lời cùng một màu).
SPEAKER_PALETTE = [
    "#5B3DF0", "#E8890C", "#0B8A76", "#C026D3", "#E11D63",
    "#0284C7", "#65A30D", "#DC2626", "#4F46E5", "#B45309",
]

MAX_SPEAKERS = 9
UNKNOWN_LABEL = "Chưa xác định"
# Ngưỡng cosine để coi là cùng một giọng. MFCC rút gọn của cùng một
# người thường > 0,8; hai người khác nhau thường < 0,65.
SIMILARITY_THRESHOLD = 0.72
MIN_RELIABLE_SEC = 0.6
# Vùng mờ quanh ngưỡng: câu ngắn/ồn của cùng một người dễ rơi xuống
# 0,62-0,72. Trước đây rơi dưới ngưỡng là tạo "Người nói" mới ngay
# nên một người bị tách thành hai ba nhãn. Nay câu trong vùng mờ
# gán cho cụm gần nhất (không học vào tâm cụm) trừ khi câu đủ dài
# và đủ khác hẳn mới tạo người mới.
AMBIGUOUS_FLOOR = 0.62
NEW_SPEAKER_MIN_SEC = 2.5
NEW_SPEAKER_MAX_SIM = 0.68
# Hysteresis đổi người: cụm khác phải giống hơn cụm người đang nói
# một khoảng rõ ràng mới chuyển nhãn; câu ngắn thì khoảng này lớn
# hơn, tránh một tiếng "dạ/ừ" của người khác làm nhảy nhãn rồi nhảy
# lại. Thẻ tên thủ công luôn thắng, không qua hysteresis.
SWITCH_MARGIN = 0.06
SHORT_UTTERANCE_SEC = 1.5
SHORT_SWITCH_MARGIN = 0.12


def _mel_filterbank(sr: int, n_fft: int, n_filters: int = 26,
                    fmin: float = 80.0, fmax: float = 7600.0) -> np.ndarray:
    """Ma trận lọc mel (n_filters x n_fft//2+1), cài thuần bằng numpy."""
    def hz_to_mel(hz: float) -> float:
        return 2595.0 * np.log10(1.0 + hz / 700.0)

    def mel_to_hz(mel: float) -> float:
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)

    points = mel_to_hz(np.linspace(hz_to_mel(fmin), hz_to_mel(fmax),
                                   n_filters + 2))
    bins = np.floor((n_fft + 1) * points / sr).astype(int)
    bins = np.clip(bins, 0, n_fft // 2)
    filters = np.zeros((n_filters, n_fft // 2 + 1), dtype=np.float64)
    for i in range(n_filters):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        if center <= left:
            center = left + 1
        if right <= center:
            right = center + 1
        for j in range(left, center):
            filters[i, j] = (j - left) / max(center - left, 1)
        for j in range(center, right):
            filters[i, j] = (right - j) / max(right - center, 1)
    return filters


def _dct_matrix(n_in: int, n_out: int) -> np.ndarray:
    n = np.arange(n_in)
    k = np.arange(n_out)[:, None]
    return np.cos(np.pi * k * (2 * n + 1) / (2 * n_in))


_MEL_CACHE: dict[tuple[int, int], np.ndarray] = {}
_DCT = _dct_matrix(26, 13)


def _estimate_f0(frame: np.ndarray, sr: int) -> float:
    """Ước lượng cao độ một khung bằng tự tương quan (0 nếu không rõ)."""
    frame = frame - np.mean(frame)
    if float(np.sqrt(np.mean(frame ** 2))) < 0.01:
        return 0.0
    corr = np.correlate(frame, frame, mode="full")[len(frame) - 1:]
    if corr[0] <= 0:
        return 0.0
    corr = corr / corr[0]
    lo = int(sr / 400)   # 400 Hz
    hi = min(int(sr / 70), len(corr) - 1)  # 70 Hz
    if hi <= lo:
        return 0.0
    lag = lo + int(np.argmax(corr[lo:hi]))
    if corr[lag] < 0.35:
        return 0.0
    return sr / lag


def voice_embedding(audio: np.ndarray, sr: int = 16000) -> np.ndarray | None:
    """Dấu vân giọng của một câu nói; None nếu quá ngắn/quá nhỏ tiếng.

    Trả về vector đã chuẩn hóa L2 để so cosine trực tiếp.
    """
    data = np.asarray(audio, dtype=np.float64).reshape(-1)
    if data.size < int(sr * MIN_RELIABLE_SEC):
        return None
    data = data - np.mean(data)
    peak = float(np.max(np.abs(data))) if data.size else 0.0
    if peak < 0.02:
        return None
    data = data / peak
    # Tiền nhấn (pre-emphasis) tăng tần số cao, chuẩn trong MFCC.
    data = np.append(data[0], data[1:] - 0.97 * data[:-1])

    frame_len = int(sr * 0.025)   # 25 ms
    hop = int(sr * 0.010)         # 10 ms
    n_fft = 512
    if data.size < frame_len:
        return None
    n_frames = 1 + (data.size - frame_len) // hop
    # Giới hạn số khung để câu dài 20 giây vẫn tính nhanh trên máy yếu.
    if n_frames > 600:
        step = int(np.ceil(n_frames / 600))
    else:
        step = 1
    starts = np.arange(0, n_frames, step) * hop
    frames = np.stack([data[s:s + frame_len] for s in starts])
    energies = np.sqrt(np.mean(frames ** 2, axis=1))
    # Chỉ giữ khung có tiếng (trên 30% mức năng lượng trung vị của các
    # khung mạnh) để khoảng lặng/ồn nền không kéo lệch dấu vân.
    gate = max(0.02, float(np.percentile(energies, 70)) * 0.3)
    voiced = frames[energies >= gate]
    if len(voiced) < 12:  # dưới ~0,12 giây tiếng rõ: không đáng tin
        return None
    windowed = voiced * np.hamming(frame_len)
    spectrum = np.abs(np.fft.rfft(windowed, n=n_fft, axis=1)) ** 2
    key = (sr, n_fft)
    if key not in _MEL_CACHE:
        _MEL_CACHE[key] = _mel_filterbank(sr, n_fft)
    mel_energy = spectrum @ _MEL_CACHE[key].T
    log_mel = np.log(mel_energy + 1e-10)
    mfcc = log_mel @ _DCT.T          # (khung, 13)
    mfcc = mfcc[:, 1:]               # bỏ c0 (chủ yếu là âm lượng)
    # Chuẩn hóa theo câu (CMVN) giảm ảnh hưởng micro/phòng họp.
    mfcc = (mfcc - mfcc.mean(axis=0)) / (mfcc.std(axis=0) + 1e-8)
    # Sau CMVN, trung bình bằng 0 nên dùng lại trung bình MFCC gốc đã
    # trừ trung bình toàn cục của câu: giữ hình dạng phổ trung bình.
    raw_mean = (log_mel @ _DCT.T)[:, 1:].mean(axis=0)
    raw_mean = raw_mean - raw_mean.mean()
    # Delta MFCC (tốc độ biến thiên phổ theo thời gian) giúp phân
    # biệt giọng có hình dạng phổ trung bình giống nhau nhưng cách
    # phát âm/nhịp điệu khác nhau, nhất là tiếng Việt nhiều thanh.
    delta = np.diff(mfcc, axis=0)
    parts = [
        raw_mean / (np.linalg.norm(raw_mean) + 1e-8) * 1.2,
        mfcc.std(axis=0) * 0.3,
        (np.abs(delta).mean(axis=0) * 0.35
         if len(delta) else np.zeros(mfcc.shape[1])),
    ]
    # Cao độ: lấy mẫu tối đa 40 khung để nhẹ máy.
    f0s = []
    idx = np.linspace(0, len(voiced) - 1, min(40, len(voiced))).astype(int)
    for i in idx:
        f0 = _estimate_f0(voiced[i], sr)
        if f0 > 0:
            f0s.append(f0)
    if len(f0s) >= 5:
        log_f0s = np.log(np.asarray(f0s) / 150.0)
        # Trung vị + tứ phân vị cao độ: khoảng cao độ ổn định theo
        # người nói hơn một giá trị trung vị đơn lẻ.
        parts.append(np.array([
            float(np.median(log_f0s)) * 3.0,
            float(np.std(log_f0s)) * 0.5,
            float(np.percentile(log_f0s, 25)) * 1.2,
            float(np.percentile(log_f0s, 75)) * 1.2,
        ]))
    else:
        parts.append(np.zeros(4))
    embedding = np.concatenate(parts).astype(np.float64)
    norm = float(np.linalg.norm(embedding))
    if norm < 1e-8:
        return None
    return embedding / norm


@dataclass
class SpeakerCluster:
    cluster_id: int
    label: str
    color: str
    centroid: np.ndarray
    count: int = 1


@dataclass
class SpeakerAssignment:
    label: str
    color: str
    cluster_id: int  # -1 khi chưa có cụm nào (câu đầu quá ngắn)
    similarity: float = 0.0
    is_new: bool = False
    reliable: bool = True


@dataclass
class OnlineDiarizer:
    """Phân cụm người nói trực tuyến theo từng câu hoàn chỉnh."""

    palette: list[str] = field(default_factory=lambda: list(SPEAKER_PALETTE))
    max_speakers: int = MAX_SPEAKERS
    threshold: float = SIMILARITY_THRESHOLD
    _clusters: list[SpeakerCluster] = field(default_factory=list)
    _last: SpeakerAssignment | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # -- truy vấn ------------------------------------------------------
    @property
    def speakers(self) -> list[SpeakerCluster]:
        with self._lock:
            return list(self._clusters)

    def color_for(self, label: str) -> str | None:
        with self._lock:
            for cluster in self._clusters:
                if cluster.label == label:
                    return cluster.color
        match = re.fullmatch(r"Người nói (\d+)", label or "")
        if match:
            index = int(match.group(1)) - 1
            return self.palette[index % len(self.palette)]
        return None

    def reset(self) -> None:
        with self._lock:
            self._clusters = []
            self._last = None

    # -- đổi tên cụm theo tên thành phần -------------------------------
    def rename(self, label: str, name: str) -> bool:
        name = (name or "").strip()
        if not name:
            return False
        with self._lock:
            for cluster in self._clusters:
                if cluster.label == label:
                    cluster.label = name
                    if self._last and self._last.cluster_id == cluster.cluster_id:
                        self._last = SpeakerAssignment(
                            name, cluster.color, cluster.cluster_id,
                            self._last.similarity, reliable=self._last.reliable)
                    return True
        return False

    # -- nhận diện chính -----------------------------------------------
    def identify(self, audio: np.ndarray, sr: int = 16000,
                 manual_name: str | None = None) -> SpeakerAssignment:
        """Gán người nói cho một câu; manual_name (thẻ tên) luôn thắng."""
        manual = (manual_name or "").strip()
        if manual == UNKNOWN_LABEL:
            manual = ""
        embedding = voice_embedding(audio, sr)
        with self._lock:
            if embedding is None:
                # Câu quá ngắn/nhỏ tiếng: giữ người nói trước đó.
                if manual:
                    cluster = self._cluster_for_name_locked(manual, None)
                    if cluster is not None:
                        return self._remember_locked(
                            cluster, 1.0, reliable=False)
                    return SpeakerAssignment(
                        manual, self._color_for_name_locked(manual), -1,
                        reliable=False)
                if self._last is not None:
                    last = self._last
                    return SpeakerAssignment(
                        last.label, last.color, last.cluster_id,
                        last.similarity, reliable=False)
                return SpeakerAssignment(
                    "Người nói 1", self.palette[0], -1, reliable=False)

            best, best_sim = self._nearest_locked(embedding)
            if manual:
                named = self._cluster_for_name_locked(manual, embedding)
                if named is not None:
                    self._update_locked(named, embedding)
                    return self._remember_locked(named, 1.0)
                # Chưa có cụm mang tên này: gắn tên vào cụm gần nhất nếu
                # đủ giống, không thì tạo cụm mới mang tên đó.
                if best is not None and best_sim >= self.threshold:
                    best.label = manual
                    self._update_locked(best, embedding)
                    return self._remember_locked(best, best_sim)
                cluster = self._new_cluster_locked(embedding, label=manual)
                if cluster is None:  # đã đủ số người tối đa
                    self._update_locked(best, embedding)
                    return self._remember_locked(best, best_sim)
                return self._remember_locked(cluster, 1.0, is_new=True)

            duration = float(np.asarray(audio).size) / max(sr, 1)
            return self._assign_locked(embedding, duration)

    def _assign_locked(self, embedding: np.ndarray,
                       duration_sec: float) -> SpeakerAssignment:
        """Gán cụm tự động: hysteresis + vùng mờ chống tách/gộp nhầm."""
        best, best_sim = self._nearest_locked(embedding)
        if best is None:
            cluster = self._new_cluster_locked(embedding)
            return self._remember_locked(cluster, 1.0, is_new=True)
        last_cluster = None
        if self._last is not None:
            for cluster in self._clusters:
                if cluster.cluster_id == self._last.cluster_id:
                    last_cluster = cluster
                    break
        if last_cluster is not None and best is not last_cluster:
            last_sim = float(np.dot(embedding, last_cluster.centroid))
            margin = (SHORT_SWITCH_MARGIN
                      if duration_sec < SHORT_UTTERANCE_SEC
                      else SWITCH_MARGIN)
            # Cụm khác chưa giống hơn rõ ràng: giữ người đang nói,
            # không học câu mờ này vào tâm cụm nào.
            if best_sim - last_sim < margin:
                return self._remember_locked(
                    last_cluster, last_sim, reliable=False)
        if best_sim >= self.threshold:
            self._update_locked(best, embedding)
            return self._remember_locked(best, best_sim)
        # Dưới ngưỡng: chỉ tạo người mới khi câu đủ dài và khác hẳn;
        # câu ngắn/trong vùng mờ gán cụm gần nhất, không học vào tâm
        # để một câu nhiễu không kéo lệch giọng đã học.
        if (best_sim >= NEW_SPEAKER_MAX_SIM
                or (duration_sec < NEW_SPEAKER_MIN_SEC
                    and best_sim >= AMBIGUOUS_FLOOR)):
            return self._remember_locked(
                best, best_sim, reliable=False)
        cluster = self._new_cluster_locked(embedding)
        if cluster is None:  # chạm trần: gán vào cụm gần nhất
            return self._remember_locked(
                best, best_sim, reliable=False)
        return self._remember_locked(cluster, best_sim, is_new=True)

    # -- nội bộ (đã giữ khóa) -------------------------------------------
    def _nearest_locked(self, embedding: np.ndarray):
        best, best_sim = None, -1.0
        for cluster in self._clusters:
            sim = float(np.dot(embedding, cluster.centroid))
            if sim > best_sim:
                best, best_sim = cluster, sim
        return best, best_sim

    def _cluster_for_name_locked(self, name: str,
                                 embedding: np.ndarray | None):
        for cluster in self._clusters:
            if cluster.label == name:
                return cluster
        if embedding is None:
            return None
        return None

    def _color_for_name_locked(self, name: str) -> str:
        index = sum(name.encode("utf-8")) % len(self.palette)
        return self.palette[index]

    def _new_cluster_locked(self, embedding: np.ndarray,
                            label: str | None = None) -> SpeakerCluster | None:
        if len(self._clusters) >= self.max_speakers:
            return None
        index = len(self._clusters)
        cluster = SpeakerCluster(
            cluster_id=index,
            label=label or f"Người nói {index + 1}",
            color=self.palette[index % len(self.palette)],
            centroid=embedding.copy(),
        )
        self._clusters.append(cluster)
        return cluster

    def _update_locked(self, cluster: SpeakerCluster,
                       embedding: np.ndarray) -> None:
        # Trung bình trượt: cụm học dần giọng, nhưng câu đầu vẫn có
        # trọng số để không bị một câu nhiễu kéo lệch hẳn.
        alpha = 1.0 / min(cluster.count + 1, 12)
        centroid = (1.0 - alpha) * cluster.centroid + alpha * embedding
        norm = float(np.linalg.norm(centroid))
        if norm > 1e-8:
            cluster.centroid = centroid / norm
        cluster.count += 1

    def _remember_locked(self, cluster: SpeakerCluster, similarity: float,
                         is_new: bool = False,
                         reliable: bool = True) -> SpeakerAssignment:
        assignment = SpeakerAssignment(
            label=cluster.label, color=cluster.color,
            cluster_id=cluster.cluster_id, similarity=similarity,
            is_new=is_new, reliable=reliable)
        self._last = assignment
        return assignment
