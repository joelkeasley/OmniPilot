# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building standalone OmniPilot.exe (with all voice, vision, UIA & UI deps)."""

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_dynamic_libs, collect_submodules

datas = []
binaries = []
hiddenimports = [
    "pyttsx3.drivers",
    "pyttsx3.drivers.sapi5",
    "win32gui",
    "win32con",
    "win32process",
    "win32api",
    "win32timezone",
    "pythoncom",
    "pywintypes",
    "comtypes",
    "comtypes.client",
    "uiautomation",
    "pyperclip",
    "pyautogui",
    "mss",
    "psutil",
    "httpx",
    "httpcore",
    "anyio",
    "certifi",
]

# Bundle packages that include native DLLs or runtime data files
for pkg in ("faster_whisper", "ctranslate2", "onnxruntime", "sounddevice", "tokenizers", "uiautomation", "edge_tts"):
    p_datas, p_bins, p_hidden = collect_all(pkg)
    datas += p_datas
    binaries += p_bins
    hiddenimports += p_hidden

# av (PyAV) carries FFmpeg DLLs needed by faster-whisper decoding
binaries += collect_dynamic_libs("av")
datas += collect_data_files("av")
hiddenimports += collect_submodules("av")

# Include optional sounddevice PortAudio data if present
try:
    datas += collect_data_files("_sounddevice_data")
    binaries += collect_dynamic_libs("_sounddevice_data")
except Exception:
    pass

# Exclude unused heavy Qt / stdlib modules to keep the installer compact and fast to build
excludes = [
    "pytest",
    "tkinter",
    "matplotlib",
    "scipy",
    "pandas",
    "torch",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DRender",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtSql",
    "PySide6.QtTest",
    "PySide6.QtBluetooth",
    "PySide6.QtNfc",
    "PySide6.QtPositioning",
    "PySide6.QtSensors",
    "PySide6.QtSerialPort",
    "PySide6.QtCharts",
    "PySide6.QtDataVisualization",
]

a = Analysis(
    ["run.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OmniPilot",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon="assets/omnipilot.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="OmniPilot",
)
