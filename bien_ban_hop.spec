# -*- mode: python ; coding: utf-8 -*-
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# Sinh icon VIP Pro lúc đóng gói để gắn cho file exe và bộ cài đặt.
# Không nuốt lỗi: nếu sinh icon thất bại phải biết ngay ở bước này,
# thay vì để Inno Setup báo lỗi khó hiểu ở bước sau.
sys.path.insert(0, SPECPATH)
from bienbanhop.icon_art import save_icon_files

_icon_ico, _icon_png = save_icon_files(os.path.join(SPECPATH, "assets"))
if not (os.path.exists(_icon_ico) and os.path.getsize(_icon_ico) > 1000):
    raise RuntimeError(f"Không sinh được icon ứng dụng: {_icon_ico}")

# Thông tin phiên bản/bản quyền hiện trong thuộc tính file exe trên Windows.
try:
    from app_version import APP_VERSION as _app_version
except Exception:
    _app_version = "1.0.0"
_version_parts = tuple(
    int(part) for part in (_app_version.split(".") + ["0", "0", "0", "0"])[:4])
_version_file = os.path.join(SPECPATH, "assets", "version_info.txt")
with open(_version_file, "w", encoding="utf-8") as _handle:
    _handle.write(f'''VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={_version_parts},
    prodvers={_version_parts},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
      StringTable(
        '040904B0',
        [StringStruct('CompanyName', 'Phòng Quản lý chăn nuôi - Chi cục Chăn nuôi và Thú y Thành phố Hồ Chí Minh'),
        StringStruct('FileDescription', 'Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi'),
        StringStruct('FileVersion', '{_app_version}'),
        StringStruct('InternalName', 'TroLyBienBanHop'),
        StringStruct('LegalCopyright', 'Bản quyền thuộc về: Phòng Quản lý chăn nuôi - Chi cục Chăn nuôi và Thú y Thành phố Hồ Chí Minh. Tác giả: Nguyễn Luật Định'),
        StringStruct('OriginalFilename', 'TroLyBienBanHop.exe'),
        StringStruct('ProductName', 'Trợ lý biên bản họp - Phòng Quản lý Chăn nuôi'),
        StringStruct('ProductVersion', '{_app_version}')])
      ]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
''')

datas = collect_data_files("faster_whisper") + collect_data_files("customtkinter")
if _icon_ico and os.path.exists(_icon_ico):
    datas += [(_icon_ico, "assets"), (_icon_png, "assets")]
# Mã truy cập máy chủ dùng chung: file sinh lúc build từ secret
# SHARED_APP_TOKEN (không có trong repo). Thiếu file thì app vẫn chạy,
# người dùng tự nhập mã trong Cài đặt hoặc dùng khóa cá nhân.
_proxy_defaults = os.path.join(SPECPATH, "proxy_defaults.json")
if os.path.exists(_proxy_defaults):
    datas += [(_proxy_defaults, ".")]
binaries = collect_dynamic_libs("ctranslate2") + collect_dynamic_libs("av")

a = Analysis(
    ["app_micro_bien_ban.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "faster_whisper",
        "ctranslate2",
        "av",
        "sounddevice",
        "numpy",
        "customtkinter",
        "docx",
        "PIL",
        "bienbanhop",
        "bienbanhop.ui",
        "bienbanhop.audio",
        "bienbanhop.transcriber",
        "bienbanhop.minutes",
        "bienbanhop.storage",
        "bienbanhop.exporter",
        "bienbanhop.updater",
        "bienbanhop.ai_summary",
        "bienbanhop.settings",
        "bienbanhop.online_ai",
        "bienbanhop.gemini_live",
        "bienbanhop.gemini_models",
        "bienbanhop.finalize",
        "bienbanhop.ui_stability",
        "websocket",
        "bienbanhop.models",
        "bienbanhop.icon_art",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="TroLyBienBanHop",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=_icon_ico,
    version=_version_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="TroLyBienBanHop",
)
