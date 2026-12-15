# -*- mode: python ; coding: utf-8 -*-
import os

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# Sinh icon VIP Pro lúc đóng gói để gắn cho file exe và bộ cài đặt.
try:
    from bienbanhop.icon_art import save_icon_files

    _icon_ico, _icon_png = save_icon_files(os.path.join(os.getcwd(), "assets"))
except Exception:
    _icon_ico = None
    _icon_png = None

datas = collect_data_files("faster_whisper") + collect_data_files("customtkinter")
if _icon_ico and os.path.exists(_icon_ico):
    datas += [(_icon_ico, "assets"), (_icon_png, "assets")]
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
