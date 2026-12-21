"""Nhập file ghi âm đa định dạng: danh sách đuôi file + chuẩn hóa WAV."""
import os
import tempfile
import unittest
import wave

import numpy as np

from bienbanhop.audio import (
    SAMPLE_RATE,
    SUPPORTED_AUDIO_EXTENSIONS,
    AudioImportError,
    import_filetypes,
    normalize_to_wav,
    read_wav,
)


def _write_wav(path, seconds=1.0, rate=44100, channels=2):
    t = np.arange(int(seconds * rate)) / rate
    tone = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
    if channels == 2:
        data = np.stack([tone, tone], axis=1).reshape(-1)
    else:
        data = tone
    pcm = (np.clip(data, -1, 1) * 32767).astype(np.int16)
    with wave.open(path, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(pcm.tobytes())


class TestSupportedExtensions(unittest.TestCase):
    def test_common_recording_formats(self):
        for ext in (".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg",
                    ".opus", ".webm", ".amr", ".wma", ".mp4", ".3gp",
                    ".aiff", ".caf", ".mkv", ".mov", ".ts"):
            self.assertIn(ext, SUPPORTED_AUDIO_EXTENSIONS)

    def test_filetypes_has_all_files_option(self):
        types = import_filetypes()
        self.assertEqual(types[-1][1], "*.*")
        self.assertIn("*.m4a", types[0][1])
        self.assertIn("*.amr", types[0][1])


class TestNormalize(unittest.TestCase):
    def test_wav_stereo_44100_to_mono_16k(self):
        try:
            import av  # noqa: F401
        except ImportError:
            self.skipTest("PyAV chưa cài trong môi trường test")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "ghi-am-dien-thoai.wav")
            dst = os.path.join(tmp, "out.wav")
            _write_wav(src, seconds=1.0)
            duration = normalize_to_wav(src, dst)
            self.assertAlmostEqual(duration, 1.0, delta=0.1)
            data, rate = read_wav(dst)
            self.assertEqual(rate, SAMPLE_RATE)
            self.assertAlmostEqual(data.size / rate, 1.0, delta=0.1)

    def test_mp3_roundtrip_if_encoder_available(self):
        try:
            import av
        except ImportError:
            self.skipTest("PyAV chưa cài trong môi trường test")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hop.mp3")
            dst = os.path.join(tmp, "out.wav")
            try:
                with av.open(src, "w") as container:
                    stream = container.add_stream("mp3", rate=SAMPLE_RATE)
                    t = np.arange(SAMPLE_RATE) / SAMPLE_RATE
                    tone = (0.3 * np.sin(2 * np.pi * 220 * t))
                    frame = av.AudioFrame.from_ndarray(
                        (tone * 32767).astype(np.int16).reshape(1, -1),
                        format="s16", layout="mono")
                    frame.sample_rate = SAMPLE_RATE
                    for packet in stream.encode(frame):
                        container.mux(packet)
                    for packet in stream.encode(None):
                        container.mux(packet)
            except Exception:
                self.skipTest("Không có bộ mã hóa MP3 trong môi trường test")
            duration = normalize_to_wav(src, dst)
            self.assertAlmostEqual(duration, 1.0, delta=0.2)

    def test_broken_file_raises_vietnamese_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hong.m4a")
            with open(src, "wb") as handle:
                handle.write(b"khong phai file am thanh")
            with self.assertRaises(AudioImportError) as ctx:
                normalize_to_wav(src, os.path.join(tmp, "out.wav"))
            self.assertIn("hong.m4a", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
