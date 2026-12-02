"""GitHub Releases updater for the packaged app.

The updater only runs in a frozen (PyInstaller) build.  It downloads the
release zip, verifies its `.sha256` asset when present, then hands off to a
detached cmd script which waits for the app to exit, replaces the install
directory and restarts the exe.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import APP_DIR, ensure_user_dir, load_settings
from .version import __version__


@dataclass
class UpdateInfo:
    version: str
    tag: str
    notes: str
    asset_url: str
    asset_name: str
    sha_url: str | None = None


# Fallback for source runs, where build_release.ps1 has not written update.json.
DEFAULT_REPO = "Qiiamx/ArknightsStrongholdProtocolAssistant"


def _config() -> dict[str, Any]:
    path = APP_DIR / "update.json"
    data: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                data = dict(raw)
        except Exception:
            data = {}
    # User-level settings survive app updates (the release replaces update.json).
    user = load_settings()
    if "proxy" in user:
        data["proxy"] = str(user.get("proxy") or "")
    return data


def _repo() -> str:
    return str(_config().get("repo") or "").strip()


def repo_slug() -> str:
    """Configured repository, or the fallback for source runs."""
    return _repo() or DEFAULT_REPO


def _asset_name() -> str:
    return str(_config().get("asset") or "ASPA-win-x64.zip")


def _opener(proxy: str | None = None) -> urllib.request.OpenerDirector:
    if proxy is None:
        proxy = str(_config().get("proxy") or "")
    proxy = proxy.strip()
    if proxy:
        handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(handler)
    return urllib.request.build_opener()


def fetch_bytes(url: str, timeout: float = 30, proxy: str | None = None) -> bytes:
    """GET a URL through the configured (or given) proxy; used by the library."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": f"ASPA/{__version__}",
            "Accept": "*/*",
            "Cache-Control": "no-cache",
        },
    )
    with _opener(proxy).open(req, timeout=timeout) as resp:
        return resp.read()


#: 可选依赖（求解器）的 release 资产名
EXTRAS_ASSET = "ortools-win-x64.zip"


def release_assets() -> dict[str, str]:
    """最新 release 的「资产名 -> 下载地址」。"""
    repo = repo_slug()
    if not repo:
        return {}
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url, headers={"User-Agent": f"ASPA/{__version__}", "Accept": "application/vnd.github+json"}
    )
    with _opener().open(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return {
        str(a.get("name")): str(a.get("browser_download_url"))
        for a in (data.get("assets") or [])
        if a.get("name") and a.get("browser_download_url")
    }


def install_extras(asset: str = EXTRAS_ASSET, on_status=None, proxy: str | None = None) -> Path:
    """下载可选依赖并解压到 <安装目录>/extras（bootstrap 已把它加进 sys.path）。

    必须是解压后的目录：zipimport 装不了 .pyd/.dll。
    """
    from .paths import EXTRAS_DIR, ensure_user_dir

    url = release_assets().get(asset)
    if not url:
        raise RuntimeError(f"这个版本没有发布 {asset}")
    if on_status:
        on_status("下载求解器…")
    with _opener(proxy).open(
        urllib.request.Request(url, headers={"User-Agent": f"ASPA/{__version__}"}), timeout=180
    ) as resp:
        raw = resp.read()

    ensure_user_dir()
    EXTRAS_DIR.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="aspa-extras-"))
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            zf.extractall(work)
        for item in work.iterdir():
            target = EXTRAS_DIR / item.name
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    import importlib

    # bootstrap 只在启动时把 extras/ 加进 sys.path；本次确实刚装好，要自己补上，
    # 否则「装完就能求解、不用重启」是假的（首次安装会 import 失败）。
    if str(EXTRAS_DIR) not in sys.path:
        sys.path.append(str(EXTRAS_DIR))
    importlib.invalidate_caches()
    if on_status:
        on_status("求解器已安装")
    return EXTRAS_DIR


def version_tuple(text: str) -> tuple[int, ...]:
    out: list[int] = []
    for part in text.strip().lstrip("vV").replace("-", ".").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if digits:
            out.append(int(digits))
    return tuple(out)


