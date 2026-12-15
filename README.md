# Trợ lý Ghi âm & Biên bản Họp

Ứng dụng desktop Windows ghi âm từ micro, chuyển giọng nói thành văn bản bằng
`faster-whisper`, lưu biên bản và tạo prompt thảo luận nội dung họp.

## Chạy trên máy Windows

1. Cài Python 3.11 và chạy:
   ```bat
   python -m pip install -r requirements.txt
   python app_micro_bien_ban.py
   ```
2. Chọn chất lượng mô hình Whisper, nhấn **Bắt đầu ghi âm**, rồi
   **Dừng & chuyển văn bản**.

## Tải bản cài đặt

Khi mã nguồn được đẩy lên nhánh `main`, GitHub Actions tự động tạo:

- `TroLyBienBanHop-Setup.exe` - bản cài đặt Windows
- `TroLyBienBanHop-windows.zip` - bản chạy trực tiếp, không cần cài

Trong GitHub mở **Actions**, chọn lần build mới nhất, rồi tải file trong
**Artifacts**.

## Tự xây bản cài đặt

Trên Windows, cài Inno Setup rồi chạy:

```bat
python -m pip install -r requirements.txt
pyinstaller --noconfirm bien_ban_hop.spec
iscc troly_bien_ban_hop.iss
```
