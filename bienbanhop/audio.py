"""Ghi âm trực tiếp + cắt câu theo khoảng lặng (VAD).

Âm thanh được ghi thẳng xuống file WAV trong lúc họp (mất điện vẫn còn
file), đồng thời từng câu nói hoàn chỉnh được chuyển ngay cho bộ chuyển
lời để transcript và biên bản hiện song song với cuộc họp.
"""
from __future__ import annotations

import os
import queue
import threading
import wave
from dataclasses import dataclass

import numpy as np

SAMPLE_RATE = 16000


@dataclass
class Utterance:
    start: float  # giây, tính theo thời lượng đã ghi (không tính tạm dừng)
    end: float
    audio: np.ndarray  # float32 mono 16 kHz
    speaker: str = ""  # người nói được chọn tại thời điểm câu bắt đầu


class UtteranceSegmenter:
    """Cắt dòng âm thanh thành từng câu dựa trên năng lượng tiếng nói.

    - Ngưỡng nói thích ứng theo nền nhiễu đo được.
    - Giữ 0,3 giây đệm trước câu để không mất âm đầu.
    - Kết thúc câu sau khoảng lặng, hoặc cắt cứng khi câu quá dài để
      transcript không bị chờ quá lâu.
    """

    def __init__(
        self,
        sample_rate: int = SAMPLE_RATE,
        silence_sec: float = 0.65,
        min_speech_sec: float = 0.35,
        max_utterance_sec: float = 15.0,
        pre_roll_sec: float = 0.3,
        speaker_provider=None,
    ) -> None:
        self.speaker_provider = speaker_provider
        self._current_speaker = ""
        self.sample_rate = sample_rate
        self.frame = int(sample_rate * 0.03)  # khung 30 ms
        self.silence_frames = max(1, int(silence_sec / 0.03))
        self.min_speech_frames = max(1, int(min_speech_sec / 0.03))
        self.max_frames = max(1, int(max_utterance_sec / 0.03))
        self.pre_roll_frames = max(0, int(pre_roll_sec / 0.03))
        self._pending = np.zeros(0, dtype=np.float32)
        self._pre_roll: list[np.ndarray] = []
        self._current: list[np.ndarray] = []
        self._current_start_sample = 0
        self._samples_seen = 0
        self._speech_frames = 0
        self._silence_run = 0
        self._noise_floor = 0.004

    def _is_speech(self, frame: np.ndarray) -> bool:
        rms = float(np.sqrt(np.mean(np.square(frame)))) if frame.size else 0.0
        threshold = max(0.006, self._noise_floor * 2.5)
        if rms < threshold:
            # Cập nhật nền nhiễu chậm khi đang yên lặng.
            self._noise_floor = 0.97 * self._noise_floor + 0.03 * max(rms, 0.001)
            return False
        return True

    def feed(self, block: np.ndarray) -> list[Utterance]:
        """Nạp một khối âm thanh, trả về các câu vừa hoàn chỉnh."""
        finished: list[Utterance] = []
        data = np.asarray(block, dtype=np.float32).reshape(-1)
        if data.size == 0:
            return finished
        self._pending = np.concatenate([self._pending, data])
        while self._pending.size >= self.frame:
            frame = self._pending[: self.frame]
            self._pending = self._pending[self.frame :]
            utterance = self._feed_frame(frame)
            if utterance is not None:
                finished.append(utterance)
        return finished

    def _feed_frame(self, frame: np.ndarray) -> Utterance | None:
        frame_start = self._samples_seen
        self._samples_seen += frame.size
        speech = self._is_speech(frame)

        if not self._current:
            if speech:
                self._current = list(self._pre_roll) + [frame]
                pre = sum(item.size for item in self._pre_roll)
                self._current_start_sample = frame_start - pre
                self._speech_frames = 1
                self._silence_run = 0
                self._pre_roll = []
                # Ghi nhận người nói ngay khi câu bắt đầu, không chờ tới
                # lúc chuyển lời xong (khi đó có thể đã đổi người nói).
                self._current_speaker = (
                    self.speaker_provider() if self.speaker_provider else ""
                )
            else:
                self._pre_roll.append(frame)
                if len(self._pre_roll) > self.pre_roll_frames:
                    self._pre_roll.pop(0)
            return None

        self._current.append(frame)
        if speech:
            self._speech_frames += 1
            self._silence_run = 0
        else:
            self._silence_run += 1

        too_long = len(self._current) >= self.max_frames
        ended = self._silence_run >= self.silence_frames
        if too_long or ended:
            return self._finish()
        return None

    def _finish(self) -> Utterance | None:
        if not self._current:
            return None
        audio = np.concatenate(self._current)
        start_sample = self._current_start_sample
        speech_frames = self._speech_frames
        speaker = self._current_speaker
        self._current_speaker = ""
        self._current = []
        self._speech_frames = 0
        self._silence_run = 0
        self._pre_roll = []
        if speech_frames < self.min_speech_frames:
            return None
        return Utterance(
            start=start_sample / self.sample_rate,
            end=(start_sample + audio.size) / self.sample_rate,
            audio=prepare_audio(audio),
            speaker=speaker,
        )

    def flush(self) -> Utterance | None:
        """Lấy câu cuối còn dang dở khi dừng ghi âm."""
        if self._pending.size:
            self._samples_seen += self._pending.size
            if self._current:
                self._current.append(self._pending)
                self._speech_frames += 1
            self._pending = np.zeros(0, dtype=np.float32)
        return self._finish()


