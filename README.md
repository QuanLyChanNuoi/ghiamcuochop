# Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi

Bản quyền thuộc về: Phòng Quản lý chăn nuôi - Chi cục Chăn nuôi và Thú y Thành phố Hồ Chí Minh.
Tác giả: Nguyễn Luật Định.

Ứng dụng desktop Windows **ghi âm, chuyển lời trực tiếp và lập biên bản tự
động song song trong lúc họp**. Toàn bộ xử lý chạy cục bộ bằng
`faster-whisper` — không gửi dữ liệu cuộc họp lên mạng (trừ tính năng viết
lại bằng AI tùy chọn, mặc định tắt).

## Tính năng chính

### Trong lúc họp
- **Transcript trực tiếp**: chữ hiện dần từng câu ngay khi người nói ngừng
  một nhịp, kèm mốc thời gian và tên người phát biểu.
- **Biên bản trực tiếp song song**: quyết định, việc cần làm (kèm người phụ
  trách + thời hạn tự bóc tách), khó khăn/vướng mắc, tóm tắt và thống kê
  tự cập nhật ở cột phải ngay trong lúc ghi âm.
- Tạm dừng/tiếp tục ghi, đánh dấu mốc quan trọng (Ctrl+M), chèn ghi chú
  nhanh, đổi người đang nói bằng phím 1–9.
- Sóng âm trực tiếp, cảnh báo âm quá nhỏ/quá lớn, chọn micro, chọn mô hình
  Whisper (tiny → large-v3-turbo), CPU/GPU, mức chất lượng.
- Từ điển thuật ngữ chăn nuôi thú y giúp nhận diện đúng tên riêng, viết tắt.
- Âm thanh ghi thẳng xuống file WAV và mỗi câu tự lưu ngay vào thư viện:
  mất điện hoặc đóng app đột ngột vẫn khôi phục được cuộc họp ghi dở.

### Sau cuộc họp
- Thư viện cuộc họp tìm kiếm toàn văn (theo tên, nội dung, người nói).
- Sửa từng câu, đổi người nói; biên bản tự cập nhật theo.
- Phát lại bản ghi, bấm mốc thời gian của câu để nghe lại đúng đoạn đó.
- Chuyển lại toàn bộ file bằng chế độ chính xác nhất (giữ tên người nói
  theo mốc thời gian), hoặc nhập file ghi âm có sẵn (WAV/MP3/M4A/FLAC/OGG).
- 5 mẫu biên bản: làm việc cơ quan–doanh nghiệp, giao ban, chuyên môn,
  triển khai kế hoạch, tổng kết.
- **Xuất Word đúng thể thức hành chính** (quốc hiệu, tiêu ngữ, bảng phân
  công, chữ ký thư ký/chủ trì), TXT, Markdown, phụ đề SRT, JSON, CSV việc
  cần làm.
- **Lai online/offline tự chuyển đổi, chỉ dùng gói miễn phí**: có Wi-Fi
  thì chép lời và viết lại bằng **Groq Free** (Whisper Large v3 Turbo +
  Qwen) cho nhanh, nhẹ máy; mất mạng hoặc hết hạn mức miễn phí thì tự
  quay về **offline trên máy** (Whisper + Ollama Qwen3-4B), không mất câu
  nào và không phát sinh phí. Bật trong Cài đặt bằng khóa Groq miễn phí
  tự tạo tại console.groq.com/keys (không cần thẻ thanh toán); mặc định
  tắt, cuộc họp nhạy cảm nên để tắt. App tự đếm hạn mức miễn phí trong
  ngày và chuyển offline trước khi chạm trần. Gemini vẫn là lựa chọn
  thay thế bằng khóa API của người dùng.
- Giao diện sáng/tối, phím tắt, tự kiểm tra và cài đặt cập nhật từ GitHub
  Releases (bắt buộc đối chiếu SHA-256 trước khi cài).

## Cách dùng nhanh

1. Tạo cuộc họp mới, nhập tên họp, chọn mẫu biên bản, thêm thành phần tham
   dự, chủ trì, thư ký và chương trình họp.
2. Bấm **Bắt đầu ghi âm**. Khi đổi người phát biểu, bấm tên người đó (hoặc
   phím 1–9). Chữ và biên bản hiện dần ở cột giữa và cột phải.
3. Dừng ghi âm, rà soát các câu có dấu ⚠, sửa nếu cần.
4. Bấm **Xuất Word** để lấy biên bản hoàn chỉnh.

> Lần đầu dùng mỗi mô hình, app cần Internet để tải mô hình Whisper về máy
> (small khoảng 500 MB). Các lần sau chạy hoàn toàn offline. Máy yếu nên
> dùng `base`/`small`; cần chính xác cao dùng `medium` hoặc
> `large-v3-turbo` (nên có GPU).

## Dữ liệu lưu ở đâu

- Thư viện, bản ghi âm, file xuất bản và cài đặt nằm tại
  `C:\Users\<tên người dùng>\BienBanHop\`.
- Khóa API Gemini (nếu nhập) chỉ lưu trong `settings.json` trên máy này.
  Không chia sẻ file này.

## Tải bản cài đặt

Khi mã nguồn được đẩy lên nhánh `main`, GitHub Actions tự kiểm thử, đóng
gói và phát hành phiên bản mới (dạng `1.0.x`) trên **GitHub Releases**:

- `TroLyBienBanHop-Setup.exe` — bản cài đặt Windows
- `TroLyBienBanHop-windows.zip` — bản chạy trực tiếp, không cần cài

Ứng dụng tự kiểm tra phiên bản khi khởi động và cài đặt cập nhật sau khi
đối chiếu mã SHA-256.

## Chạy từ mã nguồn (Windows)

```bat
python -m pip install -r requirements.txt
python app_micro_bien_ban.py
```

## Kiểm thử và tự đóng gói

```bat
python -m unittest discover -s tests -v
pyinstaller --noconfirm bien_ban_hop.spec
iscc troly_bien_ban_hop.iss
```

## Cấu trúc mã nguồn

| Module | Vai trò |
|---|---|
| `bienbanhop/audio.py` | Ghi âm tăng dần xuống WAV, cắt câu theo khoảng lặng (VAD), phát lại |
| `bienbanhop/transcriber.py` | faster-whisper dùng chung một mô hình, chuyển lời trực tiếp theo câu |
| `bienbanhop/minutes.py` | Máy biên bản: phân loại quyết định/việc/vấn đề, bóc tách người + hạn, kết xuất biên bản |
| `bienbanhop/storage.py` | Thư viện SQLite, tự lưu từng câu, khôi phục phiên ghi dở |
| `bienbanhop/exporter.py` | Xuất Word hành chính, TXT/Markdown/SRT/JSON/CSV |
| `bienbanhop/online_ai.py` | AI online miễn phí Groq Free (chép lời + viết lại), đếm hạn mức, tự về offline |
| `bienbanhop/local_ai.py` | Viết lại biên bản bằng AI cục bộ offline (Ollama + Qwen3-4B, chia đoạn cho máy yếu) |
| `bienbanhop/ai_summary.py` | Viết lại biên bản bằng Gemini (tùy chọn thay thế) |
| `bienbanhop/updater.py` | Cập nhật tự động có kiểm tra SHA-256 |
| `bienbanhop/ui.py` | Giao diện 3 cột CustomTkinter |
