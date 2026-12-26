# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from runpy import run_path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

root = Path(SPECPATH).resolve().parent
assets = root / "src" / "intext" / "assets"
models = run_path(str(root / "packaging" / "prepare_ocr.py"))["MODELS"]
datas = [
    (str(path), f"intext/assets/{path.name}" if path.is_dir() else "intext/assets")
    for path in sorted(assets.iterdir()) if path.name != "ocr"
]
datas += [(str(assets / "ocr" / name), "intext/assets/ocr") for name in models]
binaries = []
hidden = ["clr", "pythonnet", "clr_loader", "bottle", "proxy_tools", "socksio", "webview.platforms.winforms", "intext.smooth_frame"]
hidden += collect_submodules("rapidocr")
datas += collect_data_files("rapidocr", excludes=["models/*"])
datas += copy_metadata("rapidocr")
datas += copy_metadata("onnxruntime")
for package in ("webview", "pythonnet", "clr_loader", "bottle"):
    package_datas, package_binaries, package_hidden = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hidden += package_hidden

a = Analysis(
    [str(root / "packaging" / "launch.py")],
    pathex=[str(root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "gi", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Intext",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(root / "src" / "intext" / "assets" / "icons" / "intext.ico"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Intext",
)