def prepare_audio(audio: np.ndarray) -> np.ndarray:
    """Khử DC và chuẩn hóa âm lượng nhẹ trước khi đưa vào Whisper."""
    data = np.asarray(audio, dtype=np.float32).reshape(-1)
    if data.size == 0:
        return data
    data = data - float(np.mean(data))
    peak = float(np.max(np.abs(data)))
    if 0.01 < peak < 0.9:
        gain = min(0.9 / peak, 4.0)
        data = np.clip(data * gain, -1.0, 1.0)
    return data.astype(np.float32)


def list_input_devices() -> list[dict]:
    """Danh sách micro khả dụng (rỗng nếu không đọc được thiết bị)."""
    try:
        import sounddevice as sd

        devices = []
        for index, info in enumerate(sd.query_devices()):
            if info.get("max_input_channels", 0) > 0:
                devices.append(
                    {"index": index, "name": str(info.get("name", index))}
                )
        return devices
    except Exception:
        return []


class Denoiser:
    """Lọc ồn mức cao: trừ phổ tạp âm nền + cổng ồn mềm.

    Học phổ ồn khi im lặng (quạt, điều hòa, ù phòng), trừ khỏi
    từng khung; giữ sàn 12% để tiếng nói xa không bị cắt cụt.
    Chạy ở luồng nền, khung 480 mẫu (30ms) FFT nhẹ cho máy yếu.
    """

    def __init__(self):
        self._noise = None
        self._hp_prev_in = 0.0
        self._hp_prev_out = 0.0

    def process(self, block):
        # Lọc thông cao 80Hz: bỏ ù điện, rung bàn, tiếng gió trầm.
        out = np.empty_like(block)
        a = 0.969
        prev_in, prev_out = self._hp_prev_in, self._hp_prev_out
        for i, x in enumerate(block):
            y = a * (prev_out + x - prev_in)
            out[i] = y
            prev_in, prev_out = x, y
        self._hp_prev_in, self._hp_prev_out = prev_in, prev_out
        block = out
        if block.size < 64:
            return block
        spec = np.fft.rfft(block * np.hanning(block.size))
        mag = np.abs(spec)
        rms = float(np.sqrt(np.mean(np.square(block))))
        if self._noise is None or self._noise.shape != mag.shape:
            self._noise = mag.copy()
        elif rms < 0.02:  # im lặng: cập nhật hồ sơ ồn
            self._noise = 0.92 * self._noise + 0.08 * mag
        # Trừ phổ mạnh: hệ số 1.6, sàn giữ 12% biên độ gốc.
        clean_mag = np.maximum(mag - 1.6 * self._noise, 0.12 * mag)
        clean = np.fft.irfft(spec * (clean_mag / np.maximum(mag, 1e-9)),
                              n=block.size)
        # Cổng ồn mềm: khung toàn ồn nền bị hạ xuống 25%.
        if rms < 0.012:
            clean = clean * 0.25
        return np.clip(clean.astype(np.float32), -1.0, 1.0)


