# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for SAGE — build with `build_windows.bat` or
`pyinstaller SAGE.spec` (output: dist\\SAGE\\SAGE.exe)."""

from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH)

datas = []
for source, target in [
    (ROOT / "web" / "dist", "web/dist"),
    (ROOT / "migrations", "migrations"),
    (ROOT / "config", "config"),
    (ROOT / "src" / "ui" / "static", "src/ui/static"),
    (ROOT / "src" / "skills", "src/skills"),
]:
    if source.exists():
        datas.append((str(source), target))

hiddenimports = (
    collect_submodules("src")
    + collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + [
        "uvicorn.logging",
        "uvicorn.loops.auto",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.http.h11_impl",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.lifespan.on",
        "email.mime.text",
        "sqlite3",
    ]
)

a = Analysis(
    ["src/launcher.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "PySide6",
        "PyQt5",
        "PyQt6",
        "tkinter",
        "matplotlib",
        "pandas",
        "torch",
        "torchvision",
        "torchaudio",
        "transformers",
        "tensorflow",
        "keras",
        "scipy",
        "sklearn",
        "numba",
        "sympy",
        "cv2",
        "IPython",
        "jupyter",
        "notebook",
        "django",
        "tests",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SAGE",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="SAGE",
)
