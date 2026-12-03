# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller one-dir spec for ASPA.

Build prerequisites:
  - .build-venv with pyinstaller + rapidocr_onnxruntime + opencv-python-headless
  - build/wincap2/wincap.exe (self-contained)
"""

import ast
import importlib.util
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
DATA = ROOT / "spa_quicklook" / "data"
WINCAP = Path(os.environ.get("WINCAP_EXE", str(ROOT / "build" / "wincap2" / "wincap.exe")))


def _is_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:
        return False


def app_imports(package_dir: Path) -> set[str]:
    """扫描 app 代码里的 import，作为 hiddenimports。

    app 代码不在 Analysis 里（它在 app.zip 中），所以它 import 的模块
    PyInstaller 看不到——`ctypes.wintypes`、`difflib`、`base64` 这类只在 app
    里用到的标准库/子模块以前会漏掉，打包版一启动就 ModuleNotFoundError。
    这里按源码静态扫描补全；`from x import y` 里的 y 只有当它本身是模块时才算。
    ortools 是可选依赖（extras），显式排除。
    """
    names: set[str] = set()
    for path in Path(package_dir).rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # 相对导入：spa_quicklook 自己
                    continue
                if node.module:
                    names.add(node.module)
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        candidate = f"{node.module}.{alias.name}"
                        if _is_module(candidate):
                            names.add(candidate)
    return {n for n in names if not n.startswith(("spa_quicklook", "ortools"))}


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
    # ortools 的 cp_model 会 import pandas，pandas 的 C 扩展要标准库 zoneinfo；
    # PyInstaller 的 base_library.zip 里没有它，不显式收进来打包版一用求解器就
    # ModuleNotFoundError: No module named 'zoneinfo'.
    "zoneinfo",
]
# app 代码里的所有 import（含 `ctypes.wintypes` 这类子模块）
hiddenimports += sorted(app_imports(DATA.parent))
# tkinter 的子模块 + numpy 2.x 的 `numpy.core` 兼容 shim（cv2 导入时要它）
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

