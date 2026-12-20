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

Trong app: **Cài đặt → bật AI online MIỄN PHÍ → dán địa chỉ máy chủ và
mã truy cập chung → Kiểm tra → Lưu**. Người dùng không cần khóa Groq
riêng và không thấy khóa của bạn.

## Đổi khóa / đổi mã

- Đổi khóa Groq: sửa secret `GROQ_API_KEY` trên Cloudflare, xong.
  Mọi máy dùng tiếp bình thường, không cần làm gì thêm.
- Đổi mã truy cập chung (khi mã bị phát tán ngoài ý muốn): sửa secret
  `APP_TOKEN` rồi báo mã mới cho người dùng nhập lại trong Cài đặt.

## Giới hạn miễn phí

Cloudflare Workers Free cho 100.000 yêu cầu/ngày, thừa cho nhu cầu họp.
Giới hạn thật nằm ở gói Groq Free dùng chung: khoảng 2 giờ chép lời và
100 lượt viết lại mỗi ngày cho **tất cả** người dùng cộng lại; hết hạn
mức app tự chuyển offline. Họp nhiều người cùng lúc thường xuyên thì
mỗi người một khóa Groq riêng vẫn thoải mái hơn.
