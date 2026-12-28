#ifndef AppVersion
#define AppVersion "1.0.0"
#endif

[Setup]
; AppId cố định: cài bản mới chép đè bản cũ tại chỗ, không phát sinh
; nhiều app/nhiều mục gỡ cài đặt. Không đổi GUID này.
AppId={{8F3A2C41-6B7D-4E9A-A1C5-2D4F6B8E0A13}
UsePreviousAppDir=yes
UsePreviousGroup=yes
CloseApplications=yes
RestartApplications=no
AppName=Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi
AppVersion={#AppVersion}
AppPublisher=Phòng Quản lý chăn nuôi - Chi cục Chăn nuôi và Thú y Thành phố Hồ Chí Minh
AppCopyright=Bản quyền thuộc về: Phòng Quản lý chăn nuôi - Chi cục Chăn nuôi và Thú y Thành phố Hồ Chí Minh. Tác giả: Nguyễn Luật Định
DefaultDirName={autopf}\TroLyBienBanHop
DefaultGroupName=Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi
UninstallDisplayIcon={app}\TroLyBienBanHop.exe
SetupIconFile=assets\icon.ico
OutputDir=dist
OutputBaseFilename=TroLyBienBanHop-Setup
Compression=lzma
SolidCompression=yes

[InstallDelete]
; Xóa thư mục chương trình cũ trước khi chép bản mới (dữ liệu họp
; nằm ở ~/BienBanHop, không đụng tới).
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\TroLyBienBanHop\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi"; Filename: "{app}\TroLyBienBanHop.exe"; IconFilename: "{app}\TroLyBienBanHop.exe"; WorkingDir: "{app}"
; Luôn tạo icon trên Desktop khi cài, không cần tick chọn trong trình cài đặt.
Name: "{autodesktop}\Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi"; Filename: "{app}\TroLyBienBanHop.exe"; IconFilename: "{app}\TroLyBienBanHop.exe"; WorkingDir: "{app}"

[Run]
; Cài/cập nhật xong tự mở lại ứng dụng (kể cả cài im lặng khi tự cập nhật),
; chạy bằng quyền người dùng thường, không chạy quyền quản trị.
Filename: "{app}\TroLyBienBanHop.exe"; Description: "Mở Trợ lý biên bản họp"; Flags: nowait postinstall runasoriginaluser
