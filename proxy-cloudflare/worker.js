// Máy chủ trung gian miễn phí cho Trợ lý biên bản họp.
//
// Hai nhóm dịch vụ dùng chung, khóa thật chỉ nằm ở secret phía máy chủ:
// 1. Gemini của Phòng (secret GEMINI_API_KEY): streaming chép lời
//    (/gemini/live), viết lại biên bản (/gemini/rewrite), danh sách mô
//    hình (/gemini/models). Người dùng app dùng mặc định mà không thấy
//    khóa; ai có khóa Gemini riêng thì app gọi thẳng Google bằng khóa
//    riêng, không qua máy chủ này.
// 2. Cloudflare Workers AI (binding AI): chép lời + viết lại dự phòng
//    qua /v1/audio/transcriptions và /v1/chat/completions.
//
// Mọi đường dẫn (trừ /health) đều phải có Authorization: Bearer
// <APP_TOKEN> như trước. Nhóm nhỏ 3-5 máy dùng chung được; quá 5 máy
// khác nhau trong cửa sổ 120 giây thì máy mới nhận HTTP 409
// shared_busy và app tự chuyển nguồn dự phòng. Bộ nhớ isolate là xấp
// xỉ, đủ cho nhóm nhỏ. Không ghi log khóa/nội dung họp.

const STT_MODEL = "@cf/openai/whisper-large-v3-turbo";
const CHAT_MODEL = "@cf/qwen/qwen3-30b-a3b-fp8";
const MAX_BODY_BYTES = 8 * 1024 * 1024;
const MAX_PROMPT_CHARS = 200000;
const BUSY_WINDOW_MS = 120 * 1000;
const MAX_SHARED_CLIENTS = 5;
const activeClients = new Map();

const GEMINI_API_ROOT =
  "https://generativelanguage.googleapis.com/v1beta";
const GEMINI_LIVE_URL =
  "https://generativelanguage.googleapis.com/ws/" +
  "google.ai.generativelanguage.v1beta.GenerativeService." +
  "BidiGenerateContent";
// Mô hình viết lại dự phòng khi không hỏi được danh sách mô hình.
const GEMINI_FALLBACK_MODELS = [
  "gemini-2.5-flash",
  "gemini-2.5-flash-lite",
];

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

function touchClient(clientId) {
  if (clientId) activeClients.set(clientId, Date.now());
}