def is_newer(remote: str, local: str = __version__) -> bool:
    return version_tuple(remote) > version_tuple(local)


def check_latest() -> UpdateInfo | None:
    """Return the latest release if it is newer, else None. Raises on network."""
    repo = _repo()
    if not repo:
        return None
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers={"User-Agent": f"ASPA/{__version__}", "Accept": "application/vnd.github+json"})
    with _opener().open(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    tag = str(data.get("tag_name") or "")
    if not tag or not is_newer(tag):
        return None
    assets = data.get("assets") or []
    wanted = _asset_name()
    asset = next((a for a in assets if a.get("name") == wanted), None)
    if asset is None:
        asset = next((a for a in assets if str(a.get("name", "")).endswith(".zip")), None)
    if asset is None:
        return None
    sha = next((a for a in assets if str(a.get("name", "")).endswith(".sha256")), None)
    return UpdateInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        notes=str(data.get("body") or ""),
        asset_url=str(asset.get("browser_download_url")),
        asset_name=str(asset.get("name")),
        sha_url=str(sha.get("browser_download_url")) if sha else None,
    )


def _ps_quote(value: str) -> str:
    """Quote a path for a single-quoted PowerShell string."""
    return "'" + str(value).replace("'", "''") + "'"


def download_and_apply(info: UpdateInfo, on_status=None, on_progress=None) -> None:
    if not getattr(sys, "frozen", False):
        raise RuntimeError("仅发布版支持自动更新")
    ensure_user_dir()
    work = Path(tempfile.mkdtemp(prefix="spa-update-"))
    zip_path = work / info.asset_name
    if on_status:
        on_status("下载更新中…")
    with _opener().open(info.asset_url, timeout=180) as resp, open(zip_path, "wb") as f:
        raw_total = resp.headers.get("Content-Length")
        total = int(raw_total) if raw_total and str(raw_total).isdigit() else None
        received = 0
        while True:
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            f.write(chunk)
            received += len(chunk)
            if on_progress:
                on_progress(received, total)
    if on_progress:
        on_progress(zip_path.stat().st_size, zip_path.stat().st_size)
    if info.sha_url:
        if on_status:
            on_status("校验更新包…")
        with _opener().open(info.sha_url, timeout=30) as resp:
            expected = resp.read().decode("utf-8", "replace").split()[0].strip().lower()
        actual = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        if expected and expected != actual:
            raise RuntimeError("更新包 SHA256 不匹配")
    if on_status:
        on_status("准备重启更新…")
    # Do NOT hand a UTF-8 .cmd to cmd.exe: cmd uses the OEM code page, so a
    # Chinese user name (e.g. C:\Users\花\...) becomes mojibake and the exe
    # cannot be found.  A BOM'd .ps1 is read as Unicode by Windows PowerShell.
    script = work / "apply_update.ps1"
    script.write_text(
        "$ErrorActionPreference = 'Stop'\r\n"
        "Start-Sleep -Seconds 2\r\n"
        f"$zip = {_ps_quote(str(zip_path))}\r\n"
        f"$app = {_ps_quote(str(APP_DIR))}\r\n"
        "$tmp = Join-Path $env:TEMP ('aspa-update-extract-' + [Guid]::NewGuid().ToString('N'))\r\n"
        "if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Recurse -Force }\r\n"
        "Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force\r\n"
        # Runtime goes to _internal and can be mirrored; root is copied with /E
        # (no /MIR) so user-created presets/logs next to the exe are preserved.
        "robocopy (Join-Path $tmp '_internal') (Join-Path $app '_internal') /MIR /NFL /NDL /NJH /NJS /NP | Out-Null\r\n"
        "robocopy $tmp $app /E /XD (Join-Path $tmp '_internal') /NFL /NDL /NJH /NJS /NP | Out-Null\r\n"
        f"Start-Process -FilePath (Join-Path $app 'ASPA.exe') -WorkingDirectory $app\r\n"
        "Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue\r\n"
        "Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue\r\n"
        "Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue\r\n",
        encoding="utf-8-sig",
    )
    flags = 0
    if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        flags |= subprocess.CREATE_NO_WINDOW
    subprocess.Popen(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    if on_status:
        on_status("即将重启…")
