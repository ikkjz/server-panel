from __future__ import annotations

import os
import shutil

try:  # Linux/macOS 自带 pwd/grp；Windows 开发机上没有，退回数字 uid/gid。
    import grp
    import pwd
except ImportError:  # pragma: no cover - 仅 Windows 开发环境
    grp = None
    pwd = None
from pathlib import Path
from typing import Any

from .config import DATA_DIR, FILE_ROOT

TRASH_ROOT = DATA_DIR / "trash"


class PathForbidden(PermissionError):
    pass


def safe_resolve(path: str | None = None, must_exist: bool = False) -> Path:
    root = FILE_ROOT.resolve()
    raw = (path or "").strip()
    p = Path(raw)
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    try:
        p.relative_to(root)
    except ValueError as exc:
        raise PathForbidden("路径越界，禁止访问文件根目录之外") from exc
    if must_exist and not p.exists():
        raise FileNotFoundError("路径不存在")
    return p


def file_stat(p: Path) -> dict[str, Any]:
    st = p.stat()
    if pwd is not None:
        try:
            owner = pwd.getpwuid(st.st_uid).pw_name
        except KeyError:
            owner = str(st.st_uid)
    else:
        owner = str(getattr(st, "st_uid", 0))
    if grp is not None:
        try:
            group = grp.getgrgid(st.st_gid).gr_name
        except KeyError:
            group = str(st.st_gid)
    else:
        group = str(getattr(st, "st_gid", 0))
    return {
        "name": p.name,
        "path": str(p),
        "is_dir": p.is_dir(),
        "size": st.st_size,
        "mtime": st.st_mtime,
        "mode": oct(st.st_mode & 0o7777),
        "owner": owner,
        "group": group,
    }


def list_directory(path: str | None) -> dict[str, Any]:
    p = safe_resolve(path, must_exist=True)
    if not p.is_dir():
        raise NotADirectoryError("不是目录")
    items = []
    for child in sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower())):
        try:
            items.append(file_stat(child))
        except OSError:
            continue
    return {"path": str(p), "items": items}


def read_file(path: str) -> dict[str, Any]:
    p = safe_resolve(path, must_exist=True)
    if p.is_dir():
        raise IsADirectoryError("不能读取目录")
    if p.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("文件超过 20MB，请使用下载功能")
    return {"path": str(p), "content": p.read_text(encoding="utf-8", errors="replace")}


def _enforce_vhost_quota(p: Path, extra_bytes: int) -> None:
    """虚拟主机磁盘配额：写入/上传前检查（在 hosts 模块可用时生效，避免循环导入）。"""
    try:
        from . import hosts
    except Exception:
        return
    try:
        hosts.enforce_quota(str(p), extra_bytes)
    except PermissionError:
        raise
    except Exception:
        return