function releaseClient(clientId) {
  if (clientId) activeClients.delete(clientId);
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

function geminiKey(env) {
  return String(env.GEMINI_API_KEY || "").trim();
}

// Xóa mọi dạng khóa khỏi thông báo lỗi trước khi trả về app.
function sanitize(text, env) {
  let out = String(text || "");
  const key = geminiKey(env);
  if (key) out = out.split(key).join("•••");
  out = out.replace(/AIza[\w-]{10,}/g, "AIza•••");
  out = out.replace(/([?&]key=)[^&\s]+/gi, "$1•••");
  return out.slice(0, 500);
}

async function googleError(response, env) {
  let message = "";
  try {
    const data = await response.clone().json();
    message = String(data?.error?.message || "");
  } catch {
    try {
      message = await response.text();
    } catch {
      message = "";
    }
  }
  return sanitize(message || `Google HTTP ${response.status}`, env);
}

function isUsableFlash(name) {
  const lowered = name.toLowerCase();
  if (!lowered.includes("flash")) return false;
  return !["pro", "image", "tts", "live", "embedding", "embed",
    "audio", "transcribe", "vision", "robotics", "computer-use",
    "deep-research"].some((part) => lowered.includes(part));
}

function flashRank(name) {
  const lowered = name.toLowerCase();
  const stable = lowered.includes("preview") || lowered.includes("-exp")
    ? 0 : 1;
  const notLite = lowered.includes("flash-lite") ? 0 : 1;
  let major = 0;
  let minor = 0;
  if (lowered.endsWith("-latest")) {
    major = 999;
  } else {
    const match = lowered.match(/gemini-(\d+)(?:\.(\d+))?/);
    if (match) {
      major = Number(match[1]);
      minor = Number(match[2] || 0);
    }
  }
  return [stable, notLite, major, minor];
}

function rankFlashModels(models) {
  const names = [];
  for (const entry of models || []) {
    const raw = typeof entry === "string"
      ? entry : String(entry?.name || entry?.id || "");
    const name = raw.trim().replace(/^models\//, "");
    if (!name || !isUsableFlash(name) || names.includes(name)) continue;
    const methods = entry?.supportedGenerationMethods;
    if (Array.isArray(methods) && methods.length
        && !methods.includes("generateContent")) continue;
    names.push(name);
  }
  const stable = names.filter((n) => flashRank(n)[0] === 1);
  const pool = stable.length ? stable : names;
  return pool.sort((a, b) => {
    const ra = flashRank(a);
    const rb = flashRank(b);
    for (let i = 0; i < ra.length; i += 1) {
      if (rb[i] !== ra[i]) return rb[i] - ra[i];
    }
    return a.localeCompare(b);
  });
}

async function fetchGeminiModels(env) {
  const response = await fetch(
    `${GEMINI_API_ROOT}/models?pageSize=1000`,
    { headers: { "x-goog-api-key": geminiKey(env) } });
  if (!response.ok) {
    const detail = await googleError(response, env);
    const err = new Error(detail);
    err.status = response.status;
    throw err;
  }
  const data = await response.json();
  // Chỉ trả trường app cần, không kèm bất kỳ thông tin khóa nào.
  return (data.models || []).map((m) => ({
    name: String(m.name || ""),
    supportedGenerationMethods:
      Array.isArray(m.supportedGenerationMethods)
        ? m.supportedGenerationMethods : [],
  }));
}

async function handleGeminiModels(env) {
  if (!geminiKey(env)) {
    return jsonError(503,
      "Máy chủ chưa có secret GEMINI_API_KEY. Người quản trị cần "
      + "thêm khóa Gemini vào Cloudflare (Settings > Variables and "
      + "Secrets) rồi Deploy.",
      "gemini_not_configured");
  }
  try {
    return json({ models: await fetchGeminiModels(env) });
  } catch (err) {
    return jsonError(err.status || 502,
      `Gemini: ${sanitize(err.message, env)}`, "gemini_error");
  }
}

async function handleGeminiRewrite(request, env) {
  if (!geminiKey(env)) {
    return jsonError(503,
      "Máy chủ chưa có secret GEMINI_API_KEY. Người quản trị cần "
      + "thêm khóa Gemini vào Cloudflare (Settings > Variables and "
      + "Secrets) rồi Deploy.",
      "gemini_not_configured");
  }
  const payload = await request.json().catch(() => null);
  const prompt = String(payload?.prompt || "");
  if (!prompt.trim()) {
    return jsonError(400, "Thiếu nội dung viết lại.", "bad_request");
  }
  if (prompt.length > MAX_PROMPT_CHARS) {
    return jsonError(413, "Nội dung viết lại quá dài.", "too_large");
  }
  let model = String(payload?.model || "auto").trim()
    .replace(/^models\//, "");
  if (model && model !== "auto"
      && !/^gemini-[a-z0-9.\-]+$/i.test(model)) {
    return jsonError(400, "Tên mô hình Gemini không hợp lệ.",
      "bad_model");
  }
  if (!model || model === "auto") {
    let ranked = [];
    try {
      ranked = rankFlashModels(await fetchGeminiModels(env));
    } catch {
      ranked = [];
    }
    model = ranked[0] || GEMINI_FALLBACK_MODELS[0];
  }
  let response;
  try {
    response = await fetch(
      `${GEMINI_API_ROOT}/models/${model}:generateContent`,
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "x-goog-api-key": geminiKey(env),
        },
        body: JSON.stringify({
          contents: [{ parts: [{ text: prompt }] }],
          generationConfig: { temperature: 0.2 },
        }),
      });
  } catch (err) {
    return jsonError(502,
      `Không kết nối được Gemini: ${sanitize(err.message, env)}`,
      "gemini_unreachable");
  }
  if (!response.ok) {
    const detail = await googleError(response, env);
    return jsonError(response.status, `Gemini: ${detail}`,
      response.status === 429 ? "quota_exhausted" : "gemini_error");
  }
  const data = await response.json().catch(() => null);
  const parts = data?.candidates?.[0]?.content?.parts || [];
  const text = parts.map((p) => String(p.text || "")).join("").trim();
  if (!text) {
    return jsonError(502, "Gemini không trả về nội dung.",
      "empty_response");
  }
  return json({ text, model });
}

// WebSocket proxy cho Gemini Live: app nối tới /gemini/live kèm mã
// truy cập chung; Worker mở WebSocket tới Google bằng khóa bí mật
// phía máy chủ rồi chuyển tiếp tin hai chiều nguyên trạng (setup,
// âm thanh, chữ tạm/chữ chốt). Khóa không bao giờ xuống app.
async function handleGeminiLive(request, env) {
  if ((request.headers.get("Upgrade") || "").toLowerCase()
      !== "websocket") {
    return jsonError(426,
      "Đường dẫn /gemini/live chỉ nhận kết nối WebSocket.",
      "upgrade_required");
  }
  if (!geminiKey(env)) {
    return jsonError(503,
      "Máy chủ chưa có secret GEMINI_API_KEY. Người quản trị cần "
      + "thêm khóa Gemini vào Cloudflare (Settings > Variables and "
      + "Secrets) rồi Deploy.",
      "gemini_not_configured");
  }
  const clientId = request.headers.get("X-Client-Id") || "";
  if (sharedBusy(clientId)) {
    return jsonError(409, "shared_busy", "shared_busy");
  }
  let upstream;
  try {
    const response = await fetch(
      `${GEMINI_LIVE_URL}?key=${encodeURIComponent(geminiKey(env))}`,
      { headers: { Upgrade: "websocket" } });
    upstream = response.webSocket;
    if (!upstream) {
      releaseClient(clientId);
      return jsonError(response.status || 502,
        "Gemini Live không chấp nhận kết nối streaming qua máy chủ "
        + "trung gian.", "live_upstream_failed");
    }
  } catch (err) {
    releaseClient(clientId);
    return jsonError(502,
      `Không kết nối được Gemini Live: ${sanitize(err.message, env)}`,
      "live_unreachable");
  }
  const pair = new WebSocketPair();
  const client = pair[0];
  const server = pair[1];
  upstream.accept();
  server.accept();

  let closed = false;
  const closeBoth = (code, reason) => {
    if (closed) return;
    closed = true;
    releaseClient(clientId);
    for (const socket of [server, upstream]) {
      try {
        socket.close(code || 1000, String(reason || "").slice(0, 100));
      } catch {
        // Socket đã đóng: bỏ qua.
      }
    }
  };
  server.addEventListener("message", (event) => {
    touchClient(clientId);
    try {
      upstream.send(event.data);
    } catch {
      closeBoth(1011, "upstream send failed");
    }
  });
  upstream.addEventListener("message", (event) => {
    touchClient(clientId);
    try {
      server.send(event.data);
    } catch {
      closeBoth(1011, "client send failed");
    }
  });
  server.addEventListener("close", (event) => {
    closeBoth(event.code, event.reason);
  });
  upstream.addEventListener("close", (event) => {
    closeBoth(event.code, event.reason);
  });
  server.addEventListener("error", () => closeBoth(1011, "client error"));
  upstream.addEventListener("error", () => {
    closeBoth(1011, "upstream error");
  });

  return new Response(null, { status: 101, webSocket: client });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") return json({ ok: true });

    if (!authorized(request, env)) {
      return jsonError(401, "Mã truy cập không đúng.",
        "unauthorized");
    }

    const isGeminiLive = url.pathname === "/gemini/live";
    const isGeminiModels =
      request.method === "POST" && url.pathname === "/gemini/models";
    const isGeminiRewrite =
      request.method === "POST" && url.pathname === "/gemini/rewrite";
    const isTranscribe =
      request.method === "POST"
      && url.pathname === "/v1/audio/transcriptions";
    const isChat =
      request.method === "POST"
      && url.pathname === "/v1/chat/completions";
    const isModels =
      request.method === "GET" && url.pathname === "/v1/models";
    if (!isGeminiLive && !isGeminiModels && !isGeminiRewrite
        && !isTranscribe && !isChat && !isModels) {
      return jsonError(404, "Đường dẫn không được phép.", "not_found");
    }
    if (isGeminiLive) return handleGeminiLive(request, env);
    if (Number(request.headers.get("Content-Length") || 0)
        > MAX_BODY_BYTES) {
      return jsonError(413, "Dữ liệu gửi lên quá lớn.", "too_large");
    }
    if (sharedBusy(request.headers.get("X-Client-Id") || "")) {
      return jsonError(409, "shared_busy", "shared_busy");
    }
    if (isGeminiModels) return handleGeminiModels(env);
    if (isGeminiRewrite) return handleGeminiRewrite(request, env);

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
