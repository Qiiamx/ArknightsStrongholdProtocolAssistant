"""把 spa_quicklook 打成 app.zip（「核心程序」层，zipimport 直接可导入）。

只收 `.py`，不收 `data/`（资源单独热更），不收 `__pycache__`。
输出保持确定性：条目排序、时间戳固定，同样的源码永远得到同样的 zip
（这样增量包大小和校验值都可复现）。

    python packaging/make_app_zip.py dist/ASPA/app.zip
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "spa_quicklook"
#: 固定时间戳（zip 的最早合法值），保证可重复构建
STAMP = (1980, 1, 1, 0, 0, 0)


def build(target: Path, source: Path = PKG) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    files = sorted(
        p for p in source.rglob("*.py") if "__pycache__" not in p.parts
    )
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in files:
            arcname = Path("spa_quicklook") / path.relative_to(source)
            info = zipfile.ZipInfo(str(arcname).replace("\\", "/"), date_time=STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, path.read_bytes())
    return target


def main(argv: list[str]) -> int:
    target = Path(argv[1]) if len(argv) > 1 else ROOT / "dist" / "app.zip"
    out = build(target)
    size = out.stat().st_size
    print(f"app.zip: {out} ({size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
