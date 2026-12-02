# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-dir spec for ASPA.

Build prerequisites:
  - .build-venv with pyinstaller + rapidocr_onnxruntime + opencv-python-headless
  - build/wincap2/wincap.exe (self-contained)
"""

import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
DATA = ROOT / "spa_quicklook" / "data"
WINCAP = Path(os.environ.get("WINCAP_EXE", str(ROOT / "build" / "wincap2" / "wincap.exe")))

# 应用代码（spa_quicklook\*.py）不进包：它在 app.zip 里，可以单独替换。
# 数据也放在 exe 旁边（build_release.ps1 拷贝），不烤进 _internal。
datas = collect_data_files("rapidocr_onnxruntime")

hiddenimports = collect_submodules("rapidocr_onnxruntime") + [
    "onnxruntime",
    "cv2",
    "numpy",
    "yaml",
    "shapely",
    "pyclipper",
]
# spa_quicklook 被排除在分析之外，GUI 依赖只能靠 hiddenimports 收进来：
# - tkinter：启动器不 import 它，不显式收集的话打包版一开窗口就 ModuleNotFoundError
# - numpy.core：cv2 导入时要 `numpy.core.multiarray`（numpy 2.x 的兼容 shim），
#   静态分析收不到这个子模块
hiddenimports += collect_submodules("tkinter") + collect_submodules("numpy.core")

a = Analysis(
    [str(ROOT / "bootstrap.py")],    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "spa_quicklook",
        "ortools",
        "pytest",
        "matplotlib",
        "pandas",
        "scipy",
        "IPython",
        "notebook",
        "torch",
        "tensorflow",
    ],
    noarchive=False,
)
# Only still-image decoding is needed; the bundled FFmpeg videoio DLL is ~40 MB.
a.binaries = [b for b in a.binaries if "opencv_videoio_ffmpeg" not in b[0].lower()]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ASPA",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="ASPA",
)

