from __future__ import annotations

import gzip
import hashlib
import json
import shutil
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path
from typing import Any

from . import backup_crypto, backups, files
from .config import BACKUP_DIR, DB_PATH
from .db import (
    add_backup_record, add_restore_report, delete_backup_record,
    list_backup_records, mark_backup_checked, update_backup_verify,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def verify_backup(filename: str) -> dict[str, Any]:
    original = backups.backup_file_path(filename)
    p = original
    decrypted_tmp: Path | None = None
    if original.name.endswith('.enc'):
        decrypted_tmp = backup_crypto.decrypt_file(original)
        p = decrypted_tmp
    digest = sha256_file(original)
    kind = 'unknown'
    try:
        with p.open('rb') as f:
            magic = f.read(4096)
        if magic.startswith(b'\x1f\x8b'):
            try:
                with tarfile.open(p, 'r:gz') as tf:
                    members = tf.getmembers()
                    if not members:
                        raise ValueError('压缩包为空')
                kind = 'files'
                status = 'ok'
                message = f'gzip/tar 可读取，{len(members)} 个条目'
            except (tarfile.TarError, OSError):
                with gzip.open(p, 'rt', encoding='utf-8', errors='replace') as gf:
                    text_head = gf.read(4096)
                if not any(marker in text_head for marker in ('MySQL dump', 'PostgreSQL database dump', '-- MySQL')):
                    raise ValueError('gzip 文件既不是有效 tar 备份，也不是可识别 SQL 转储')
                kind = 'sql'
                status = 'ok'
                message = 'gzip SQL 转储文件头可识别；未执行数据库级恢复校验'
        elif magic.startswith(b'SQLite format 3'):
            conn = sqlite3.connect(str(p))
            try:
                row = conn.execute('PRAGMA integrity_check').fetchone()
                if not row or row[0] != 'ok':
                    raise ValueError(f'SQLite 完整性检查失败: {row}')
            finally:
                conn.close()
            kind = 'database'
            status = 'ok'
            message = 'SQLite integrity_check=ok'
        elif magic.startswith(b'REDIS'):
            kind = 'redis'
            status = 'ok'
            message = 'Redis RDB 文件头可识别；未执行 Redis 恢复校验'
        elif any(marker in magic.decode('utf-8', errors='replace') for marker in ('PostgreSQL database dump', 'MySQL dump', '-- PostgreSQL')):
            kind = 'sql'
            status = 'ok'
            message = 'SQL 转储文件头可识别；未执行数据库级恢复校验'
        else:
            status = 'invalid'
            message = '无法识别的备份文件格式'
    except Exception as exc:
        status = 'invalid'
        message = str(exc)
    update_backup_verify(filename, status, digest)
    result = {'filename': filename, 'sha256': digest, 'status': status, 'message': message, 'kind': kind, 'size': original.stat().st_size}
    if decrypted_tmp:
        decrypted_tmp.unlink(missing_ok=True)
    return result


def drill_backup(filename: str) -> dict[str, Any]:
    """Read-only local restore drill: decrypt/read and inspect structure, never overwrite files."""
    verify_result = verify_backup(filename)
    if verify_result["status"] != "ok":
        raise ValueError(f"备份校验失败，不能进行恢复演练: {verify_result['message']}")
    original = backups.backup_file_path(filename)
    p = original
    tmp: Path | None = None
    if original.name.endswith(".enc"):
        tmp = backup_crypto.decrypt_file(original)
        p = tmp
    detail: dict[str, Any] = {"entries": 0, "checks": []}
    try:
        if verify_result["kind"] == "files":
            with tarfile.open(p, "r:gz") as tf:
                members = tf.getmembers()
                detail["entries"] = len(members)
                detail["checks"].append(f"tar/gzip 可读，{len(members)} 个条目")
                bad = [m.name for m in members if m.name.startswith("/") or ".." in Path(m.name).parts]
                if bad:
                    raise ValueError(f"发现可疑越界路径: {bad[:3]}")
                detail["checks"].append("未发现绝对路径或上级目录跳转成员")
        elif verify_result["kind"] == "database":
            conn = sqlite3.connect(str(p))
            try:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                if not row or row[0] != "ok":
                    raise ValueError(f"SQLite 完整性检查失败: {row}")
                tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
                detail["tables"] = tables
                detail["checks"].append(f"SQLite integrity_check=ok，{tables} 张表")
            finally:
                conn.close()
        else:
            detail["checks"].append("SQL/Redis 备份仅完成文件头与解密读取检查；未执行真实数据库恢复")
        detail["restore_ready"] = True
        detail["note"] = "演练为只读结构检查，不代表已在真实数据库或目标目录完成恢复。"
        return {"filename": filename, "verify": verify_result, "drill": detail}
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def _same_backup_family(row_kind: str, requested: str) -> bool:
    row_kind = (row_kind or '').lower()
    requested = (requested or '').lower()
    if requested == 'files':
        return row_kind in {'files', 'pre-restore'}
    if requested in {'database', 'db', 'sqlite'}:
        return row_kind in {'database', 'sqlite', 'mysql', 'postgresql', 'redis', 'sql'}
    return row_kind == requested


def _period_key(created_at: float, period: str) -> str:
    local = time.localtime(created_at)
    if period == 'weekly':
        iso = time.strftime('%G-W%V', local)
        return iso
    return time.strftime('%Y-%m', local)


def apply_retention(kind: str, keep: int, days: int = 0,
                    weekly: int = 0, monthly: int = 0) -> dict[str, Any]:
    keep = max(1, int(keep))
    days = max(0, int(days or 0))
    weekly = max(0, int(weekly or 0))
    monthly = max(0, int(monthly or 0))
    cutoff = time.time() - days * 86400 if days else 0
    all_records = [r for r in list_backup_records() if _same_backup_family(r['kind'], kind)]
    expired = []
    fresh = []
    for row in all_records:
        if days and row['created_at'] < cutoff:
            expired.append(row)
        else:
            fresh.append(row)
    fresh.sort(key=lambda r: r['created_at'], reverse=True)
    protected = {r['filename'] for r in fresh[:keep]}
    period_counts = {'weekly': 0, 'monthly': 0}
    period_added = {'weekly': 0, 'monthly': 0}
    for period, limit in (('weekly', weekly), ('monthly', monthly)):
        if limit <= 0:
            continue
        groups: dict[str, list[dict[str, Any]]] = {}
        for row in fresh:
            groups.setdefault(_period_key(row['created_at'], period), []).append(row)
        for rows in groups.values():
            rows.sort(key=lambda r: r['created_at'], reverse=True)
            for row in rows[:limit]:
                period_counts[period] += 1
                if row['filename'] not in protected:
                    period_added[period] += 1
                protected.add(row['filename'])
    removed = []
    removable = expired + [r for r in fresh if r['filename'] not in protected]
    for row in removable:
        try:
            backups.delete_backup(row['filename'])
        except FileNotFoundError:
            pass
        delete_backup_record(row['filename'])
        removed.append(row['filename'])
    return {
        'removed': removed,
        'removed_count': len(removed),
        'kept': len(protected),
        'expired_days': len(expired),
        'days': days,
        'keep': keep,
        'weekly': weekly,
        'monthly': monthly,
        'period_selected': period_counts,
        'period_added': period_added,
    }


def inspect_backups() -> dict[str, Any]:
    items = []
    ok = invalid = missing = 0
    for row in list_backup_records():
        filename = row['filename']
        path = BACKUP_DIR / filename
        if not path.is_file():
            mark_backup_checked(filename, 'missing', '')
            missing += 1
            items.append({'filename': filename, 'status': 'missing', 'message': '文件不存在'})
            continue
        result = verify_backup(filename)
        items.append(result)
        if result['status'] == 'ok':
            ok += 1
        else:
            invalid += 1
    return {'total': len(items), 'ok': ok, 'invalid': invalid, 'missing': missing, 'items': items}


def _validate_tar_members(tf: tarfile.TarFile, dest: Path) -> int:
    dest_resolved = dest.resolve()
    count = 0
    for member in tf.getmembers():
        target = (dest / member.name).resolve()
        if not target.is_relative_to(dest_resolved):
            raise ValueError(f'备份包含越界路径: {member.name}')
        if member.issym() or member.islnk():
            link_target = (dest / member.linkname).resolve()
            if not link_target.is_relative_to(dest_resolved):
                raise ValueError(f'备份包含越界链接: {member.name}')
        count += 1
    return count


def _snapshot_destination(dest: Path) -> str | None:
    if not dest.exists() or not any(dest.iterdir()):
        return None
    stamp = time.strftime('%Y%m%d-%H%M%S')
    name = f'pre-restore-{stamp}.tar.gz'
    target = BACKUP_DIR / name
    with tarfile.open(target, 'w:gz') as tf:
        tf.add(dest, arcname=dest.name)
    add_backup_record(name, 'pre-restore', target.stat().st_size, str(dest), '恢复前自动快照')
    return name


def preview_restore_files(filename: str, destination: str, limit: int = 500) -> dict[str, Any]:
    original = backups.backup_file_path(filename)
    p = original
    tmp: Path | None = None
    if original.name.endswith('.enc'):
        tmp = backup_crypto.decrypt_file(original)
        p = tmp
    try:
        dest = files.safe_resolve(destination)
        items = []
        added = changed = unchanged = 0
        with tarfile.open(p, 'r:gz') as tf:
            _validate_tar_members(tf, dest)
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                target = (dest / member.name).resolve()
                if not target.is_relative_to(dest.resolve()):
                    raise ValueError(f'备份包含越界路径: {member.name}')
                existing = target.exists()
                if not existing:
                    status = 'added'
                    added += 1
                else:
                    extracted = tf.extractfile(member)
                    current = target.read_bytes()
                    backup_bytes = extracted.read() if extracted else b''
                    if current == backup_bytes:
                        status = 'unchanged'
                        unchanged += 1
                    else:
                        status = 'changed'
                        changed += 1
                items.append({
                    'path': member.name, 'status': status, 'size': member.size,
                    'existing': existing,
                })
                if len(items) >= min(max(limit, 50), 2000):
                    break
        return {
            'filename': filename, 'destination': str(dest),
            'added': added, 'changed': changed, 'unchanged': unchanged,
            'items': items, 'note': '预览不会写入或覆盖文件；实际恢复仍会先尝试生成恢复前快照。',
        }
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def restore_files_backup(filename: str, destination: str,
                         user: dict[str, Any] | None = None) -> dict[str, Any]:
    original = backups.backup_file_path(filename)
    p = original
    decrypted_tmp: Path | None = None
    if original.name.endswith('.enc'):
        decrypted_tmp = backup_crypto.decrypt_file(original)
        p = decrypted_tmp
    try:
        result = verify_backup(filename)
        if result['status'] != 'ok':
            raise ValueError(f'备份校验失败: {result["message"]}')
        if result['kind'] != 'files':
            raise ValueError('该接口仅恢复文件备份；数据库备份请使用暂存副本与手动恢复流程')
        dest = files.safe_resolve(destination)
        dest.mkdir(parents=True, exist_ok=True)
        snapshot = _snapshot_destination(dest)
        with tarfile.open(p, 'r:gz') as tf:
            count = _validate_tar_members(tf, dest)
            tf.extractall(dest)
        total_bytes = 0
        for child in dest.rglob('*'):
            if child.is_file():
                try:
                    total_bytes += child.stat().st_size
                except OSError:
                    pass
        report = {
            'restored': filename, 'destination': str(dest), 'entries': count,
            'bytes': total_bytes, 'pre_restore_snapshot': snapshot,
        }
        report_id = add_restore_report(
            'files', filename, str(dest), 'success', count, total_bytes,
            snapshot or '', '文件恢复完成', report,
        )
        report['report_id'] = report_id
        return report
    finally:
        if decrypted_tmp:
            decrypted_tmp.unlink(missing_ok=True)


def _materialize_backup(filename: str) -> tuple[Path, Any]:
    """返回可读取的本地文件路径与清理函数（加密备份会解密到临时文件）。"""
    original = backups.backup_file_path(filename)
    if original.name.endswith('.enc'):
        tmp = backup_crypto.decrypt_file(original)
        return tmp, lambda: tmp.unlink(missing_ok=True)
    return original, lambda: None


def _sqlite_copy_into(src_path: Path, dst_path: Path) -> None:
    """用 sqlite3 在线 backup API 把一个库的内容复制到另一个库。"""
    src = sqlite3.connect(str(src_path))
    dst = sqlite3.connect(str(dst_path), timeout=30)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def automatic_restore_sqlite(filename: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    """在线自动替换恢复 SQLite 面板库：恢复前快照 → backup API 覆盖 → 完整性校验，失败自动回滚。

    注意：恢复会把面板库整体换成备份时刻的内容，因此恢复成功后的审计/事务/恢复报告记录
    是在恢复完成之后再补写进（已恢复的）数据库的，同时会执行一次 init_db() 补齐表结构。
    """
    from . import change_tx  # noqa: F401  (保持模块可用性)
    from . import db as db_module

    source, cleanup = _materialize_backup(filename)
    try:
        verified = verify_backup(filename)
        if verified['status'] != 'ok' or verified['kind'] != 'database':
            raise ValueError('数据库备份校验失败，不能自动恢复')
        pre = backups.create_database_backup()
        pre_path = backups.backup_file_path(pre['filename'])

        def _restore_and_check(src: Path) -> tuple[str, int]:
            _sqlite_copy_into(src, Path(DB_PATH))
            conn = sqlite3.connect(str(DB_PATH), timeout=30)
            try:
                row = conn.execute('PRAGMA integrity_check').fetchone()
                tables = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
            finally:
                conn.close()
            if not row or row[0] != 'ok' or tables <= 0:
                raise ValueError(f'恢复后完整性校验失败: {row}')
            return str(row[0]), int(tables)

        try:
            integrity, tables = _restore_and_check(source)
        except Exception as exc:
            rolled_back = True
            try:
                _sqlite_copy_into(pre_path, Path(DB_PATH))
            except Exception:
                rolled_back = False
            try:
                add_restore_report(
                    'database', filename, str(DB_PATH), 'rolled_back' if rolled_back else 'failed',
                    0, source.stat().st_size, pre['filename'],
                    f'SQLite 自动恢复失败，{"已回滚到恢复前备份" if rolled_back else "回滚失败需人工介入"}：{exc}',
                    {'error': str(exc)[:500]},
                )
            except Exception:
                pass
            raise ValueError(f'SQLite 自动恢复失败：{exc}') from exc

        # 恢复成功：此时库里是备份时刻的状态，补写表结构、恢复前快照记录、事务记录与恢复报告。
        try:
            db_module.init_db()
        except Exception:
            pass
        try:
            add_backup_record(pre['filename'], 'database', pre_path.stat().st_size, str(DB_PATH),
                              '恢复前自动快照（由 SQLite 在线自动恢复生成）')
        except Exception:
            pass
        undo = [{
            'type': 'sqlite_restore', 'backup': str(pre_path),
            'label': f'回滚到恢复前数据库 {pre["filename"]}',
        }]
        tx_id = db_module.add_change_tx('database_restore', filename, user,
                                        {'prebackup': pre['filename'], 'sha256': verified.get('sha256', '')}, undo)
        db_module.finish_change_tx(tx_id, 'committed', 'SQLite 在线自动恢复完成')
        report = {
            'kind': 'database', 'filename': filename, 'destination': str(DB_PATH),
            'prebackup': pre['filename'], 'tables': tables, 'integrity': integrity, 'tx_id': tx_id,
        }
        add_restore_report(
            'database', filename, str(DB_PATH), 'success', tables, source.stat().st_size,
            pre['filename'], 'SQLite 在线自动恢复完成（backup API 覆盖，已通过 integrity_check）', report,
        )
        return {
            'status': 'success', 'filename': filename, 'prebackup': pre['filename'],
            'tables': tables, 'integrity': integrity, 'tx_id': tx_id,
            'note': '恢复前已自动备份当前库；如发现异常，可在变更事务里手动回滚或再次恢复恢复前备份。',
        }
    finally:
        cleanup()


def _database_restore_script(staging_path: Path) -> Path:
    script = BACKUP_DIR / 'restore-database.sh'
    script.write_text(f"""#!/usr/bin/env bash
set -euo pipefail

# 由 Server Panel 生成。执行前请先停止面板/systemd 服务。
STAGING="${{1:-{staging_path}}}"
DB_PATH="{DB_PATH}"
BACKUP_DIR="{BACKUP_DIR}"
STAMP="$(date +%Y%m%d-%H%M%S)"
CURRENT_BACKUP="$BACKUP_DIR/pre-db-restore-$STAMP.sqlite"

if [[ ! -f "$STAGING" ]]; then
  echo "缺少恢复文件: $STAGING" >&2
  exit 2
fi
if [[ -f "$DB_PATH" ]]; then
  cp "$DB_PATH" "$CURRENT_BACKUP"
  echo "当前数据库已备份: $CURRENT_BACKUP"
fi
cp "$STAGING" "$DB_PATH"
if ! python3 - <<'PY'
import sqlite3
from pathlib import Path
db = Path({str(DB_PATH)!r})
conn = sqlite3.connect(str(db))
try:
    row = conn.execute('PRAGMA integrity_check').fetchone()
    if not row or row[0] != 'ok':
        raise SystemExit(f'恢复后完整性检查失败: {{row}}')
finally:
    conn.close()
print('SQLite integrity_check=ok')
PY
then
  echo "完整性校验失败，正在回滚到恢复前数据库: $CURRENT_BACKUP" >&2
  cp "$CURRENT_BACKUP" "$DB_PATH"
  echo "已回滚；请检查备份文件后重试。" >&2
  exit 1
fi
echo "恢复完成: $DB_PATH"
echo "确认无误后再启动面板服务。"
""", encoding='utf-8')
    script.chmod(0o700)
    return script


def prepare_database_restore(filename: str, create_current_backup: bool = True) -> dict[str, Any]:
    original = backups.backup_file_path(filename)
    p = original
    decrypted_tmp: Path | None = None
    if original.name.endswith('.enc'):
        decrypted_tmp = backup_crypto.decrypt_file(original)
        p = decrypted_tmp
    try:
        result = verify_backup(filename)
        if result['status'] != 'ok' or result['kind'] != 'database':
            raise ValueError('数据库备份校验失败，不能进入恢复流程')
        current_backup = None
        if create_current_backup and Path(DB_PATH).exists():
            current = backups.create_database_backup()
            current_backup = current['filename']
        staging = BACKUP_DIR / 'restore-staging'
        staging.mkdir(parents=True, exist_ok=True)
        target = staging / f'{time.strftime("%Y%m%d-%H%M%S")}-{Path(p.name).stem}'
        shutil.copy2(p, target)
        script = _database_restore_script(target)
        instructions = (
            '为避免覆盖正在运行的 SQLite，面板不会在请求内直接替换数据库。'
            '请先停止面板/systemd 服务，执行生成的 restore-database.sh；'
            '脚本会先备份当前数据库、复制暂存文件并执行 integrity_check，校验通过后再启动服务。'
        )
        report = {
            'staging_path': str(target), 'sha256': result['sha256'],
            'current_backup': current_backup, 'script_path': str(script),
            'instructions': instructions,
        }
        report_id = add_restore_report(
            'database', filename, str(DB_PATH), 'staged', 0, target.stat().st_size,
            current_backup or '', instructions, report,
        )
        report['report_id'] = report_id
        return report
    finally:
        if decrypted_tmp:
            decrypted_tmp.unlink(missing_ok=True)
