// Máy chủ trung gian miễn phí cho Trợ lý biên bản họp.
//
// Chỉ còn Cloudflare Workers AI (binding AI) làm nguồn dự phòng
// ưu tiên 3: chép lời + viết lại qua /v1/audio/transcriptions và
// /v1/chat/completions. Gemini KHÔNG đi qua máy chủ này nữa: mỗi
// người dùng khóa Gemini riêng lưu trên máy của họ, app gọi thẳng
// Google; máy chủ không giữ khóa Gemini nào.
//
// Tối ưu độ trễ chép lời (12/2026, Nguyễn báo Cloudflare chạy chậm):
// - App mới gửi thẳng thân âm thanh raw (Opus/WAV) thay vì
//   multipart/form-data: Worker khỏi phân tích form, đọc thẳng
//   arrayBuffer. App cũ gửi multipart vẫn chạy như trước.
// - beam_size: 1 thay vì mặc định 5 của mô hình (beam 5 là nguyên
//   nhân chậm lớn nhất; chép realtime ưu tiên nhanh, lượt chép lại
//   cuối buổi trên máy mới là bản chính xác nhất).
// - vad_filter: false vì app đã cắt câu bằng VAD + cắt lặng hai đầu;
//   chạy VAD lần nữa trên Cloudflare chỉ cộng thêm thời gian tiền
//   xử lý mà không thêm chữ.
// - initial_prompt lấy từ header X-Initial-Prompt-B64 (app mới) hoặc
//   trường prompt (multipart cũ) để giữ ngữ cảnh câu trước.
// - Base64 theo khúc 8 KB gom mảng rồi join một lần (đo cục bộ
//   nhanh hơn nối chuỗi += khoảng 1,5-2 lần ở câu dài).
// - Header X-AI-Ms / X-Worker-Ms báo thời gian mô hình và toàn bộ
//   Worker xử lý để chẩn đoán chậm nằm ở đâu; không chứa nội dung.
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

function json(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json",
      // Kết quả chép lời/biên bản không bao giờ được cache dùng lại.
      "Cache-Control": "no-store",
      ...extraHeaders,
    },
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

// whisper-large-v3-turbo yêu cầu audio là chuỗi base64 (khác
// @cf/openai/whisper cũ nhận mảng byte; gửi mảng byte gây lỗi
// Workers AI 5006 "required properties"). Khúc 8 KB + join một lần.
function bytesToBase64(bytes) {
  const parts = [];
  const CHUNK = 8192;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    parts.push(String.fromCharCode(...bytes.subarray(i, i + CHUNK)));
  }
  return btoa(parts.join(""));
}

function promptFromHeader(request) {
  const encoded = request.headers.get("X-Initial-Prompt-B64") || "";
  if (!encoded) return "";
  try {
    const binary = atob(encoded);
    const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
    return new TextDecoder().decode(bytes).slice(-400);
  } catch {
    return "";
  }
}

export default {
  async fetch(request, env) {
    const startedAt = Date.now();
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
    const isErrorLog =
      request.method === "POST" && url.pathname === "/v1/error-log";
    if (isErrorLog) {
      // Log lỗi ẩn danh từ app: chỉ ghi vào D1 nếu đã gắn binding
      // LOG_DB, chưa gắn thì ghi Workers Logs. Không chứa nội dung họp.
      let body = {};
      try { body = await request.json(); } catch {}
      const row = {
        version: String(body.version || "").slice(0, 32),
        os: String(body.os || "").slice(0, 64),
        error: String(body.error || "").slice(0, 1000),
        trace: String(body.trace || "").slice(0, 2000),
        digest: String(body.digest || "").slice(0, 32),
      };
      console.log("error-log", JSON.stringify(row));
      if (env.LOG_DB) {
        try {
          await env.LOG_DB.prepare(
            "CREATE TABLE IF NOT EXISTS error_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT DEFAULT CURRENT_TIMESTAMP, version TEXT, os TEXT, error TEXT, trace TEXT, digest TEXT)"
          ).run();
          await env.LOG_DB.prepare(
            "INSERT INTO error_logs (version, os, error, trace, digest) VALUES (?1, ?2, ?3, ?4, ?5)"
          ).bind(row.version, row.os, row.error, row.trace, row.digest).run();
          await env.LOG_DB.prepare(
            "DELETE FROM error_logs WHERE ts < datetime('now', '-30 days')"
          ).run();
        } catch (e) { console.log("error-log d1 fail", String(e)); }
      }
      return json({ ok: true });
    }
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
        const contentType =
          (request.headers.get("Content-Type") || "").toLowerCase();
        let bytes;
        let prompt = "";
        if (contentType.startsWith("multipart/form-data")) {
          // App cũ: form có trường file + prompt.
          const form = await request.formData();
          const file = form.get("file");
          if (!file || typeof file.arrayBuffer !== "function") {
            return jsonError(400, "Thiếu file âm thanh.",
              "bad_request");
          }
          bytes = new Uint8Array(await file.arrayBuffer());
          prompt = String(form.get("prompt") || "").slice(-400);
        } else {
          // App mới: thân yêu cầu là chính file âm thanh (Opus/WAV).
          bytes = new Uint8Array(await request.arrayBuffer());
          prompt = promptFromHeader(request);
        }
        if (!bytes.length) {
          return jsonError(400, "Thiếu file âm thanh.", "bad_request");
        }
        const input = {
          audio: bytesToBase64(bytes),
          task: "transcribe",
          language: "vi",
          // App đã VAD + cắt lặng; beam 1 cho realtime nhanh.
          vad_filter: false,
          beam_size: 1,
          condition_on_previous_text: false,
        };
        if (prompt) input.initial_prompt = prompt;
        const aiStartedAt = Date.now();
        const result = await env.AI.run(STT_MODEL, input);
        const aiMs = Date.now() - aiStartedAt;
        const segments = (result.segments || []).map((s) => ({
          start: s.start ?? 0,
          end: s.end ?? s.start ?? 0,
          text: s.text || "",
        }));
        return json({
          text: result.text || segments.map((s) => s.text).join(" "),
          segments,
          language: "vi",
        }, 200, {
          "X-AI-Ms": String(aiMs),
          "X-Worker-Ms": String(Date.now() - startedAt),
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
      const aiStartedAt = Date.now();
      const result = await env.AI.run(CHAT_MODEL, {
        messages,
        max_tokens: Math.min(Number(payload.max_tokens || 2000), 2000),
        temperature: 0.2,
      });
      const content = result.response
        || result.choices?.[0]?.message?.content || "";
      return json({
        choices: [{ message: { role: "assistant", content } }],
      }, 200, {
        "X-AI-Ms": String(Date.now() - aiStartedAt),
        "X-Worker-Ms": String(Date.now() - startedAt),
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
