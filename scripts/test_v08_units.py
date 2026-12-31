#!/usr/bin/env python3
"""v0.8 local unit tests. No SSH, remote install, deployment, or remote access."""
from __future__ import annotations


import hashlib
import hmac
import json
import os
import sys
import tarfile
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory(prefix="panel-v08-unit-", ignore_cleanup_errors=True) as tmp:
    data = Path(tmp) / "data"
    fs_root = data / "fs"
    backup_dir = data / "backups"
    fs_root.mkdir(parents=True)
    backup_dir.mkdir(parents=True)
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(fs_root),
        "PANEL_BACKUP_DIR": str(backup_dir),
        "PANEL_BACKUP_KEY": "old-local-key",
        "PANEL_TIMEZONE": "Asia/Shanghai",
    })

    from app import backup_crypto, backup_ops, database_ops, db, metrics, notifications  # noqa: E402
    from app.scheduler import Scheduler  # noqa: E402

    db.init_db()
    db.ensure_admin("admin", "local-test-password")

    # 1) missed-policy persistence and startup compensation
    job_id = db.upsert_backup_job({
        "name": "v08-skip", "kind": "files", "paths": "[]",
        "schedule_type": "interval", "schedule_value": 3600,
        "enabled": True, "missed_policy": "skip", "max_catchup": 5,
    })
    with db.connect() as conn:
        conn.execute("UPDATE backup_jobs SET next_run_at=? WHERE id=?", (time.time() - 7200, job_id))
    sched = Scheduler()
    result = sched.compensate_overdue()
    assert any(x["id"] == job_id for x in result["skipped"]), result
    with db.connect() as conn:
        row = dict(conn.execute("SELECT * FROM backup_jobs WHERE id=?", (job_id,)).fetchone())
    assert row["missed_policy"] == "skip" and row["max_catchup"] == 5
    assert row["next_run_at"] > time.time()
    health = sched.health()
    assert "locks" in health and "overdue_jobs" in health

    # 2) weekly/monthly retention buckets
    def make_record(name: str, created_at: float) -> None:
        p = backup_dir / name
        p.write_bytes(b"fake backup")
        db.add_backup_record(name, "files", p.stat().st_size, "[]", "test")
        with db.connect() as conn:
            conn.execute("UPDATE backups SET created_at=? WHERE filename=?", (created_at, name))

    make_record("week-current.tar.gz", time.mktime((2026, 2, 10, 12, 0, 0, 0, 0, -1)))
    make_record("week-prev.tar.gz", time.mktime((2026, 2, 3, 12, 0, 0, 0, 0, -1)))
    weekly = backup_ops.apply_retention("files", 1, 0, 1, 0)
    assert weekly["removed_count"] == 0, weekly
    assert weekly["period_selected"]["weekly"] == 2, weekly
    assert weekly["period_added"]["weekly"] == 1, weekly
    make_record("month-current.tar.gz", time.mktime((2026, 2, 10, 12, 0, 0, 0, 0, -1)))
    make_record("month-prev.tar.gz", time.mktime((2026, 1, 15, 12, 0, 0, 0, 0, -1)))
    monthly = backup_ops.apply_retention("files", 1, 0, 0, 1)
    assert monthly["period_selected"]["monthly"] >= 2, monthly

    # 3) key ring decryption and current-key re-encryption
    plain = backup_dir / "rotate.tar.gz"
    with tarfile.open(plain, "w:gz") as tf:
        info = tarfile.TarInfo("a.txt")
        payload = b"rotate me"
        info.size = len(payload)
        tf.addfile(info, __import__("io").BytesIO(payload))
    enc_info = backup_crypto.encrypt_file(plain)
    enc_path = backup_dir / enc_info["filename"]
    old_id = backup_crypto.key_id()
    os.environ["PANEL_BACKUP_KEYS"] = "new-local-key,old-local-key"
    assert backup_crypto.key_id() != old_id
    rotated = backup_crypto.reencrypt_file(enc_path)
    assert rotated["key_id"] == backup_crypto.key_id()
    decrypted = backup_crypto.decrypt_file(enc_path, expected_key_id=backup_crypto.key_id())
    assert decrypted.exists() and decrypted.stat().st_size > 0
    decrypted.unlink(missing_ok=True)
    status = backup_crypto.rotation_status()
    assert status["key_count"] == 2 and status["current_key_id"] == backup_crypto.key_id()

    # 4) read-only encrypted drill
    drill = backup_ops.drill_backup(enc_info["filename"])
    assert drill["drill"]["entries"] == 1 and drill["drill"]["restore_ready"] is True, drill

    # 5) database restore plan includes pre-backup, verification and rollback
    db_file = backup_dir / "mysql.sql.gz"
    db_file.write_bytes(b"-- MySQL dump\n")
    plan = database_ops.restore_plan("mysql", db_file.name, "appdb", "127.0.0.1", 3306, "root")
    for key in ("prebackup_command", "verify_command", "rollback_command"):
        assert plan[key], key
    assert "mysqldump" in plan["prebackup_command"] and "information_schema.tables" in plan["verify_command"]
    assert "before.sql.gz" in plan["rollback_command"]

    # 6) metrics expose inode and disk IO parser without requiring root
    disks = metrics.disk_info()
    assert disks and all("inode_total" in d and "read_speed" in d for d in disks)
    assert isinstance(metrics._disk_io_counters(), dict)

    # 7) signed webhook, retry metadata and same-alert dedupe
    received = {}
    class SignedHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            received["body"] = json.loads(body)
            received["signature"] = self.headers.get("X-Panel-Signature", "")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), SignedHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["PANEL_WEBHOOK_URL"] = f"http://127.0.0.1:{server.server_port}/hook"
    os.environ["PANEL_WEBHOOK_SECRET"] = "test-secret"
    sent = notifications.send_webhook("t", "m", "error", "test")
    assert sent["status"] == "delivered" and sent["attempts"] == 1, sent
    expected_sig = "sha256=" + hmac.new(b"test-secret", json.dumps(received["body"], ensure_ascii=False).encode(), hashlib.sha256).hexdigest()
    assert hmac.compare_digest(received["signature"], expected_sig)
    first = notifications.notify_alert("v08", "x", "unique-dedupe-message", "error")
    second = notifications.notify_alert("v08", "x", "unique-dedupe-message", "error")
    assert first["status"] == "delivered" and second["status"] == "deduped", (first, second)
    server.shutdown()

print("V08_UNIT_TESTS_OK")
