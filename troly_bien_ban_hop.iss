#ifndef AppVersion
#define AppVersion "1.0.0"
#endif

[Setup]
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
