"""Kiểm thử tự nhận diện người phát biểu bằng giọng tổng hợp."""
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from bienbanhop.diarization import OnlineDiarizer, voice_embedding
from bienbanhop.settings import Settings

SR = 16000


def synthetic_voice(f0, formants, seed=0, dur=2.0):
    """Giọng giả: chuỗi hài âm qua các formant, có nhịp âm tiết."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(SR * dur)) / SR
    freq = f0 * (1 + 0.04 * np.sin(2 * np.pi * 2.3 * t + seed))
    phase = 2 * np.pi * np.cumsum(freq) / SR
    x = np.zeros_like(t)
    for harmonic in range(1, 30):
        f = f0 * harmonic
        amp = sum(np.exp(-((f - fc) ** 2) / (2 * 180 ** 2))
                  for fc in formants) / harmonic
        x += amp * np.sin(harmonic * phase + rng.uniform(0, 0.3))
    envelope = 0.55 + 0.45 * np.sin(2 * np.pi * 3.1 * t + seed) ** 2
    x = x * envelope + rng.normal(0, 0.004, len(t))
    return (x / np.max(np.abs(x)) * 0.5).astype(np.float32)


VOICE_A = (110, [730, 1090, 2440])
VOICE_B = (210, [850, 1400, 2800])
VOICE_C = (150, [500, 1500, 2500])


class TestVoiceEmbedding(unittest.TestCase):
    def test_same_voice_more_similar_than_different(self):
        a1 = voice_embedding(synthetic_voice(*VOICE_A, seed=1))
        a2 = voice_embedding(synthetic_voice(118, [700, 1150, 2500], seed=2))
        b1 = voice_embedding(synthetic_voice(*VOICE_B, seed=3))
        self.assertIsNotNone(a1)
        self.assertGreater(float(a1 @ a2), 0.9)
        self.assertLess(float(a1 @ b1), 0.72)

    def test_short_or_quiet_returns_none(self):
        self.assertIsNone(voice_embedding(synthetic_voice(*VOICE_A, dur=0.3)))
        quiet = (synthetic_voice(*VOICE_A) * 0.01).astype(np.float32)
        self.assertIsNone(voice_embedding(quiet))


class TestOnlineDiarizer(unittest.TestCase):
    def test_same_voice_same_cluster_different_voice_new_cluster(self):
        diarizer = OnlineDiarizer()
        first = diarizer.identify(synthetic_voice(*VOICE_A, seed=1))
        again = diarizer.identify(synthetic_voice(118, [700, 1150, 2500], seed=2))
        other = diarizer.identify(synthetic_voice(*VOICE_B, seed=3))
        back = diarizer.identify(synthetic_voice(*VOICE_A, seed=7))
        self.assertEqual(first.label, "Người nói 1")
        self.assertEqual(again.label, "Người nói 1")
        self.assertEqual(other.label, "Người nói 2")
        self.assertEqual(back.label, "Người nói 1")
        self.assertNotEqual(first.color, other.color)
        self.assertEqual(first.color, back.color)

    def test_short_utterance_keeps_previous_speaker(self):
        diarizer = OnlineDiarizer()
        diarizer.identify(synthetic_voice(*VOICE_A, seed=1))
        diarizer.identify(synthetic_voice(*VOICE_B, seed=3))
        short = diarizer.identify(synthetic_voice(*VOICE_A, dur=0.3))
        self.assertEqual(short.label, "Người nói 2")
        self.assertFalse(short.reliable)

    def test_manual_name_wins_and_cluster_learns_it(self):
        diarizer = OnlineDiarizer()
        diarizer.identify(synthetic_voice(*VOICE_A, seed=1))
        named = diarizer.identify(
            synthetic_voice(*VOICE_A, seed=2), manual_name="Anh Bảo")
        self.assertEqual(named.label, "Anh Bảo")
        later = diarizer.identify(synthetic_voice(*VOICE_A, seed=8))
        self.assertEqual(later.label, "Anh Bảo")
        self.assertEqual(diarizer.color_for("Anh Bảo"), named.color)

    def test_speaker_cap(self):
        diarizer = OnlineDiarizer(max_speakers=2)
        diarizer.identify(synthetic_voice(*VOICE_A, seed=1))
        diarizer.identify(synthetic_voice(*VOICE_B, seed=3))
        third = diarizer.identify(synthetic_voice(*VOICE_C, seed=5))
        self.assertEqual(len(diarizer.speakers), 2)
        self.assertIn(third.label, ("Người nói 1", "Người nói 2"))

    def test_reset(self):
        diarizer = OnlineDiarizer()
        diarizer.identify(synthetic_voice(*VOICE_A, seed=1))
        diarizer.reset()
        self.assertEqual(diarizer.speakers, [])
        fresh = diarizer.identify(synthetic_voice(*VOICE_B, seed=3))
        self.assertEqual(fresh.label, "Người nói 1")


class TestSettingsDefault(unittest.TestCase):
    def test_auto_diarization_default_on(self):
        self.assertTrue(Settings().auto_diarization)


if __name__ == "__main__":
    unittest.main()
