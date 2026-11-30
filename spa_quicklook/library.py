"""Season data library: covenants, operators, their covenants and traits.

The bundled copy is ``spa_quicklook/data/covenants_operators_regulation.json``.
When a season changes covenants/traits before a new app release, the repository
copy is newer; the app downloads it into the user directory and uses it instead
of the bundled one.  ``_meta.dataVersion`` decides which copy wins.

The check and the download go through the same proxy as the app updater.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import DATA_DIR, ensure_user_dir
from .updater import fetch_bytes, repo_slug, version_tuple

LIBRARY_FILE = "covenants_operators_regulation.json"
USER_FILE = "library.json"
REMOTE_DIR = "spa_quicklook/data"

# Bump this when the bundled json changes so shipped builds and the repo agree.
META_KEY = "dataVersion"


@dataclass(frozen=True)
class LibraryInfo:
    version: str
    source: str  # "bundled" | "user"
    path: Path
    operators: int
    covenants: int

    @property
    def label(self) -> str:
        where = "已更新" if self.source == "user" else "内置"
        return f"{self.version} · 干员 {self.operators} · 盟约 {self.covenants}（{where}）"


def bundled_path() -> Path:
    return DATA_DIR / LIBRARY_FILE


def user_path() -> Path:
    return ensure_user_dir() / USER_FILE


def version_of(data: dict[str, Any]) -> str:
    meta = data.get("_meta") or {}
    return str(meta.get(META_KEY) or meta.get("version") or "")


def is_valid(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and isinstance(data.get("covenants"), list)
        and bool(data["covenants"])
        and isinstance(data.get("operators"), list)
        and bool(data["operators"])
    )


def read_payload(path: Path | str) -> dict[str, Any] | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return None
    return data if is_valid(data) else None


def parse_payload(raw: bytes) -> dict[str, Any] | None:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        return None
    return data if is_valid(data) else None


def _info(data: dict[str, Any], source: str, path: Path | str) -> LibraryInfo:
    return LibraryInfo(
        version=version_of(data) or "?",
        source=source,
        path=Path(path),
        operators=len(data.get("operators") or []),
        covenants=len(data.get("covenants") or []),
    )


def active(
    bundled: Path | str | None = None,
    user: Path | str | None = None,
) -> tuple[dict[str, Any], LibraryInfo]:
    """Return the payload to use: the user copy when it is strictly newer."""
    bpath = Path(bundled) if bundled is not None else bundled_path()
    upath = Path(user) if user is not None else user_path()
    bundled_data = read_payload(bpath) if bpath.is_file() else None
    user_data = read_payload(upath) if upath.is_file() else None
    if user_data is not None and (
        bundled_data is None
        or version_tuple(version_of(user_data)) > version_tuple(version_of(bundled_data))
    ):
        return user_data, _info(user_data, "user", upath)
    if bundled_data is None:
        raise RuntimeError(f"资料库不可用：{bpath}")
    return bundled_data, _info(bundled_data, "bundled", bpath)


def remote_url() -> str:
    return f"https://raw.githubusercontent.com/{repo_slug()}/main/{REMOTE_DIR}/{LIBRARY_FILE}"


def api_url() -> str:
    return f"https://api.github.com/repos/{repo_slug()}/contents/{REMOTE_DIR}/{LIBRARY_FILE}?ref=main"


def _fetch_via_api(proxy: str | None) -> bytes:
    """Contents API is reachable in places where raw.githubusercontent is not."""
    info = json.loads(fetch_bytes(api_url(), timeout=30, proxy=proxy).decode("utf-8"))
    if not isinstance(info, dict) or info.get("encoding") != "base64" or not info.get("content"):
        raise ValueError("GitHub API 返回的内容不完整（文件可能超过 1 MB）")
    return base64.b64decode(info["content"])


def check_remote(proxy: str | None = None) -> dict[str, Any] | None:
    """Fetch the repository copy. Returns None when it is missing/invalid."""
    try:
        return parse_payload(_fetch_via_api(proxy))
    except Exception:
        return parse_payload(fetch_bytes(remote_url(), timeout=30, proxy=proxy))


def has_update(remote: dict[str, Any], current_version: str) -> bool:
    return version_tuple(version_of(remote)) > version_tuple(current_version)


def install(data: dict[str, Any], path: Path | str | None = None) -> LibraryInfo:
    """Write a validated payload as the user copy (atomic replace)."""
    if not is_valid(data):
        raise ValueError("资料库内容不完整（缺 covenants / operators）")
    target = Path(path) if path is not None else user_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return _info(data, "user", target)


def remove_user_copy(path: Path | str | None = None) -> None:
    target = Path(path) if path is not None else user_path()
    try:
        target.unlink()
    except FileNotFoundError:
        pass
