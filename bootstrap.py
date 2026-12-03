"""ASPA 启动器 —— 「固定依赖」层，编译进 ASPA.exe，改动代价最高，所以保持极简。

分层约定：

    ASPA.exe          本启动器（几乎不变，随依赖一起更新）
    _internal/        Python + numpy/opencv/onnxruntime/rapidocr（同上）
    app.zip           应用代码 spa_quicklook/*.py（每次发版都换，~60 KB）
    data/*.json       资源（换季热更，不打包）
    extras/           可选依赖（ortools，用到「成型」时再下）
    wincap.exe        抓屏工具

启动时做三件事：

    1. 如果上次下了 app.new.zip，就地替换 app.zip（旧版留 app.prev.zip 可回滚）
    2. 把 app.zip、extras/ 放进 sys.path
    3. 后台线程静默检查增量更新，下完等下次启动生效

刻意只依赖标准库、不 import spa_quicklook：应用代码本身可能已经坏了，
启动器必须先能起来。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import threading
import urllib.request
import zipfile
from pathlib import Path

APP_ZIP = "app.zip"
NEW_ZIP = "app.new.zip"
PREV_ZIP = "app.prev.zip"
APP_VERSION = "app.version.json"
RUNTIME_VERSION = "runtime.version"
UPDATE_CONFIG = "update.json"
MANIFEST_ASSET = "manifest.json"
#: 后台更新最多等这么久，别把启动拖死
TIMEOUT = 20


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}


def _user_settings() -> dict:
    """设置窗口里填的代理；启动器不能 import spa_quicklook，只能自己读同一份文件。"""
    base = os.environ.get("APPDATA")
    if not base:
        return {}
    return _read_json(Path(base) / "SPAQuickLook" / "settings.json")


def _update_config(root: Path) -> dict:
    """update.json 优先，其次用用户在设置里填的代理。"""
    config = _read_json(root / UPDATE_CONFIG)
    if not str(config.get("proxy") or "").strip():
        proxy = str(_user_settings().get("proxy") or "").strip()
        if proxy:
            config["proxy"] = proxy
    return config


def apply_pending(root: Path) -> None:
    """上次下好的 app.new.zip → 换成 app.zip（先备份当前版本）。"""
    new_zip = root / NEW_ZIP
    if not new_zip.exists():
        return
    target = root / APP_ZIP
    try:
        if target.exists():
            shutil.copy2(target, root / PREV_ZIP)
        os.replace(new_zip, target)
    except OSError:
        # 正在运行/被杀软占用：留着，下次再试
        return
    pending = root / "app.pending.json"
    if pending.exists():
        try:
            os.replace(pending, root / APP_VERSION)
        except OSError:
            pass


def prepare_path(root: Path) -> Path:
    """把 app.zip 和 extras/ 放到 sys.path 前面，返回 app.zip 路径。"""
    zip_path = root / APP_ZIP
    if zip_path.exists() and str(zip_path) not in sys.path:
        sys.path.insert(0, str(zip_path))
    # 用登录即占位：用户可能在本次运行里才下载求解器，
    # 那时只要把文件解压进这个目录就能 import（不需要重启）。
    extras = root / "extras"
    if str(extras) not in sys.path:
        sys.path.append(str(extras))
    return zip_path


# ---------------------------------------------------------------------------
# 增量更新（后台线程，失败静默）
# ---------------------------------------------------------------------------


def _opener(config: dict):
    proxy = str(config.get("proxy") or "").strip()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    return urllib.request.build_opener()


def _fetch(opener, url: str, timeout: int = TIMEOUT) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"ASPA-launcher/{_local_version_text()}",
            "Accept": "*/*",
            "Cache-Control": "no-cache",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _local_version_text() -> str:
    info = _read_json(app_dir() / APP_VERSION)
    return str(info.get("version") or "0")


def version_tuple(text: str) -> tuple[int, ...]:
    out: list[int] = []
    for part in str(text).strip().lstrip("vV").replace("-", ".").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            out.append(int(digits))
    return tuple(out)


def check_and_stage(root: Path) -> None:
    """检查最新 release 的 manifest；只做「核心程序」层的增量替换。"""
    config = _update_config(root)
    repo = str(config.get("repo") or "").strip()
    if not repo:
        return
    opener = _opener(config)

    latest = json.loads(_fetch(opener, f"https://api.github.com/repos/{repo}/releases/latest"))
    assets = {a.get("name"): a.get("browser_download_url") for a in (latest.get("assets") or [])}
    manifest_url = assets.get(MANIFEST_ASSET)
    if not manifest_url:
        return
    manifest = json.loads(_fetch(opener, manifest_url))

    remote_app = str(manifest.get("appVersion") or "")
    if not remote_app or version_tuple(remote_app) <= version_tuple(_local_version_text()):
        return

    local_runtime = (root / RUNTIME_VERSION).read_text(encoding="utf-8").strip() if (root / RUNTIME_VERSION).exists() else ""
    remote_runtime = str(manifest.get("runtimeVersion") or "")
    if remote_runtime and local_runtime and remote_runtime != local_runtime:
        # 依赖变了 → 走完整包更新，不在这里处理
        return

    asset_name = str(manifest.get("appAsset") or APP_ZIP)
    url = assets.get(asset_name)
    if not url:
        return
    raw = _fetch(opener, url)
    expect = str(manifest.get("appSha256") or "").strip().lower()
    if expect and hashlib.sha256(raw).hexdigest() != expect:
        return
    if not zipfile.is_zipfile(_BytesReader(raw)):
        return

    tmp = root / (NEW_ZIP + ".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, root / NEW_ZIP)
    (root / "app.pending.json").write_text(
        json.dumps({"version": remote_app}, ensure_ascii=False), encoding="utf-8"
    )


class _BytesReader:
    """zipfile 只接受文件对象；这里给内存里的一份字节套个最小接口。"""

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk

    def seek(self, offset: int, whence: int = 0) -> int:
        base = {0: 0, 1: self._pos, 2: len(self._data)}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def tell(self) -> int:
        return self._pos

    def seekable(self) -> bool:
        return True


def _background_update(root: Path) -> None:
    def run() -> None:
        try:
            check_and_stage(root)
        except Exception:
            pass  # 更新失败绝不影响启动

    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------------------


def _fatal(message: str) -> int:
    # 打包版没有控制台，出问题时把原因留在用户目录，方便发截图/日志来排查。
    try:
        base = Path(os.environ.get("APPDATA", str(Path.home()))) / "SPAQuickLook"
        base.mkdir(parents=True, exist_ok=True)
        (base / "startup-error.log").write_text(message, encoding="utf-8")
    except Exception:
        pass
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "ASPA 无法启动", 0x10)
    except Exception:
        print(message, file=sys.stderr)
    return 1


def main() -> int:
    root = app_dir()
    apply_pending(root)
    zip_path = prepare_path(root)
    if not getattr(sys, "frozen", False):
        # 源码运行：直接用仓库里的包
        sys.path.insert(0, str(root))
    elif not zip_path.exists():
        return _fatal(f"缺少 {APP_ZIP}，安装目录可能不完整：\n{root}")

    _background_update(root)

    try:
        from spa_quicklook.paths import default_preset
        from spa_quicklook.ui import launch_ui
    except Exception as exc:  # pragma: no cover - 只在应用包损坏时发生
        return _fatal(f"应用代码加载失败：{exc}\n\n可以重新下载完整安装包。")

    return launch_ui(default_preset())


if __name__ == "__main__":
    raise SystemExit(main())
