# Trợ lý Ghi âm & Biên bản Họp

Ứng dụng desktop Windows ghi âm từ micro, chuyển giọng nói thành văn bản bằng
`faster-whisper`, lưu biên bản và tạo prompt thảo luận nội dung họp.

Giao diện hiển thị sóng âm thanh trực tiếp, thời lượng ghi âm và tên cuộc họp.
Tên người nói hiện được chọn hoặc nhập thủ công; ứng dụng chưa tự nhận diện
danh tính người nói.

## Chạy trên máy Windows

1. Cài Python 3.11 và chạy:
   ```bat
   python -m pip install -r requirements.txt
   python app_micro_bien_ban.py
   ```
2. Chọn chất lượng mô hình Whisper, nhấn **Bắt đầu ghi âm**, rồi
   **Dừng & chuyển văn bản**.

## Tải bản cài đặt

Khi mã nguồn được đẩy lên nhánh `main`, GitHub Actions tự động tạo phiên bản
mới (dạng `1.0.x`) và phát hành trên **GitHub Releases**, gồm:

- `TroLyBienBanHop-Setup.exe` - bản cài đặt Windows
- `TroLyBienBanHop-windows.zip` - bản chạy trực tiếp, không cần cài

Ứng dụng tự kiểm tra phiên bản khi khởi động. Khi có bản mới, chọn **Tải và
cài đặt bản cập nhật tự động** để ứng dụng tải gói `TroLyBienBanHop-Setup.exe`
từ GitHub Releases và khởi chạy trình cài đặt trong chế độ im lặng. Bạn cũng có
thể bấm **Kiểm tra cập nhật** trong ứng dụng. Cần kết nối Internet để kiểm tra
và tải bản cập nhật.

## Tự xây bản cài đặt

Trên Windows, cài Inno Setup rồi chạy:

```bat
python -m pip install -r requirements.txt
pyinstaller --noconfirm bien_ban_hop.spec
iscc troly_bien_ban_hop.iss
```
