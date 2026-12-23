"""Tối ưu độ trễ Cloudflare: cắt lặng, raw body, pool, timeout sớm."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error

import numpy as np

from bienbanhop import online_ai
from bienbanhop.transcriber import ONLINE_CONCURRENCY, online_timeout_for

ROOT = os.path.join(os.path.dirname(__file__), "..")


class FakeResponse(io.BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())
        self.headers = {}


class TrimSilenceTest(unittest.TestCase):
    def test_trims_vad_padding_and_reports_offset(self):
        audio = np.zeros(16000 * 5, dtype=np.float32)
        audio[16000:16000 * 4] = 0.4  # nói từ giây 1 đến giây 4
        trimmed, offset = online_ai.trim_silence(audio)
        self.assertAlmostEqual(offset, 0.85, delta=0.05)
        self.assertLess(len(trimmed) / 16000, 3.45)
        self.assertGreater(len(trimmed) / 16000, 3.1)

    def test_short_or_all_speech_unchanged(self):
        audio = np.full(16000 * 3, 0.4, dtype=np.float32)
        trimmed, offset = online_ai.trim_silence(audio)
        self.assertEqual(offset, 0.0)
        self.assertEqual(len(trimmed), len(audio))


class TimeoutBudgetTest(unittest.TestCase):
    def test_cloudflare_slow_falls_back_early(self):
        # Câu 8 giây còn nguồn dự phòng: chờ tối đa 8 giây, không 12.
        self.assertLessEqual(
            online_timeout_for("cloudflare", 8, True), 8.0)
        self.assertLess(
            online_timeout_for("cloudflare", 3, True), 6.5)
        # Nguồn cuối được chờ lâu hơn trước khi về offline.
        self.assertGreater(
            online_timeout_for("cloudflare", 12, False),
            online_timeout_for("cloudflare", 12, True))
        self.assertEqual(ONLINE_CONCURRENCY, 3)


class RawCloudflareTest(unittest.TestCase):
    def setUp(self):
        online_ai._RAW_UNSUPPORTED.clear()
        online_ai._OPUS_UNSUPPORTED.clear()
        self._opus = online_ai.opus_bytes
        online_ai.opus_bytes = lambda audio: b"OggS" + b"x" * 500

    def tearDown(self):
        online_ai.opus_bytes = self._opus
        online_ai._RAW_UNSUPPORTED.clear()
        online_ai._OPUS_UNSUPPORTED.clear()

    def test_cloudflare_sends_raw_opus_with_prompt_header(self):
        seen = {}

        def opener(request, timeout=None):
            seen["type"] = request.get_header("Content-type")
            seen["prompt"] = request.get_header("X-initial-prompt-b64")
            seen["body"] = request.data
            return FakeResponse({"text": "tổng đàn tăng", "segments": []})

        audio = np.full(16000 * 4, 0.4, dtype=np.float32)
        segments = online_ai.transcribe_groq(
            audio, "token", prompt="ngữ cảnh trước", opener=opener,
            base_url="https://proxy.example/v1", source="cloudflare")
        self.assertEqual(seen["type"], "audio/ogg")
        self.assertTrue(seen["body"].startswith(b"OggS"))
        self.assertTrue(seen["prompt"])
        self.assertEqual(segments[0]["text"], "tổng đàn tăng")

    def test_old_worker_falls_back_to_multipart_wav_once(self):
        calls = []

        def opener(request, timeout=None):
            calls.append(request.get_header("Content-type"))
            if len(calls) == 1:
                raise urllib.error.HTTPError(
                    request.full_url, 400, "Bad Request", None,
                    io.BytesIO(b'{"error":{"message":"bad form"}}'))
            return FakeResponse({"text": "xong", "segments": []})

        audio = np.full(16000 * 4, 0.4, dtype=np.float32)
        segments = online_ai.transcribe_groq(
            audio, "token", opener=opener,
            base_url="https://old.example/v1", source="cloudflare")
        self.assertEqual(segments[0]["text"], "xong")
        self.assertEqual(calls[0], "audio/ogg")
        self.assertIn("multipart/form-data", calls[1])
        self.assertIn("https://old.example/v1",
                      online_ai._RAW_UNSUPPORTED)


class ConnectionPoolTest(unittest.TestCase):
    def test_keep_alive_reuses_one_connection(self):
        import http.client
        import urllib.request

        created = []

        class FakeConn:
            def __init__(self, host, port, timeout=None, context=None):
                created.append(self)
                self.sock = None
                self.timeout = timeout

            def request(self, method, path, body=None, headers=None):
                self.path = path

            def getresponse(self):
                class Resp:
                    status = 200
                    reason = "OK"
                    will_close = False
                    headers = {}

                    def read(self):
                        return b'{"ok":true}'
                return Resp()

            def close(self):
                pass

        original = http.client.HTTPSConnection
        http.client.HTTPSConnection = FakeConn
        online_ai._CONNECTION_POOL.clear()
        try:
            for _ in range(3):
                req = urllib.request.Request(
                    "https://proxy.example/v1/models", method="GET")
                with online_ai._urlopen(req, timeout=5) as resp:
                    self.assertEqual(json.loads(resp.read()), {"ok": True})
        finally:
            http.client.HTTPSConnection = original
            online_ai._CONNECTION_POOL.clear()
        self.assertEqual(len(created), 1)  # 3 yêu cầu, 1 bắt tay TLS


@unittest.skipUnless(shutil.which("node"), "cần node để mô phỏng Worker")
class WorkerSimulationTest(unittest.TestCase):
    def test_worker_raw_and_multipart_beam1(self):
        script = r"""
