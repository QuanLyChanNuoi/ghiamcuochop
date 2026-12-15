#ifndef AppVersion
#define AppVersion "1.0.0"
#endif

[Setup]
AppName=Trợ lý Biên bản Họp VIP Pro
AppVersion={#AppVersion}
DefaultDirName={autopf}\TroLyBienBanHop
DefaultGroupName=Trợ lý Biên bản Họp VIP Pro
UninstallDisplayIcon={app}\TroLyBienBanHop.exe
SetupIconFile=assets\icon.ico
OutputDir=dist
OutputBaseFilename=TroLyBienBanHop-Setup
Compression=lzma
SolidCompression=yes

[Files]
Source: "dist\TroLyBienBanHop\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Trợ lý Biên bản Họp VIP Pro"; Filename: "{app}\TroLyBienBanHop.exe"; IconFilename: "{app}\TroLyBienBanHop.exe"
Name: "{autodesktop}\Trợ lý Biên bản Họp VIP Pro"; Filename: "{app}\TroLyBienBanHop.exe"; IconFilename: "{app}\TroLyBienBanHop.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Tạo lối tắt trên &Desktop"; \
    GroupDescription: "Lối tắt bổ sung:"; Flags: unchecked
