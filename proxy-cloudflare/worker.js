// Máy chủ trung gian miễn phí cho Trợ lý biên bản họp (Cloudflare Workers).
//
// Khóa Groq nằm bí mật trên máy chủ (secret GROQ_API_KEY), app của mọi
// người chỉ biết địa chỉ máy chủ + mã truy cập chung (secret APP_TOKEN).
// Đổi khóa Groq: sửa secret trên Cloudflare là mọi người được cập nhật
// ngay, không cần cài lại app và không ai thấy khóa.
//
// Chỉ cho phép đúng 2 việc của app (chép lời + viết lại) với đúng các mô
// hình miễn phí, để mã truy cập chung bị lộ cũng không dùng chùa được
// việc khác.

const GROQ_BASE = "https://api.groq.com/openai/v1";
const ALLOWED_STT_MODELS = new Set(["whisper-large-v3-turbo", "whisper-large-v3"]);
const ALLOWED_CHAT_MODELS = new Set([
  "qwen/qwen3.8-27b",
  "openai/gpt-oss-120b",
  "openai/gpt-oss-20b",
]);
const MAX_BODY_BYTES = 8 * 1024 * 1024; // đoạn 45 giây WAV khoảng 1,5 MB
const MAX_CHAT_TOKENS = 2000;

// API dùng chung chỉ phục vụ 1 máy tại một thời điểm (nhóm 3-5 người
// dùng chung khóa của chủ máy chủ, nhưng không dùng đồng thời để khỏi
// tranh hạn mức). App gửi header X-Client-Id (mã ổn định của từng máy);
// máy khác gọi trong vòng 120 giây sau lần gọi gần nhất của máy đang
// dùng sẽ nhận HTTP 409 {error:{message:"shared_busy"}} và app hiện
// khung đăng ký khóa Groq cá nhân miễn phí cho người đó.
// Lưu ý: bộ nhớ này nằm trong từng isolate của Cloudflare nên chỉ là
// xấp xỉ (hai isolate khác nhau có thể không thấy nhau); đủ dùng cho
// nhóm nhỏ, không phải khóa cứng tuyệt đối.
const BUSY_WINDOW_MS = 120 * 1000;
const activeClients = new Map(); // clientId -> lastSeen (ms)

function sharedBusy(clientId, now = Date.now()) {
  for (const [id, lastSeen] of activeClients) {
    if (now - lastSeen > BUSY_WINDOW_MS) activeClients.delete(id);
  }
  if (!clientId) return false; // app cũ không gửi mã: cho qua như trước
  for (const id of activeClients.keys()) {
    if (id !== clientId) return true;
  }
  activeClients.set(clientId, now);
  return false;
}

function jsonError(status, message) {
  return new Response(JSON.stringify({ error: { message } }), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return new Response(JSON.stringify({ ok: true }), {
        headers: { "Content-Type": "application/json" },
      });
    }

    // Kiểm tra mã truy cập chung của app.
    const auth = request.headers.get("Authorization") || "";
    if (!env.APP_TOKEN || auth !== `Bearer ${String(env.APP_TOKEN).trim()}`) {
      return jsonError(401, "Mã truy cập không đúng.");
    }
    if (!env.GROQ_API_KEY) {
      return jsonError(500, "Máy chủ chưa cấu hình GROQ_API_KEY.");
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

    // /health và /v1/models không tính là "đang dùng" (chỉ kiểm tra).
    if (isTranscribe || isChat) {
      const clientId = request.headers.get("X-Client-Id") || "";
      if (sharedBusy(clientId)) {
        return jsonError(409, "shared_busy");
      }
    }

    const contentLength = Number(request.headers.get("Content-Length") || 0);
    if (contentLength > MAX_BODY_BYTES) {
      return jsonError(413, "Dữ liệu gửi lên quá lớn.");
    }

    let body = null;
    const headers = { Authorization: `Bearer ${String(env.GROQ_API_KEY).trim()}` };

    if (isTranscribe) {
      // Đọc form để kiểm tra mô hình, rồi chuyển tiếp nguyên trạng.
      const form = await request.formData();
      const model = String(form.get("model") || "");
      if (!ALLOWED_STT_MODELS.has(model)) {
        return jsonError(400, `Mô hình chép lời không được phép: ${model}`);
      }
      form.set("language", "vi");
      body = form;
    } else if (isChat) {
      const payload = await request.json().catch(() => null);
      if (!payload || !ALLOWED_CHAT_MODELS.has(String(payload.model || ""))) {
        return jsonError(400, "Mô hình viết lại không được phép.");
      }
      payload.max_tokens = Math.min(
        Number(payload.max_tokens || MAX_CHAT_TOKENS), MAX_CHAT_TOKENS);
      payload.temperature = 0.2;
      delete payload.stream;
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(payload);
    }

    const upstreamPath = url.pathname.replace(/^\/v1/, "");
    const upstream = await fetch(`${GROQ_BASE}${upstreamPath}`, {
      method: request.method,
      headers,
      body: request.method === "GET" ? undefined : body,
    });

    // Trả nguyên kết quả Groq (kể cả lỗi 429 hết hạn mức miễn phí để app
    // tự chuyển về offline).
    return new Response(upstream.body, {
      status: upstream.status,
      headers: {
        "Content-Type":
          upstream.headers.get("Content-Type") || "application/json",
      },
    });
  },
};
