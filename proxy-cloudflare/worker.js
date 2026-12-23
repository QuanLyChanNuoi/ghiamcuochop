// Máy chủ trung gian miễn phí cho Trợ lý biên bản họp.
//
// Chỉ còn Cloudflare Workers AI (binding AI) làm nguồn dự phòng
// ưu tiên 3: chép lời + viết lại qua /v1/audio/transcriptions và
// /v1/chat/completions. Gemini KHÔNG đi qua máy chủ này nữa: mỗi
// người dùng khóa Gemini riêng lưu trên máy của họ, app gọi thẳng
// Google; máy chủ không giữ khóa Gemini nào.
//
// Mọi đường dẫn (trừ /health) đều phải có Authorization: Bearer
// <APP_TOKEN> như trước. Nhóm nhỏ 3-5 máy dùng chung được; quá 5 máy
// khác nhau trong cửa sổ 120 giây thì máy mới nhận HTTP 409
// shared_busy và app tự chuyển nguồn dự phòng. Bộ nhớ isolate là xấp
// xỉ, đủ cho nhóm nhỏ. Không ghi log khóa/nội dung họp.

const STT_MODEL = "@cf/openai/whisper-large-v3-turbo";
const CHAT_MODEL = "@cf/qwen/qwen3-30b-a3b-fp8";
const MAX_BODY_BYTES = 8 * 1024 * 1024;
const BUSY_WINDOW_MS = 120 * 1000;
const MAX_SHARED_CLIENTS = 5;
const activeClients = new Map();


function pruneClients(now = Date.now()) {
  for (const [id, lastSeen] of activeClients) {
    if (now - lastSeen > BUSY_WINDOW_MS) activeClients.delete(id);
  }
}

// true nếu đã đủ 5 máy khác đang dùng; máy đã có mặt luôn được tiếp.
function sharedBusy(clientId, now = Date.now()) {
  pruneClients(now);
  if (!clientId) return false;
  if (!activeClients.has(clientId)
      && activeClients.size >= MAX_SHARED_CLIENTS) {
    return true;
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

function jsonError(status, message, code = "") {
  const error = { message };
  if (code) error.code = code;
  return json({ error }, status);
}

function authorized(request, env) {
  const auth = request.headers.get("Authorization") || "";
  return Boolean(env.APP_TOKEN)
    && auth === `Bearer ${String(env.APP_TOKEN).trim()}`;
}

// Xóa mọi dạng khóa khỏi thông báo lỗi trước khi trả về app.
function sanitize(text, env) {
  let out = String(text || "");
  out = out.replace(/AIza[\w-]{10,}/g, "AIza•••");
  out = out.replace(/([?&]key=)[^&\s]+/gi, "$1•••");
  return out.slice(0, 500);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") return json({ ok: true });

    if (!authorized(request, env)) {
      return jsonError(401, "Mã truy cập không đúng.",
        "unauthorized");
    }

    const isTranscribe =
      request.method === "POST"
      && url.pathname === "/v1/audio/transcriptions";
    const isChat =
      request.method === "POST"
      && url.pathname === "/v1/chat/completions";
    const isModels =
      request.method === "GET" && url.pathname === "/v1/models";
    if (!isTranscribe && !isChat && !isModels) {
      return jsonError(404, "Đường dẫn không được phép.", "not_found");
    }
    if (Number(request.headers.get("Content-Length") || 0)
        > MAX_BODY_BYTES) {
      return jsonError(413, "Dữ liệu gửi lên quá lớn.", "too_large");
    }
    if (sharedBusy(request.headers.get("X-Client-Id") || "")) {
      return jsonError(409, "shared_busy", "shared_busy");
    }
    if (!env.AI) {
      return jsonError(500,
        "Máy chủ chưa gắn binding AI (Workers AI).", "no_ai_binding");
    }
    if (isModels) {
      return json({ data: [
        { id: "whisper-large-v3-turbo" },
        { id: "whisper-large-v3" },
        { id: "qwen/qwen3.8-27b" },
      ]});
    }

    try {
      if (isTranscribe) {
        const form = await request.formData();
        const file = form.get("file");
        if (!file || typeof file.arrayBuffer !== "function") {
          return jsonError(400, "Thiếu file âm thanh.", "bad_request");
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
        return jsonError(400, "Thiếu nội dung viết lại.",
          "bad_request");
      }
      const messages = payload.messages
        .filter((m) => m && typeof m.content === "string"
          && m.content.trim())
        .map((m) => ({
          role: ["system", "user", "assistant"].includes(m.role)
            ? m.role : "user",
          content: m.content,
        }));
      if (!messages.length) {
        return jsonError(400, "Thiếu nội dung viết lại.",
          "bad_request");
      }
      const result = await env.AI.run(CHAT_MODEL, {
        messages,
        max_tokens: Math.min(Number(payload.max_tokens || 2000), 2000),
        temperature: 0.2,
      });
      const content = result.response
        || result.choices?.[0]?.message?.content || "";
      return json({
        choices: [{ message: { role: "assistant", content } }],
      });
    } catch (err) {
      const message = sanitize(err && err.message || err, env);
      const status = /neuron|quota|limit|capacity/i.test(message)
        ? 429 : 500;
      return jsonError(status, `Workers AI: ${message}`,
        status === 429 ? "quota_exhausted" : "workers_ai_error");
    }
  },
};