def write_file(path: str, content: str) -> dict[str, Any]:
    p = safe_resolve(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    _enforce_vhost_quota(p, len(content.encode("utf-8")))
    p.write_text(content, encoding="utf-8")
    return file_stat(p)


def upload_file(path: str, data: bytes) -> dict[str, Any]:
    p = safe_resolve(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if len(data) > 100 * 1024 * 1024:
        raise ValueError("上传文件不能超过 100MB")
    _enforce_vhost_quota(p, len(data))
    p.write_bytes(data)
    return file_stat(p)


def make_directory(path: str) -> dict[str, Any]:
    p = safe_resolve(path)
    p.mkdir(parents=True, exist_ok=True)
    return file_stat(p)


def delete_path(path: str) -> dict[str, Any]:
    return trash_path(path)


def _unique_destination(dest: Path) -> Path:
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    for i in range(1, 1000):
        candidate = dest.with_name(f"{stem}-{i}{suffix}")
        if not candidate.exists():
            return candidate
    raise ValueError("目标目录存在过多同名文件")


def move_path(source: str, target: str) -> dict[str, Any]:
    src = safe_resolve(source, must_exist=True)
    dst = safe_resolve(target)
    if src == FILE_ROOT.resolve():
        raise ValueError("不能移动文件根目录")
    if dst.is_dir():
        dst = dst / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst = _unique_destination(dst)
    if dst == src:
        raise ValueError("源路径和目标路径相同")
    try:
        dst.resolve().relative_to(src.resolve())
        raise ValueError("不能把目录移动到自身内部")
    except ValueError as exc:
        if "自身内部" in str(exc):
            raise
    shutil.move(str(src), str(dst))
    return file_stat(dst)


def copy_path(source: str, target: str) -> dict[str, Any]:
    src = safe_resolve(source, must_exist=True)
    dst = safe_resolve(target)
    if dst.is_dir():
        dst = dst / src.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst = _unique_destination(dst)
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return file_stat(dst)


def chmod_path(path: str, mode: str | int) -> dict[str, Any]:
    p = safe_resolve(path, must_exist=True)
    try:
        if isinstance(mode, int):
            value = mode
        else:
            text = str(mode).strip().removeprefix("0o")
            value = int(text, 8)
    except (TypeError, ValueError) as exc:
        raise ValueError("权限必须是八进制数字，例如 755 或 0644") from exc
    if not 0 <= value <= 0o7777:
        raise ValueError("权限超出 0000-7777")
    os.chmod(p, value)
    return file_stat(p)


def archive_paths(paths: list[str], archive_name: str) -> dict[str, Any]:
    import tarfile
    import zipfile

    if not paths:
        raise ValueError("请选择要压缩的路径")
    name = Path(archive_name or "archive.zip").name
    lower = name.lower()
    is_tar = lower.endswith((".tar.gz", ".tgz", ".tar"))
    if not is_tar and not lower.endswith(".zip"):
        name += ".zip"
    target = safe_resolve(name)
    if target.exists():
        target = _unique_destination(target)
    root = FILE_ROOT.resolve()

    def arc_for(p: Path) -> str:
        p = p.resolve()
        return str(p.relative_to(root)) if p.is_relative_to(root) else p.name

    if is_tar:
        mode = "w:gz" if lower.endswith((".tar.gz", ".tgz")) else "w"
        with tarfile.open(target, mode) as tf:
            for raw in paths:
                p = safe_resolve(raw, must_exist=True)
                tf.add(p, arcname=arc_for(p), recursive=True)
    else:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for raw in paths:
                p = safe_resolve(raw, must_exist=True)
                zf.write(p, arc_for(p))
    return file_stat(target)


def extract_archive(archive: str, destination: str) -> dict[str, Any]:
    import tarfile
    import zipfile

    src = safe_resolve(archive, must_exist=True)
    dst = safe_resolve(destination)
    if not src.is_file():
        raise ValueError("压缩包不存在")
    dst.mkdir(parents=True, exist_ok=True)
    dst_resolved = dst.resolve()
    lower = src.name.lower()

    if lower.endswith(".zip"):
        with zipfile.ZipFile(src) as zf:
            names = zf.namelist()
            for info in zf.infolist():
                member = (dst / info.filename).resolve()
                if not member.is_relative_to(dst_resolved):
                    raise ValueError(f"压缩包包含越界路径: {info.filename}")
            zf.extractall(dst)
        return {"path": str(dst), "extracted": len(names)}

    if not lower.endswith((".tar", ".tar.gz", ".tgz", ".gz")):
        raise ValueError("当前仅支持 .zip/.tar/.tar.gz/.tgz 压缩包")
    mode = "r:gz" if lower.endswith((".tar.gz", ".tgz", ".gz")) else "r:"
    with tarfile.open(src, mode) as tf:
        members = tf.getmembers()
        for member in members:
            target = (dst / member.name).resolve()
            if not target.is_relative_to(dst_resolved):
                raise ValueError(f"压缩包包含越界路径: {member.name}")
            if member.issym() or member.islnk():
                link_target = (dst / member.linkname).resolve()
                if not link_target.is_relative_to(dst_resolved):
                    raise ValueError(f"压缩包包含越界软/硬链接: {member.name}")
        tf.extractall(dst)
    return {"path": str(dst), "extracted": len(members)}


def trash_path(path: str) -> dict[str, Any]:
    import json
    import time

    p = safe_resolve(path)
    if p == FILE_ROOT.resolve():
        raise ValueError("不能删除文件根目录")
    if not p.exists():
        raise FileNotFoundError("路径不存在")
    TRASH_ROOT.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    trash_id = f"{stamp}-{os.getpid()}-{int(time.time()*1000)%100000}"
    folder = TRASH_ROOT / trash_id
    folder.mkdir()
    target = folder / p.name
    shutil.move(str(p), str(target))
    meta = {"id": trash_id, "original": str(p), "trash_path": str(target), "deleted_at": time.time()}
    (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def list_trash() -> list[dict[str, Any]]:
    import json

    if not TRASH_ROOT.exists():
        return []
    items = []
    for folder in sorted(TRASH_ROOT.iterdir(), reverse=True):
        meta_file = folder / "meta.json"
        if not meta_file.is_file():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["exists"] = Path(meta.get("trash_path", "")).exists()
            items.append(meta)
        except (json.JSONDecodeError, OSError):
            continue
    return items


def restore_trash(trash_id: str) -> dict[str, Any]:
    import json

    folder = TRASH_ROOT / Path(trash_id).name
    meta_file = folder / "meta.json"
    if not meta_file.is_file():
        raise FileNotFoundError("回收站记录不存在")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    original = Path(meta["original"]).resolve()
    if not original.is_relative_to(FILE_ROOT.resolve()):
        raise PermissionError("回收站原始路径不在文件根目录内，拒绝恢复")
    src = Path(meta["trash_path"])
    if not src.exists():
        raise FileNotFoundError("回收站文件已不存在")
    dst = Path(meta["original"])
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst = _unique_destination(dst)
    shutil.move(str(src), str(dst))
    shutil.rmtree(folder, ignore_errors=True)
    return {"restored": str(dst)}


def permanent_delete_trash(trash_id: str) -> dict[str, Any]:
    folder = TRASH_ROOT / Path(trash_id).name
    if not folder.is_dir():
        raise FileNotFoundError("回收站记录不存在")
    shutil.rmtree(folder)
    return {"permanently_deleted": trash_id}
