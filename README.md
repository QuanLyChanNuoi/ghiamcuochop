# ghiamcuochop
tro-ly-bien-ban-hop/
├── .github/
│   └── workflows/
│       └── build-windows.yml     # Tự động đóng gói bản chạy Windows khi đẩy code
├── app_micro_bien_ban.py         # Phần mềm ghi âm micro & tạo gói Skill biên bản
├── bien_ban_hop.spec             # Cấu hình PyInstaller cho Gradio + faster-whisper
├── requirements.txt              # Danh sách thư viện Python cần cài
├── .gitignore                    # Loại trừ file tạm, file ghi âm, cache model
└── README.md                     # Hướng dẫn sử dụng cho người dùng cuối
# Trợ lý Ghi âm Micro & Tạo Biên bản Họp Offline

Ứng dụng chạy cục bộ trên máy tính sử dụng `faster-whisper` và `Gradio` để ghi âm trực tiếp từ micro, bóc băng tiếng Việt và đóng gói Prompt/Skill biên bản họp.

## Chạy bằng mã nguồn Python
1. Cài thư viện:
   ```bash
   pip install faster-whisper gradio
