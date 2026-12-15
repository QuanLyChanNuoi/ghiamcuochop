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
Name: "{autoprograms}\Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi"; Filename: "{app}\TroLyBienBanHop.exe"; IconFilename: "{app}\TroLyBienBanHop.exe"
Name: "{autodesktop}\Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi"; Filename: "{app}\TroLyBienBanHop.exe"; IconFilename: "{app}\TroLyBienBanHop.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Tạo lối tắt trên &Desktop"; \
    GroupDescription: "Lối tắt bổ sung:"; Flags: unchecked
