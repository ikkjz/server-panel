from __future__ import annotations

import os
import sqlite3
import tarfile
import time
from pathlib import Path

from .config import BACKUP_DIR, DB_PATH, FILE_ROOT
from .db import add_backup_record, delete_backup_record, list_backup_records


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def create_files_backup(paths: list[str], note: str = "") -> dict:
    if not paths:
        raise ValueError("请选择至少一个备份路径")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"files-{_stamp()}.tar.gz"
    target = BACKUP_DIR / filename
    if target.exists():
        filename = f"files-{_stamp()}-{int(time.time()*1000)}.tar.gz"
        target = BACKUP_DIR / filename
    added = []
    allow_system = os.getenv("PANEL_ALLOW_SYSTEM_BACKUP_PATHS", "0") == "1"
    root = FILE_ROOT.resolve()
    with tarfile.open(target, "w:gz") as tar:
        for raw in paths:
            p = Path(raw)
            if not p.is_absolute():
                p = root / p
            p = p.resolve()
            if not allow_system and not str(p).startswith(str(root)):
                raise PermissionError(f"默认只允许备份文件根目录内路径；系统路径需显式开启 PANEL_ALLOW_SYSTEM_BACKUP_PATHS: {p}")
            if not p.exists():
                raise FileNotFoundError(f"备份路径不存在: {p}")
            tar.add(p, arcname=str(p).lstrip("/"))
            added.append(str(p))
    add_backup_record(filename, "files", target.stat().st_size, ";".join(added), note)
    return {"filename": filename, "size": target.stat().st_size, "paths": added, "note": note, "created_at": target.stat().st_mtime}


def create_database_backup() -> dict:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"database-{_stamp()}.sqlite"
    target = BACKUP_DIR / filename
    if target.exists():
        filename = f"database-{_stamp()}-{int(time.time() * 1000)}.sqlite"
        target = BACKUP_DIR / filename
    source = sqlite3.connect(str(DB_PATH))
    destination = sqlite3.connect(str(target))
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()
    add_backup_record(filename, "database", target.stat().st_size, str(DB_PATH), "SQLite 在线一致性备份")
    return {"filename": filename, "size": target.stat().st_size, "paths": [str(DB_PATH)], "note": "SQLite 在线一致性备份", "created_at": target.stat().st_mtime}


def list_backups() -> list[dict]:
    records = list_backup_records()
    for row in records:
        p = BACKUP_DIR / row["filename"]
        row["exists"] = p.is_file()
        if p.exists():
            row["actual_size"] = p.stat().st_size
    return records


def backup_file_path(filename: str) -> Path:
    p = (BACKUP_DIR / filename).resolve()
    if p.parent != BACKUP_DIR.resolve() or not p.is_file():
        raise FileNotFoundError("备份文件不存在")
    return p


def delete_backup(filename: str) -> None:
    p = backup_file_path(filename)
    p.unlink()
    delete_backup_record(filename)
