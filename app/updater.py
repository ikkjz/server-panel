"""面板在线升级 / 一键更新。

流程：查询 GitHub Release → 比较版本 → 下载 zip → 校验 `.sha256` 与包内 `VERSION`
→ 备份当前安装目录 → 解压覆盖 → 失败自动还原 → 记录 `updates` 表 → 提示重启。

- 仓库 / API 可用环境变量 `PANEL_UPDATE_REPO`、`PANEL_UPDATE_API` 覆盖（测试指向本地 HTTP 服务）；
- 只覆盖源码文件，不动 `data/`、`dist/` 等运行时目录；
- 更新后进程仍是旧代码，需要重启（systemd restart / 看门狗）才生效。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .db import connect
from .system_commands import CommandError

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_REPO = "ikkjz/server-panel"
SKIP_DIRS = {"data", "dist", "__pycache__", ".git", "node_modules", "logs"}
SKIP_SUFFIX = {".pyc", ".pyo"}


def api_base() -> str:
    return (os.getenv("PANEL_UPDATE_API") or "https://api.github.com").rstrip("/")


def repo_name() -> str:
    return (os.getenv("PANEL_UPDATE_REPO") or DEFAULT_REPO).strip()


def updates_dir() -> Path:
    p = DATA_DIR / "updates"
    p.mkdir(parents=True, exist_ok=True)
    return p


def current_version(root: Path | None = None) -> str:
    root = root or ROOT
    try:
        return (Path(root) / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


def parse_version(text: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", text or "")
    return tuple(int(n) for n in nums[:4]) or (0,)


def _init(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at REAL NOT NULL,
            from_version TEXT,
            to_version TEXT,
            status TEXT NOT NULL,
            message TEXT,
            backup_path TEXT,
            username TEXT
        )"""
    )


def update_history(limit: int = 30) -> list[dict[str, Any]]:
    with connect() as conn:
        _init(conn)
        rows = conn.execute("SELECT * FROM updates ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def _record(from_v: str, to_v: str, status: str, message: str, backup: str = "",
            username: str = "") -> None:
    with connect() as conn:
        _init(conn)
        conn.execute(
            "INSERT INTO updates(created_at, from_version, to_version, status, message, backup_path, username) "
            "VALUES(?,?,?,?,?,?,?)",
            (time.time(), from_v, to_v, status, message[:2000], backup, username),
        )


def _fetch_json(url: str, timeout: int = 20) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "ServerPanel-Updater/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise CommandError(f"查询更新失败: HTTP {exc.code}", exc.code) from exc
    except urllib.error.URLError as exc:
        raise CommandError(f"无法连接更新服务: {exc.reason}") from exc


def check_update(root: Path | None = None, api: str | None = None, repo: str | None = None) -> dict[str, Any]:
    root = root or ROOT
    base = (api or api_base()).rstrip("/")
    repo = repo or repo_name()
    cur = current_version(root)
    data = _fetch_json(f"{base}/repos/{repo}/releases/latest")
    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    latest = tag.lstrip("vV")
    assets = []
    for item in data.get("assets", []) or []:
        assets.append({"name": item.get("name", ""), "url": item.get("browser_download_url") or item.get("url", ""),
                       "size": item.get("size", 0)})
    zip_asset = next((a for a in assets if a["name"].endswith(".zip")), None)
    sha_asset = next((a for a in assets if a["name"].endswith(".zip.sha256")), None)
    has_update = bool(latest) and parse_version(latest) > parse_version(cur)
    return {
        "current": cur, "latest": latest, "has_update": has_update,
        "release_url": data.get("html_url", ""), "notes": (data.get("body") or "")[:4000],
        "published_at": data.get("published_at", ""),
        "zip_asset": zip_asset, "sha256_asset": sha_asset, "assets": assets,
    }


