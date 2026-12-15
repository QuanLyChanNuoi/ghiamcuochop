#ifndef AppVersion
#define AppVersion "1.0.0"
#endif

[Setup]
AppName=Trợ lý Ghi âm & Biên bản Họp
AppVersion={#AppVersion}
DefaultDirName={autopf}\TroLyBienBanHop
DefaultGroupName=Trợ lý Ghi âm & Biên bản Họp
UninstallDisplayIcon={app}\TroLyBienBanHop.exe
OutputDir=dist
OutputBaseFilename=TroLyBienBanHop-Setup
Compression=lzma
SolidCompression=yes

[Files]
Source: "dist\TroLyBienBanHop\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Trợ lý Ghi âm & Biên bản Họp"; Filename: "{app}\TroLyBienBanHop.exe"
Name: "{autodesktop}\Trợ lý Ghi âm & Biên bản Họp"; Filename: "{app}\TroLyBienBanHop.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Tạo lối tắt trên &Desktop"; \
    GroupDescription: "Lối tắt bổ sung:"; Flags: unchecked
