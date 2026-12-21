# Máy chủ trung gian miễn phí (Cloudflare Workers)

Cho nhiều người dùng chung AI online miễn phí mà **không lộ khóa Groq**:
khóa nằm bí mật trên máy chủ, app chỉ biết địa chỉ máy chủ + mã truy cập
chung. Đổi khóa Groq chỉ sửa một chỗ trên máy chủ, mọi người được cập
nhật ngay.

## Đưa lên mạng (miễn phí, khoảng 10 phút, làm một lần)

1. Tạo tài khoản miễn phí tại dash.cloudflare.com (không cần thẻ).
2. Vào **Workers & Pages → Create → Worker**, đặt tên
   `tro-ly-bien-ban-hop`, bấm Deploy để tạo khung.
3. Bấm **Edit code**, xóa code mẫu, dán toàn bộ nội dung `worker.js`
   trong thư mục này, bấm **Deploy**.
4. Vào **Settings → Variables and Secrets**, thêm 2 secret:
   - `GROQ_API_KEY`: khóa Groq miễn phí của bạn (tạo tại
     console.groq.com/keys).
   - `APP_TOKEN`: mã truy cập chung tự đặt, dài và khó đoán
     (ví dụ 24 ký tự ngẫu nhiên). Đây là mã phát cho người dùng app.
5. Sao chép địa chỉ máy chủ dạng
   `https://tro-ly-bien-ban-hop.<tên-của-bạn>.workers.dev`.

## Phát cho người dùng

Bản cài chính thức đã **điền sẵn địa chỉ máy chủ + mã truy cập chung**
(mã lấy từ secret `SHARED_APP_TOKEN` của repo GitHub lúc đóng gói,
không nằm trong mã nguồn công khai): cài xong dùng ngay, không phải
nhập gì. Nhóm 3-5 người dùng chung được, nhưng **một thời điểm chỉ một
máy** dùng API chung (máy chủ nhận biết qua mã định danh từng máy app
gửi kèm, cửa sổ 120 giây). Người thứ hai dùng cùng lúc nhận thông báo
"API dùng chung đang có người sử dụng" kèm khung đăng ký khóa Groq cá
nhân miễn phí; lưu khóa riêng xong app của người đó dùng khóa cá nhân,
không dùng chung nữa. Người dùng không thấy khóa Groq của bạn.

## Đổi khóa / đổi mã

- Đổi khóa Groq: sửa secret `GROQ_API_KEY` trên Cloudflare, xong.
  Mọi máy dùng tiếp bình thường, không cần làm gì thêm.
- Đổi mã truy cập chung (khi mã bị phát tán ngoài ý muốn): sửa secret
  `APP_TOKEN` trên Cloudflare và secret `SHARED_APP_TOKEN` trên GitHub
  rồi đóng gói/phát hành bản app mới; người dùng cập nhật là có mã mới.

## Giới hạn miễn phí

Cloudflare Workers Free cho 100.000 yêu cầu/ngày, thừa cho nhu cầu họp.
Giới hạn thật nằm ở gói Groq Free dùng chung cho **tất cả** người dùng
cộng lại; hết hạn mức app tự chuyển chép lời offline và giữ biên bản
trực tiếp theo luật. Việc nhận biết "đang có người dùng" lưu trong bộ
nhớ từng isolate của Cloudflare nên là xấp xỉ, đủ cho nhóm nhỏ.