class Recorder:
    """Ghi âm từ micro, ghi WAV tăng dần và phát câu cho bộ chuyển lời.

    Callback âm thanh (thời gian thực) CHỈ sao khối + tính mức âm rồi
    đưa vào hàng đợi. Ghi WAV, cắt câu VAD và gọi on_utterance (nơi
    nhận diện người nói MFCC chạy) đều ở luồng xử lý riêng: trước đây
    MFCC chạy ngay trong callback âm thanh, chặn luồng âm thanh và
    tranh GIL với giao diện làm toàn bộ app giật/đứng hình máy yếu.
    """

    def __init__(self, on_utterance, on_level, speaker_provider=None,
                 on_audio_chunk=None) -> None:
        self.on_utterance = on_utterance
        # Khối âm thanh thô (float32 16 kHz) cho chép lời streaming
        # thật (Gemini Live); None thì không phát, không tốn gì thêm.
        self.on_audio_chunk = on_audio_chunk
        self.on_level = on_level
        self.speaker_provider = speaker_provider
        self.segmenter = UtteranceSegmenter(speaker_provider=speaker_provider)
        self._stream = None
        self._wav: wave.Wave_write | None = None
        self._lock = threading.Lock()
        self.recording = False
        self.paused = False
        self.samples_recorded = 0
        self.audio_path = ""
        self._gain = 1.0  # hệ số khuếch đại tự động cho micro nhỏ tiếng
        self._denoiser = Denoiser()
        self._block_queue: queue.Queue = queue.Queue(maxsize=400)
        self._worker: threading.Thread | None = None

    @property
    def elapsed(self) -> float:
        return self.samples_recorded / SAMPLE_RATE

    def start(self, audio_path: str, device_index: int | None = None) -> None:
        import sounddevice as sd

        os.makedirs(os.path.dirname(audio_path) or ".", exist_ok=True)
        self.audio_path = audio_path
        self.segmenter = UtteranceSegmenter(
            speaker_provider=self.speaker_provider)
        self.samples_recorded = 0
        self._gain = 1.0
        self.paused = False
        wav = wave.open(audio_path, "wb")
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        self._wav = wav
        # Luồng xử lý: ghi WAV + cắt câu + phát câu (MFCC ở đây).
        self._block_queue = queue.Queue(maxsize=400)
        self._worker = threading.Thread(
            target=self._process_loop, daemon=True,
            name="recorder-process")
        self._worker.start()
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                device=device_index,
                blocksize=int(SAMPLE_RATE * 0.03),
                callback=self._callback,
            )
            self._stream.start()
        except Exception:
            self._block_queue.put(None)
            wav.close()
            self._wav = None
            raise
        self.recording = True

    def _callback(self, indata, frames, time_info, status) -> None:
        # Kể cả khi có cờ trạng thái (tràn đệm), vẫn giữ phần âm thanh
        # nhận được thay vì bỏ cả khối như bản cũ.
        block = np.asarray(indata, dtype=np.float32).reshape(-1).copy()
        raw_peak = float(np.max(np.abs(block))) if block.size else 0.0
        # Khuếch đại tự động: micro nhỏ tiếng được nâng dần tới mức chuẩn
        # (đỉnh ~0,6), tối đa 16 lần cho người ngồi xa; tiếng to thì hạ gain nhanh để tránh vỡ.
        if raw_peak > 0.008:  # nghe cả tiếng nói xa rất nhỏ
            target = min(16.0, max(1.0, 0.6 / raw_peak))
            if target < self._gain:
                self._gain = max(target, self._gain * 0.7)
            else:
                self._gain = min(target, self._gain * 1.15 + 0.05)
        if self._gain != 1.0:
            block = np.clip(block * self._gain, -1.0, 1.0)
        level = float(np.sqrt(np.mean(np.square(block)))) if block.size else 0.0
        peak = float(np.max(np.abs(block))) if block.size else 0.0
        try:
            self.on_level(level, peak)
        except Exception:
            pass
        if not self.recording or self.paused:
            return
        self.samples_recorded += block.size
        try:
            self._block_queue.put_nowait(block)
        except queue.Full:
            # Luồng xử lý tụt hậu quá xa: bỏ khối cũ nhất để âm thanh
            # trực tiếp không trễ dần; WAV vẫn ghi phần còn lại.
            try:
                self._block_queue.get_nowait()
                self._block_queue.put_nowait(block)
            except Exception:
                pass

    def _process_loop(self) -> None:
        """Luồng nền: ghi WAV, cắt câu, phát câu/streaming chunk."""
        while True:
            block = self._block_queue.get()
            if block is None:
                break
            try:
                block = self._denoiser.process(block)
                with self._lock:
                    if self._wav is not None:
                        pcm = (np.clip(block, -1.0, 1.0)
                               * 32767).astype(np.int16)
                        self._wav.writeframes(pcm.tobytes())
                    utterances = self.segmenter.feed(block)
                if self.on_audio_chunk is not None:
                    try:
                        self.on_audio_chunk(block)
                    except Exception:
                        pass
                for utterance in utterances:
                    try:
                        self.on_utterance(utterance)
                    except Exception:
                        pass
            except Exception:
                continue
        # Dừng: xả câu cuối còn trong bộ cắt câu.
        try:
            with self._lock:
                final = self.segmenter.flush()
                if self._wav is not None:
                    self._wav.close()
                    self._wav = None
            if final is not None:
                self.on_utterance(final)
        except Exception:
            pass

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def stop(self) -> float:
        """Dừng ghi, trả về thời lượng đã ghi (giây).

        Chờ luồng xử lý xả hết khối còn đệm + câu cuối (tối đa vài
        giây) để không mất chữ cuối buổi; việc chờ diễn ra ngoài
        callback âm thanh nên không chặn micro.
        """
        self.recording = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        worker = self._worker
        self._worker = None
        if worker is not None:
            self._block_queue.put(None)
            worker.join(timeout=10.0)
        return self.elapsed


