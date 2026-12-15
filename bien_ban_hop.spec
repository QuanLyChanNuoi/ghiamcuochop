# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

datas = collect_data_files("faster_whisper") + collect_data_files("customtkinter")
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
