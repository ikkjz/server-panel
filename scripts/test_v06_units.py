#!/usr/bin/env python3
"""v0.6 local unit/command-chain tests. No SSH, no remote system access."""
from __future__ import annotations


import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory(prefix="panel-v06-unit-", ignore_cleanup_errors=True) as tmp:
    data = Path(tmp) / "data"
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(data / "fs"),
        "PANEL_BACKUP_DIR": str(data / "backups"),
        "PANEL_TIMEZONE": "Asia/Shanghai",
    })

    from app import backup_ops, backups, cron, db, system_ops  # noqa: E402

    db.init_db()

    # 1) cron parser / next run / OR day-week semantics / timezone
    base = datetime(2026, 12, 31, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    nxt = cron.next_run("*/5 * * * *", base, "UTC")
    assert nxt == datetime(2026, 12, 31, 10, 5, 0, tzinfo=timezone.utc).timestamp(), nxt
    shanghai = cron.next_run("0 10 * * *", base, "Asia/Shanghai")
    assert shanghai == datetime(2027, 1, 1, 2, 0, 0, tzinfo=timezone.utc).timestamp(), shanghai
    day_week = cron.next_run("0 0 13 * 5", base, "UTC")
    assert day_week <= base + 8 * 86400
    try:
        cron.parse_cron("0 0 *")
        raise AssertionError("invalid cron was accepted")
    except ValueError:
        pass

    # 2) persistent job lock mutual exclusion and expiry
    assert db.acquire_job_lock("backup-1", "owner-a", 3600) is True
    assert db.acquire_job_lock("backup-1", "owner-b", 3600) is False
    db.release_job_lock("backup-1", "owner-a")
    assert db.acquire_job_lock("backup-1", "owner-b", 3600) is True
    with db.connect() as conn:
        conn.execute("UPDATE job_locks SET expires_at=? WHERE lock_key=?", (time.time() - 1, "backup-1"))
    assert db.acquire_job_lock("backup-1", "owner-c", 3600) is True
    db.release_job_lock("backup-1", "owner-c")

    # 2b) startup compensation: an overdue enabled job is claimed and executed by tick()
    fs_root = Path(os.environ["PANEL_FILE_ROOT"])
    fs_root.mkdir(parents=True, exist_ok=True)
    (fs_root / "compensate.txt").write_text("compensate")
    job_id = db.upsert_backup_job({
        "name": "v06-compensation", "kind": "files",
        "paths": json.dumps(["compensate.txt"]), "schedule_type": "interval",
        "schedule_value": 3600, "retention": 3, "enabled": True,
    })
    with db.connect() as conn:
        conn.execute("UPDATE backup_jobs SET next_run_at=? WHERE id=?", (time.time() - 1, job_id))
    from app.scheduler import scheduler  # noqa: E402
    scheduler.tick()
    deadline = time.time() + 10
    runs = []
    while time.time() < deadline:
        runs = db.list_backup_runs(10)
        if any(r.get("job_id") == job_id and r["status"] == "success" for r in runs):
            break
        time.sleep(0.1)
    assert any(r.get("job_id") == job_id and r["status"] == "success" for r in runs), runs[:3]
    time.sleep(0.3)  # 等后台调度线程收尾（释放锁/写回任务状态），避免 Windows 上清理临时目录时句柄被占用
    job = next(x for x in db.list_backup_jobs() if x["id"] == job_id)
    assert job["next_run_at"] > time.time(), job

    # 3) retention by days and count, including database family
    now = time.time()
    for name, kind, age_days in [
        ("old-files.tar.gz", "files", 10),
        ("new-files.tar.gz", "files", 1),
        ("old-mysql.sql.gz", "mysql", 10),
        ("new-mysql.sql.gz", "mysql", 1),
    ]:
        db.add_backup_record(name, kind, 1, "", "unit")
        with db.connect() as conn:
            conn.execute("UPDATE backups SET created_at=? WHERE filename=?", (now - age_days * 86400, name))
        (Path(os.environ["PANEL_BACKUP_DIR"]) / name).write_bytes(b"x")
    result = backup_ops.apply_retention("files", keep=2, days=7)
    assert "old-files.tar.gz" in result["removed"] and "new-files.tar.gz" not in result["removed"], result
    result = backup_ops.apply_retention("database", keep=1, days=7)
    assert "old-mysql.sql.gz" in result["removed"] and "new-mysql.sql.gz" not in result["removed"], result

    # 4) backup inspection marks missing/invalid and SQL magic is recognized
    backup_dir = Path(os.environ["PANEL_BACKUP_DIR"])
    (backup_dir / "broken.sql.gz").write_bytes(b"not gzip or sql")
    db.add_backup_record("broken.sql.gz", "mysql", 1, "", "unit")
    (backup_dir / "missing.sqlite").unlink(missing_ok=True)
    db.add_backup_record("missing.sqlite", "database", 1, "", "unit")
    inspect = backup_ops.inspect_backups()
    statuses = {x["filename"]: x["status"] for x in inspect["items"]}
    assert statuses.get("broken.sql.gz") == "invalid", statuses
    assert statuses.get("missing.sqlite") == "missing", statuses

    # 5) restore report and SQLite staging script with current backup + rollback
    db_backup = backups.create_database_backup()
    prepared = backup_ops.prepare_database_restore(db_backup["filename"], True)
    assert prepared["current_backup"] and Path(prepared["staging_path"]).is_file()
    script = Path(prepared["script_path"])
    assert script.is_file() and os.access(script, os.X_OK)
    text = script.read_text()
    assert "PRAGMA integrity_check" in text and "CURRENT_BACKUP" in text and "cp \"$CURRENT_BACKUP\" \"$DB_PATH\"" in text
    reports = db.list_restore_reports()
    assert reports and reports[0]["kind"] == "database" and reports[0]["status"] == "staged"

    # 6) local fake systemctl chain only; no real systemd operation is performed
    fake_bin = Path(tmp) / "fake-bin"
    fake_bin.mkdir(exist_ok=True)

    def make_shim(name: str, posix_body: str, py_body: str) -> None:
        """在 POSIX 写 #!/bin/sh 替身，在 Windows 写 .cmd + python 替身（仅本地测试）。"""
        if os.name == "nt":
            py = fake_bin / f"{name}_shim.py"
            py.write_text(py_body, encoding="utf-8")
            (fake_bin / f"{name}.cmd").write_text(
                f'@"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
        else:
            target = fake_bin / name
            target.write_text("#!/bin/sh\n" + posix_body, encoding="utf-8")
            target.chmod(0o755)

    make_shim(
        "systemctl",
        "if [ \"$1\" = is-active ]; then echo active; exit 0; fi\n"
        "if [ \"$1\" = is-enabled ]; then echo enabled; exit 0; fi\n"
        "echo fake-systemctl-$*\n",
        "import sys\nargs = sys.argv[1:]\n"
        "if args and args[0] == 'is-active':\n    print('active'); sys.exit(0)\n"
        "if args and args[0] == 'is-enabled':\n    print('enabled'); sys.exit(0)\n"
        "print('fake-systemctl-' + ' '.join(args))\n",
    )
    make_shim(
        "journalctl", "echo fake-journal\n", "print('fake-journal')\n",
    )
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = str(fake_bin) + os.pathsep + old_path
    try:
        status = system_ops.service_status("demo")
        assert status["available"] is True and status["active"] == "active", status
        try:
            system_ops.service_action("demo", "restart", False)
            raise AssertionError("dangerous action without confirm was accepted")
        except ValueError:
            pass
        action = system_ops.service_action("demo", "restart", True)
        assert action["action"] == "restart" and action["status"]["active"] == "active", action
        logs = system_ops.service_logs("demo", 50)
        assert "fake-journal" in logs["logs"]
        processes = system_ops.process_list(10)
        assert processes["items"]
    finally:
        os.environ["PATH"] = old_path

    # 7) database backup validation fails before touching a server
    try:
        from app import database_ops
        database_ops.backup_database("mysql", "bad/name")
        raise AssertionError("invalid database name accepted")
    except ValueError:
        pass

print("V06_UNIT_TESTS_OK")
