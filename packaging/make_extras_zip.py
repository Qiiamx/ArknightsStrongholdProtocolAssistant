"""把 ortools 及其运行依赖打成一个可下载的 zip（「可选依赖」层）。

客户端拿到后解压到安装目录的 extras/ 下，bootstrap 已经把这个目录加进
sys.path —— 注意必须是**解压后的目录**，zipimport 装不了 .pyd/.dll。

    python packaging/make_extras_zip.py dist/ortools-win-x64.zip
"""

from __future__ import annotations

import site
import sys
import sysconfig
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STAMP = (1980, 1, 1, 0, 0, 0)

#: ortools 跑 CP-SAT 需要的包。ortools 9.15 的 cp_model 在模块级 `import pandas`，
#: 所以 pandas 是**必需**依赖；numpy 由运行时 _internal 提供，不重复打包。
PACKAGES = (
    "ortools",
    "absl",
    "google",
    "immutabledict",
    "immutabledict.py",
    "dateutil",
    "dateutil.py",
    "pandas",
    "tzdata",
)

#: 冻结环境缺的标准库包：pandas -> zoneinfo（PyInstaller 不会自动带上）
STDLIB_PACKAGES = ("zoneinfo",)


def _site_packages() -> list[Path]:
    out: list[Path] = []
    for candidate in (sysconfig.get_paths().get("purelib"), sysconfig.get_paths().get("platlib")):
        if candidate:
            path = Path(candidate)
            if path.is_dir() and path not in out:
                out.append(path)
    try:
        for entry in site.getsitepackages():
            path = Path(entry)
            if path.is_dir() and path not in out:
                out.append(path)
    except Exception:
        pass
    return out


def build(target: Path) -> tuple[Path, int]:
    dirs = _site_packages()
    if not dirs:
        raise SystemExit("找不到 site-packages")
    entries: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add_tree(base: Path, name: str) -> None:
        for file in sorted(base.rglob("*")):
            if not file.is_file() or "__pycache__" in file.parts:
                continue
            arcname = str(Path(name) / file.relative_to(base)).replace("\\", "/")
            if arcname not in seen:
                seen.add(arcname)
                entries.append((file, arcname))

    for root in dirs:
        for name in PACKAGES:
            path = root / name
            if path.is_dir():
                add_tree(path, name)
            elif path.is_file() and name not in seen:
                seen.add(name)
                entries.append((path, name))

    # 标准库里的 zoneinfo：不在 site-packages，但从解释器的 stdlib 目录取
    stdlib = Path(sysconfig.get_paths().get("stdlib") or "")
    for name in STDLIB_PACKAGES:
        path = stdlib / name
        if path.is_dir():
            add_tree(path, name)
    if not entries:
        raise SystemExit("ortools not found; run this in an environment with ortools installed")

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target.unlink()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file, arcname in entries:
            info = zipfile.ZipInfo(arcname, date_time=STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, file.read_bytes())
    return target, len(entries)


def main(argv: list[str]) -> int:
    # CI（Windows runner）的 stdout 是 cp1252，直接 print 中文会 UnicodeEncodeError。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    target = Path(argv[1]) if len(argv) > 1 else ROOT / "dist" / "ortools-win-x64.zip"
    out, count = build(target)
    print(f"{out.name}: {out} ({count} files, {out.stat().st_size / 1024 / 1024:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