def _download(url: str, dest: Path, timeout: int = 120) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "ServerPanel-Updater/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp, dest.open("wb") as out:
            shutil.copyfileobj(resp, out, length=1024 * 1024)
    except urllib.error.URLError as exc:
        raise CommandError(f"下载失败: {exc}") from exc
    return dest


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _backup_root(root: Path, version: str) -> Path:
    target = updates_dir() / f"backup-v{version}-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root)
            if rel.parts and rel.parts[0] in SKIP_DIRS:
                continue
            if path.suffix in SKIP_SUFFIX:
                continue
            z.write(path, rel.as_posix())
    return target


def apply_update(release: dict[str, Any], root: Path | None = None,
                 username: str = "", sha256_url: str | None = None) -> dict[str, Any]:
    """按 check_update() 的结果执行升级。失败会还原备份并抛出异常。"""
    root = Path(root or ROOT).resolve()
    cur = current_version(root)
    latest = str(release.get("latest") or "").lstrip("vV")
    zip_asset = release.get("zip_asset") or {}
    zip_url = zip_asset.get("url") if isinstance(zip_asset, dict) else str(zip_asset or "")
    if not latest or not zip_url:
        raise ValueError("缺少版本号或下载地址")
    if parse_version(latest) <= parse_version(cur):
        return {"status": "up_to_date", "current": cur, "latest": latest}

    work = Path(tempfile.mkdtemp(prefix="panel-update-"))
    try:
        zip_path = _download(zip_url, work / "release.zip")
        # 校验和：优先 release 里的 sha256 资源；否则下载 .zip.sha256 同名文件
        expected = ""
        sha_url = sha256_url or ((release.get("sha256_asset") or {}).get("url") if isinstance(release.get("sha256_asset"), dict) else None)
        if not sha_url:
            sha_url = zip_url + ".sha256"
        try:
            sha_text = _download(sha_url, work / "release.zip.sha256").read_text(encoding="utf-8", errors="replace")
            expected = (sha_text.strip().split() or [""])[0].lower()
        except Exception:
            expected = ""
        actual = _sha256(zip_path)
        if expected and actual != expected:
            raise CommandError(f"更新包校验失败：期望 {expected[:16]}…，实际 {actual[:16]}…")
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            version_member = next((n for n in names if n.endswith("/VERSION") or n == "VERSION"), None)
            if not version_member:
                raise CommandError("更新包内缺少 VERSION 文件")
            pkg_version = z.read(version_member).decode("utf-8").strip()
            if pkg_version != latest:
                raise CommandError(f"更新包版本 {pkg_version} 与发布版本 {latest} 不一致")
            z.extractall(work / "extract")
        top = work / "extract"
        entries = list(top.iterdir())
        src = entries[0] if len(entries) == 1 and entries[0].is_dir() else top

        backup = _backup_root(root, cur)
        copied = 0
        try:
            for path in sorted(src.rglob("*")):
                if not path.is_file():
                    continue
                rel = path.relative_to(src)
                if rel.parts and rel.parts[0] in SKIP_DIRS:
                    continue
                dest = root / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
                copied += 1
        except Exception:
            _restore_backup(backup, root)
            _record(cur, latest, "rolled_back", "写入失败，已还原备份", str(backup), username)
            raise
        _record(cur, latest, "success", f"更新 {cur} → {latest}，写入 {copied} 个文件；需要重启面板生效",
                str(backup), username)
        return {"status": "updated", "from": cur, "to": latest, "files": copied,
                "backup": str(backup), "restart_required": True}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _restore_backup(backup: Path, root: Path) -> None:
    with zipfile.ZipFile(backup) as z:
        z.extractall(root)


def restore_backup(backup_path: str, root: Path | None = None, username: str = "") -> dict[str, Any]:
    root = Path(root or ROOT).resolve()
    backup = Path(backup_path)
    if not backup.is_file() or backup.parent != updates_dir().resolve():
        raise FileNotFoundError("备份文件不存在")
    _restore_backup(backup, root)
    _record(current_version(root), current_version(root), "restored", f"手动还原 {backup.name}", str(backup), username)
    return {"restored": str(backup), "restart_required": True}
