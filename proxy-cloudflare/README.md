# Máy chủ trung gian miễn phí (Cloudflare Worker)

Máy chủ này chỉ còn **Cloudflare Workers AI** (binding `AI`) làm
nguồn dự phòng ưu tiên 3: chép lời + viết lại qua
`/v1/audio/transcriptions` và `/v1/chat/completions`.

**Gemini không đi qua máy chủ này.** Mỗi người dùng khóa Gemini
riêng của mình, khóa chỉ lưu mã hóa trên máy của họ và app gọi
thẳng Google. Máy chủ không giữ khóa Gemini nào, không cần secret
khóa Gemini trên Cloudflare. Chưa nhập khóa Gemini riêng, app bỏ
qua Gemini và dùng Groq -> Cloudflare -> offline.

Thứ tự ưu tiên trong app: **Gemini (khóa riêng) -> Groq ->
Cloudflare -> offline**. Mọi đường dẫn (trừ `/health`) đều phải có
mã truy cập chung `APP_TOKEN` mà bản cài chính thức đã điền sẵn.
Nhóm 3-5 máy dùng chung được; quá 5 máy khác nhau trong 120 giây,
máy mới nhận `shared_busy` và app tự chuyển nguồn dự phòng.

## Cập nhật Worker (làm một lần)

1. Vào dash.cloudflare.com -> **Workers & Pages** -> Worker
   `tro-ly-bien-ban-hop` -> **Edit code**.
2. Xóa toàn bộ code cũ, dán toàn bộ nội dung `worker.js` trong thư
   mục này, bấm **Deploy** (không bấm Save version).
3. Giữ nguyên secret `APP_TOKEN` cũ và binding `AI` cũ
   (Settings -> Bindings). Không cần thêm secret nào khác; nếu
   trước đây đã tạo secret khóa Gemini trên Cloudflare thì xóa đi
   cho gọn, máy chủ không dùng nữa.
4. Mở app -> Cài đặt mục 1 -> **Kiểm tra kết nối online**: có khóa
   Gemini riêng thì báo "Kết nối Gemini (khóa riêng) thành công",
   chưa có khóa thì kiểm tra Groq/Cloudflare.

## Đổi mã

- Đổi mã truy cập chung: sửa secret `APP_TOKEN` trên Cloudflare và
  secret `SHARED_APP_TOKEN` trên GitHub rồi phát hành bản app mới.
- Khóa Gemini của từng người nằm trên máy của họ, đổi trong Cài
  đặt mục 1 của app, không liên quan máy chủ này.

## Giới hạn miễn phí

Cloudflare Workers Free cho 100.000 yêu cầu/ngày. Giới hạn thật nằm
ở hạn mức Workers AI miễn phí dùng chung cho tất cả người dùng cộng
lại. Việc nhận biết số máy đang dùng lưu trong bộ nhớ từng isolate
của Cloudflare nên là xấp xỉ, đủ cho nhóm nhỏ.

## Độ trễ (bản tối ưu 12/2026)

- App gửi âm thanh raw Opus 24 kbps (câu 8 giây khoảng 24 KB thay
  vì WAV khoảng 256 KB), đã cắt lặng đầu/cuối; không mã hóa được
  Opus thì tự gửi WAV. Worker cũ chưa dán bản mới vẫn nhận
  multipart/WAV, app tự lùi đường cũ ngay trong câu.
- Worker gọi mô hình với `beam_size: 1`, `vad_filter: false` (app
  đã cắt câu/cắt lặng). Đây là hai thay đổi giảm thời gian mô hình
  xử lý rõ nhất mà vẫn giữ mô hình turbo cho tiếng Việt.
- Không ghim Worker vào một region cố định và không cần bật Smart
  Placement: Worker mặc định chạy gần người dùng, binding AI tự
  định tuyến tới GPU; ghim region xa chỉ cộng thêm độ trễ mạng.
- Header phản hồi `X-AI-Ms` (thời gian mô hình) và `X-Worker-Ms`
  (toàn bộ Worker) giúp biết chậm nằm ở mô hình hay mạng.