# Định dạng ghi âm nhập được: điện thoại (m4a/aac/amr/3gp/caf...),
# PC (wav/mp3/wma/webm...), máy ghi âm (mp3/wma/aiff...) và video
# có tiếng (mp4/mkv/mov/ts...). PyAV/FFmpeg giải mã được hầu hết.
SUPPORTED_AUDIO_EXTENSIONS = (
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".webm",
    ".amr", ".awb", ".wma", ".mp4", ".m4b", ".3gp", ".3gpp",
    ".aiff", ".aif", ".caf", ".mkv", ".mov", ".ts", ".mts", ".m2ts",
    ".mp2", ".mpga", ".oga", ".spx", ".ra", ".ac3", ".eac3", ".dts",
    ".alac", ".ape", ".wv", ".mka", ".avi", ".wmv", ".flv", ".f4v",
)


def import_filetypes() -> list[tuple[str, str]]:
    """Danh sách lọc file cho hộp thoại chọn file ghi âm."""
    patterns = " ".join("*" + ext for ext in SUPPORTED_AUDIO_EXTENSIONS)
    return [
        ("Tất cả file ghi âm", patterns),
        ("Âm thanh", "*.wav *.mp3 *.m4a *.aac *.flac *.ogg *.opus "
                     "*.webm *.amr *.wma *.aiff *.aif *.caf"),
        ("Video có tiếng", "*.mp4 *.mkv *.mov *.3gp *.ts *.avi *.wmv"),
        ("Tất cả file", "*.*"),
    ]


class AudioImportError(Exception):
    """File ghi âm không đọc/giải mã được."""


