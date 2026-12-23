# Máy chủ trung gian miễn phí (Cloudflare Worker)

Khóa thật chỉ nằm bí mật trên máy chủ, người dùng app không thấy khóa:

- **Gemini dùng chung của Phòng** (secret `GEMINI_API_KEY`): ưu tiên 1.
  App chưa nhập khóa Gemini riêng thì tự dùng Gemini của Phòng qua
  máy chủ này cho cả streaming chép lời (`/gemini/live`), viết lại
  biên bản (`/gemini/rewrite`) và danh sách mô hình
  (`/gemini/models`). Ai có khóa Gemini riêng, nhập vào Cài đặt của
  app là khóa riêng được ưu tiên và gọi thẳng Google.
- **Cloudflare Workers AI** (binding `AI`): ưu tiên 3, chép lời +
  viết lại dự phòng qua `/v1/audio/transcriptions` và
  `/v1/chat/completions`.

Thứ tự ưu tiên trong app: **Gemini -> Groq -> Cloudflare -> offline**.
Mọi đường dẫn (trừ `/health`) đều phải có mã truy cập chung
`APP_TOKEN` mà bản cài chính thức đã điền sẵn. Nhóm 3-5 máy dùng
chung được; quá 5 máy khác nhau trong 120 giây, máy mới nhận
`shared_busy` và app tự chuyển nguồn dự phòng.

## Cập nhật Worker + thêm khóa Gemini (làm một lần)

1. Vào dash.cloudflare.com -> **Workers & Pages** -> Worker
   `tro-ly-bien-ban-hop` -> **Edit code**.
2. Xóa toàn bộ code cũ, dán toàn bộ nội dung `worker.js` trong thư
   mục này, bấm **Deploy** (không bấm Save version).
3. Vào **Settings -> Variables and Secrets -> Add**:
   - Tên: `GEMINI_API_KEY`
   - Giá trị: khóa Gemini của Phòng (tạo tại
     aistudio.google.com/apikey). Chỉ dán tại đây, **không gửi khóa
     qua chat, không ghi vào code/GitHub**.
   - Chọn loại **Secret** (mã hóa), bấm **Deploy** để áp dụng.
     Khi sửa secret nhớ bấm **Deploy/Promote**, không bấm
     Save version.
4. Giữ nguyên secret `APP_TOKEN` cũ và binding `AI` cũ
   (Settings -> Bindings). Không cần sửa địa chỉ/mã trong app.
5. Mở app -> Cài đặt mục 1 -> **Kiểm tra kết nối online**: phải báo
   "Kết nối Gemini (dùng chung) thành công". Ghi thử: huy hiệu hiện
   "Gemini (dùng chung) streaming", chữ hiện dần khi đang nói.

Nếu báo máy chủ chưa có secret `GEMINI_API_KEY`, kiểm tra lại bước 3
(đúng tên secret, đã bấm Deploy). Hết hạn mức Gemini dùng chung, app
tự chuyển Groq -> Cloudflare -> offline, không phát sinh phí.

## Đổi khóa / đổi mã

- Đổi khóa Gemini: sửa secret `GEMINI_API_KEY` trên Cloudflare rồi
  Deploy; mọi máy dùng tiếp bình thường.
- Đổi mã truy cập chung: sửa secret `APP_TOKEN` trên Cloudflare và
  secret `SHARED_APP_TOKEN` trên GitHub rồi phát hành bản app mới.

## Giới hạn miễn phí

Cloudflare Workers Free cho 100.000 yêu cầu/ngày. Giới hạn thật nằm
ở hạn mức Gemini/Workers AI miễn phí dùng chung cho tất cả người
dùng cộng lại. Việc nhận biết số máy đang dùng lưu trong bộ nhớ
từng isolate của Cloudflare nên là xấp xỉ, đủ cho nhóm nhỏ.