import worker from "./worker.mjs";
let captured = null;
const env = {
  APP_TOKEN: "tok",
  AI: { run: async (model, input) => {
    captured = { model, input };
    return { text: "tổng đàn", segments: [{start:0,end:1,text:"tổng đàn"}] };
  }},
};
const headers = { Authorization: "Bearer tok", "X-Client-Id": "may-1" };
// Raw Opus body + prompt header (app mới)
let res = await worker.fetch(new Request(
  "https://x/v1/audio/transcriptions", {
    method: "POST",
    headers: { ...headers, "Content-Type": "audio/ogg",
      "X-Initial-Prompt-B64": Buffer.from("ngữ cảnh").toString("base64") },
    body: new Uint8Array([79,103,103,83,1,2,3]),
  }), env);
let body = await res.json();
if (res.status !== 200 || body.text !== "tổng đàn") throw new Error("raw fail");
if (captured.input.beam_size !== 1) throw new Error("beam");
if (captured.input.vad_filter !== false) throw new Error("vad");
if (captured.input.initial_prompt !== "ngữ cảnh") throw new Error("prompt");
if (!res.headers.get("X-AI-Ms")) throw new Error("timing header");
// Multipart (app cũ) vẫn chạy
const form = new FormData();
form.append("file", new Blob([new Uint8Array([82,73,70,70])],
  { type: "audio/wav" }), "doan-hop.wav");
form.append("prompt", "câu trước");
res = await worker.fetch(new Request(
  "https://x/v1/audio/transcriptions",
  { method: "POST", headers, body: form }), env);
body = await res.json();
if (res.status !== 200 || captured.input.initial_prompt !== "câu trước")
  throw new Error("multipart fail");
console.log("WORKER_SIM_OK");
"""
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(os.path.join(ROOT, "proxy-cloudflare", "worker.js"),
                        os.path.join(tmp, "worker.mjs"))
            with open(os.path.join(tmp, "sim.mjs"), "w",
                      encoding="utf-8") as handle:
                handle.write(script)
            out = subprocess.run(
                ["node", "sim.mjs"], cwd=tmp, capture_output=True,
                text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("WORKER_SIM_OK", out.stdout)


if __name__ == "__main__":
    unittest.main()