def normalize_to_wav(source_path: str, dest_path: str) -> float:
    """Giải mã mọi định dạng về WAV 16 kHz mono; trả về thời lượng (giây).

    Dùng PyAV (đi kèm faster-whisper, đã đóng gói trong bản cài đặt).
    File video chỉ lấy rãnh âm thanh đầu tiên. Ném AudioImportError với
    thông báo tiếng Việt nêu rõ tên file nếu không đọc được.
    """
    name = os.path.basename(source_path)
    ext = os.path.splitext(source_path)[1].lower() or "(không có đuôi)"
    samples = _decode_to_mono16k(source_path)
    if samples is None or samples.size == 0:
        raise AudioImportError(
            f"Không đọc được âm thanh trong file “{name}” (định dạng {ext}). "
            "File có thể bị hỏng, bị khóa bản quyền (DRM), hoặc là video "
            "không có rãnh tiếng. Hãy thử mở file bằng trình phát khác "
            "để kiểm tra, hoặc xuất/chuyển file sang MP3/WAV rồi nhập lại.")
    os.makedirs(os.path.dirname(dest_path) or ".", exist_ok=True)
    tmp_path = dest_path + ".tmp"
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
    with wave.open(tmp_path, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm.tobytes())
    os.replace(tmp_path, dest_path)
    return samples.size / SAMPLE_RATE


def _decode_to_mono16k(source_path: str) -> np.ndarray | None:
    try:
        import av
    except ImportError:
        av = None
    if av is not None:
        try:
            chunks: list[np.ndarray] = []
            with av.open(source_path) as container:
                if not container.streams.audio:
                    return None
                stream = container.streams.audio[0]
                resampler = av.AudioResampler(
                    format="s16", layout="mono", rate=SAMPLE_RATE)
                for frame in container.decode(stream):
                    for out in resampler.resample(frame):
                        chunks.append(
                            out.to_ndarray().reshape(-1).astype(np.float32)
                            / 32768.0)
                for out in resampler.resample(None):
                    chunks.append(
                        out.to_ndarray().reshape(-1).astype(np.float32)
                        / 32768.0)
            if chunks:
                return np.concatenate(chunks)
            return None
        except Exception:
            pass  # thử đường dự phòng bên dưới
    try:
        from faster_whisper.audio import decode_audio

        return np.asarray(
            decode_audio(source_path, sampling_rate=SAMPLE_RATE),
            dtype=np.float32)
    except Exception:
        return None


def read_wav(path: str) -> tuple[np.ndarray, int]:
    """Đọc file WAV 16-bit mono/stereo thành float32 mono."""
    with wave.open(path, "rb") as wav:
        channels = wav.getnchannels()
        width = wav.getsampwidth()
        rate = wav.getframerate()
        raw = wav.readframes(wav.getnframes())
    if width != 2:
        raise ValueError("Chỉ hỗ trợ phát lại WAV 16-bit.")
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


class Player:
    """Phát lại bản ghi, hỗ trợ nghe từ mốc của một câu phát biểu."""

    def __init__(self) -> None:
        self._data: np.ndarray | None = None
        self._rate = SAMPLE_RATE
        self.playing = False

    def load(self, path: str) -> float:
        self._data, self._rate = read_wav(path)
        return self._data.size / self._rate

    def play_from(self, seconds: float) -> None:
        if self._data is None:
            return
        import sounddevice as sd

        start = int(max(0.0, seconds) * self._rate)
        sd.stop()
        sd.play(self._data[start:], self._rate)
        self.playing = True

    def stop(self) -> None:
        try:
            import sounddevice as sd

            sd.stop()
        except Exception:
            pass
        self.playing = False


class LevelMeter:
    """Hàng đợi mức âm an toàn giữa luồng âm thanh và giao diện."""

    def __init__(self) -> None:
        self._queue: queue.Queue = queue.Queue(maxsize=4)

    def push(self, level: float, peak: float) -> None:
        try:
            self._queue.put_nowait((level, peak))
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait((level, peak))
            except queue.Full:
                pass

    def drain(self) -> list[tuple[float, float]]:
        items = []
        while True:
            try:
                items.append(self._queue.get_nowait())
            except queue.Empty:
                return items
