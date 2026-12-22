// Máy chủ trung gian miễn phí cho Trợ lý biên bản họp (Cloudflare Workers AI).
//
// Chép lời + viết lại chạy bằng Workers AI miễn phí (10.000 neurons/ngày)
// qua binding AI, không cần khóa Groq nữa. App chỉ biết địa chỉ máy chủ
// + mã truy cập chung (secret APP_TOKEN).
//
// API dùng chung chỉ phục vụ 1 máy tại một thời điểm; máy khác gọi trong
// 120 giây sẽ nhận HTTP 409 shared_busy và app hiện khung đăng ký khóa
// cá nhân. Bộ nhớ isolate là xấp xỉ, đủ cho nhóm nhỏ.

const STT_MODEL = "@cf/openai/whisper-large-v3-turbo";
const CHAT_MODEL = "@cf/qwen/qwen3-30b-a3b-fp8";
const MAX_BODY_BYTES = 8 * 1024 * 1024;
const BUSY_WINDOW_MS = 120 * 1000;
const activeClients = new Map();

function sharedBusy(clientId, now = Date.now()) {
  for (const [id, lastSeen] of activeClients) {
    if (now - lastSeen > BUSY_WINDOW_MS) activeClients.delete(id);
  }
  if (!clientId) return false;
  for (const id of activeClients.keys()) {
    if (id !== clientId) return true;
  }
  activeClients.set(clientId, now);
  return false;
}

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function jsonError(status, message) {
  return json({ error: { message } }, status);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") return json({ ok: true });

    const auth = request.headers.get("Authorization") || "";
    if (!env.APP_TOKEN || auth !== `Bearer ${String(env.APP_TOKEN).trim()}`) {
      return jsonError(401, "Mã truy cập không đúng.");
    }
    if (!env.AI) {
      return jsonError(500, "Máy chủ chưa gắn binding AI (Workers AI).");
    }

    const isTranscribe =
      request.method === "POST" && url.pathname === "/v1/audio/transcriptions";
    const isChat =
      request.method === "POST" && url.pathname === "/v1/chat/completions";
    const isModels =
      request.method === "GET" && url.pathname === "/v1/models";
    if (!isTranscribe && !isChat && !isModels) {
      return jsonError(404, "Đường dẫn không được phép.");
    }
    if (isModels) {
      return json({ data: [
        { id: "whisper-large-v3-turbo" },
        { id: "whisper-large-v3" },
        { id: "qwen/qwen3.8-27b" },
      ]});
    }
    if (sharedBusy(request.headers.get("X-Client-Id") || "")) {
      return jsonError(409, "shared_busy");
    }
    if (Number(request.headers.get("Content-Length") || 0) > MAX_BODY_BYTES) {
      return jsonError(413, "Dữ liệu gửi lên quá lớn.");
    }

    try {
      if (isTranscribe) {
        const form = await request.formData();
        const file = form.get("file");
        if (!file || typeof file.arrayBuffer !== "function") {
          return jsonError(400, "Thiếu file âm thanh.");
        }
        const bytes = new Uint8Array(await file.arrayBuffer());
        // whisper-large-v3-turbo yêu cầu audio là chuỗi base64
        // (khác @cf/openai/whisper cũ nhận mảng byte). Gửi mảng byte
        // gây lỗi Workers AI 5006 "required properties".
        let binary = "";
        const CHUNK = 0x8000;
        for (let i = 0; i < bytes.length; i += CHUNK) {
          binary += String.fromCharCode(...bytes.subarray(i, i + CHUNK));
        }
        const result = await env.AI.run(STT_MODEL, {
          audio: btoa(binary),
          task: "transcribe",
          language: "vi",
          vad_filter: true,
        });
        const segments = (result.segments || []).map((s) => ({
          start: s.start ?? 0,
          end: s.end ?? s.start ?? 0,
          text: s.text || "",
        }));
        return json({
          text: result.text || segments.map((s) => s.text).join(" "),
          segments,
          language: "vi",
        });
      }

      const payload = await request.json().catch(() => null);
      if (!payload || !Array.isArray(payload.messages)) {
        return jsonError(400, "Thiếu nội dung viết lại.");
      }
      const messages = payload.messages
        .filter((m) => m && typeof m.content === "string" && m.content.trim())
        .map((m) => ({
          role: ["system", "user", "assistant"].includes(m.role)
            ? m.role : "user",
          content: m.content,
        }));
      if (!messages.length) {
        return jsonError(400, "Thiếu nội dung viết lại.");
      }
      const result = await env.AI.run(CHAT_MODEL, {
        messages,
        max_tokens: Math.min(Number(payload.max_tokens || 2000), 2000),
        temperature: 0.2,
      });
      const content = result.response || result.choices?.[0]?.message?.content || "";
      return json({ choices: [{ message: { role: "assistant", content } }] });
    } catch (err) {
      const message = String(err && err.message || err);
      const status = /neuron|quota|limit|capacity/i.test(message) ? 429 : 500;
      return jsonError(status, `Workers AI: ${message}`);
    }
  },
};
