[Setup]
AppName=Trợ lý Ghi âm & Biên bản Họp
AppVersion=1.0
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
