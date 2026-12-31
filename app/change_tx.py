"""变更事务：为会改动真实系统的操作提供“快照 + 失败自动回滚 + 手动回滚”。

设计取舍：
- 撤销步骤是可序列化的 JSON 列表（文件恢复/删除、软链、crontab 恢复、命令），
  因此面板重启后仍能对历史事务执行手动回滚；
- 事务只记录“能否撤销”，不做分布式事务，也不承诺跨系统原子性；
- 命令类撤销（systemctl/ufw）依赖外部命令成功执行，失败会如实记录在事务消息里。
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from .config import BACKUP_DIR
from .db import add_change_tx, finish_change_tx, get_change_tx
from .system_commands import CommandError, run_command

TX_DIR = BACKUP_DIR / "tx"


def _tx_dir() -> Path:
    TX_DIR.mkdir(parents=True, exist_ok=True)
    return TX_DIR


def snapshot_file(path: str | Path, label: str = "") -> dict[str, Any]:
    """为文件生成一个可撤销操作：文件存在则备份内容，不存在则撤销时删除。"""
    target = Path(path)
    if target.exists():
        dest = _tx_dir() / (
            f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{time.time_ns() % 1_000_000}-{target.name}"
        )
        shutil.copy2(target, dest)
        return {"type": "file_restore", "backup": str(dest), "target": str(target), "label": label or str(target)}
    return {"type": "file_restore", "backup": None, "target": str(target), "label": label or str(target)}


def file_delete_op(path: str | Path, label: str = "") -> dict[str, Any]:
    return {"type": "file_delete", "target": str(path), "label": label or str(path)}


def symlink_op(link: str | Path, target: str | Path) -> dict[str, Any]:
    return {"type": "symlink", "link": str(link), "target": str(target)}


def command_op(argv: list[str], label: str = "", allow_fail: bool = True) -> dict[str, Any]:
    return {"type": "command", "argv": [str(x) for x in argv], "label": label or " ".join(argv), "allow_fail": allow_fail}


def crontab_op(content: str | None, label: str = "恢复 crontab") -> dict[str, Any]:
    return {"type": "crontab_restore", "content": content, "label": label}


def note_op(text: str) -> dict[str, Any]:
    return {"type": "note", "text": text, "label": text}


def _apply_op(op: dict[str, Any]) -> dict[str, Any]:
    kind = op.get("type")
    label = op.get("label", kind)
    try:
        if kind == "file_restore":
            target = Path(op["target"])
            backup = op.get("backup")
            if backup:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup, target)
                detail = f"已恢复 {target}"
            else:
                target.unlink(missing_ok=True)
                detail = f"已删除新建的 {target}"
            return {"op": kind, "label": label, "ok": True, "detail": detail}
        if kind in {"file_delete", "unlink"}:
            target = Path(op["target"])
            if target.is_symlink() or target.is_file():
                target.unlink(missing_ok=True)
            return {"op": kind, "label": label, "ok": True, "detail": f"已删除 {target}"}
        if kind == "symlink":
            link, target = Path(op["link"]), Path(op["target"])
            link.unlink(missing_ok=True)
            link.symlink_to(target)
            return {"op": kind, "label": label, "ok": True, "detail": f"已重建软链 {link}"}
        if kind == "crontab_restore":
            content = op.get("content")
            if content:
                tmp = Path(tempfile.gettempdir()) / f"panel-cron-undo-{os.getpid()}-{time.time_ns()}"
                tmp.write_text(content, encoding="utf-8")
                try:
                    result = run_command(["crontab", str(tmp)], timeout=10)
                finally:
                    tmp.unlink(missing_ok=True)
                if result["code"] != 0:
                    raise CommandError(result["stderr"].strip() or "恢复 crontab 失败", result["code"])
                return {"op": kind, "label": label, "ok": True, "detail": "crontab 已恢复为操作前内容"}
            result = run_command(["crontab", "-r"], timeout=10)
            return {"op": kind, "label": label, "ok": True, "detail": "已清空 crontab（操作前不存在）"}
        if kind == "command":
            argv = [str(x) for x in op.get("argv", [])]
            if not argv:
                return {"op": kind, "label": label, "ok": False, "detail": "空命令"}
            result = run_command(argv, timeout=30)
            ok = result["code"] == 0
            detail = (result["stdout"] + result["stderr"]).strip()[:500] or f"exit {result['code']}"
            return {"op": kind, "label": label, "ok": ok, "detail": detail}
        if kind == "sqlite_restore":
            import sqlite3

            backup = Path(op["backup"])
            if not backup.is_file():
                raise FileNotFoundError(f"回滚用的数据库快照不存在: {backup}")
            from .config import DB_PATH

            src = sqlite3.connect(str(backup))
            dst = sqlite3.connect(str(DB_PATH), timeout=30)
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            return {"op": kind, "label": label, "ok": True, "detail": f"已用 {backup.name} 回滚数据库"}
        if kind == "note":
            return {"op": kind, "label": label, "ok": True, "detail": op.get("text", "无法自动回滚，仅记录")}
        return {"op": str(kind), "label": label, "ok": False, "detail": "未知的撤销步骤"}
    except Exception as exc:  # 撤销失败要如实返回，不能吞掉
        return {"op": str(kind), "label": label, "ok": False, "detail": str(exc)[:500]}


def perform_undo(ops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """逆序执行撤销步骤；某一步失败也会继续执行剩余步骤。"""
    results = []
    for op in reversed(ops or []):
        results.append(_apply_op(op))
    return results


def run_tx(action: str, target: str, snapshot: dict[str, Any], undo: list[dict[str, Any]],
           do: Callable[[], Any], user: dict[str, Any] | None = None,
           message: str = "") -> Any:
    """执行 do()；失败时自动逆序回滚，并把事务写入 change_tx 表。"""
    tx_id = add_change_tx(action, target, user, snapshot, undo)
    try:
        result = do()
    except Exception as exc:
        undo_results = perform_undo(undo)
        all_ok = all(r.get("ok") for r in undo_results)
        finish_change_tx(
            tx_id, "rolled_back" if all_ok else "failed",
            f"操作失败：{exc}；自动回滚：{json.dumps(undo_results, ensure_ascii=False)[:1500]}",
        )
        raise
    finish_change_tx(tx_id, "committed", message)
    return result


def manual_rollback(tx_id: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    tx = get_change_tx(tx_id)
    if not tx:
        raise FileNotFoundError("事务不存在")
    if tx["status"] != "committed":
        raise ValueError("只有已提交（committed）的事务可以手动回滚")
    ops = tx.get("undo") or []
    if not ops:
        raise ValueError("该事务没有可用的撤销步骤")
    results = perform_undo(ops)
    ok = all(r.get("ok") for r in results)
    finish_change_tx(
        tx_id, "rolled_back" if ok else "failed",
        f"手动回滚（{str((user or {}).get('username', ''))}）：{json.dumps(results, ensure_ascii=False)[:1500]}",
    )
    return {"id": tx_id, "rolled_back": ok, "results": results}
