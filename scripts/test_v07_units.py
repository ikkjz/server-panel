#!/usr/bin/env python3
"""v0.7 local unit tests. No SSH, remote install, or remote access."""
from __future__ import annotations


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

with tempfile.TemporaryDirectory(prefix="panel-v07-unit-", ignore_cleanup_errors=True) as tmp:
    data = Path(tmp) / "data"
    fs_root = data / "fs"
    backup_dir = data / "backups"
    fs_root.mkdir(parents=True)
    backup_dir.mkdir(parents=True)
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(fs_root),
        "PANEL_BACKUP_DIR": str(backup_dir),
        "PANEL_BACKUP_KEY": "local-test-key-not-secret",
        "PANEL_TIMEZONE": "Asia/Shanghai",
    })

    from app import backup_crypto, backup_ops, db, database_ops, notifications, security, system_ops  # noqa: E402

    db.init_db()
    db.ensure_admin("admin", "local-test-password")

    # 1) RBAC and TOTP
    assert security.can({"role": "viewer"}, "read") is True
    assert security.can({"role": "viewer"}, "write") is False
    assert security.can({"role": "operator"}, "write") is True
    assert security.can({"role": "admin"}, "security") is True
    setup = security.setup_totp(1)
    assert setup["secret"] and setup["otpauth_url"].startswith("otpauth://totp/")
    code = security._totp_code(setup["secret"])
    assert security.verify_totp(setup["secret"], code) is True
    assert security.verify_totp(setup["secret"], "000000") is False
    security.enable_totp(1, code)
    assert db.get_user_security(1)["totp_enabled"] == 1
    security.disable_totp(1, code)
    assert db.get_user_security(1)["totp_enabled"] == 0

    # 2) webhook skipped and local HTTP delivery
    os.environ.pop("PANEL_WEBHOOK_URL", None)
    skipped = notifications.send_webhook("t", "m")
    assert skipped["status"] == "skipped"

    received = {}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", 0))
            received["body"] = json.loads(self.rfile.read(length))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    os.environ["PANEL_WEBHOOK_URL"] = f"http://127.0.0.1:{server.server_port}/hook"
    delivered = notifications.send_webhook("标题", "内容", "error", "test")
    assert delivered["status"] == "delivered", delivered
    assert received["body"]["event"] == "test"
    server.shutdown()

    # 3) backup encryption round trip
    plain = backup_dir / "plain.tar.gz"
    with tarfile.open(plain, "w:gz") as tf:
        info = tarfile.TarInfo("hello.txt")
        payload = b"encrypted backup test"
        info.size = len(payload)
        tf.addfile(info, __import__("io").BytesIO(payload))
    enc = backup_crypto.encrypt_file(plain)
    enc_path = backup_dir / enc["filename"]
    assert enc_path.exists() and not plain.exists()
    decrypted = backup_crypto.decrypt_file(enc_path)
    assert decrypted.stat().st_size > 0
    with tarfile.open(decrypted, "r:gz") as tf:
        assert tf.getnames() == ["hello.txt"]
    decrypted.unlink(missing_ok=True)
    verified_enc = backup_ops.verify_backup(enc["filename"])
    assert verified_enc["status"] == "ok" and verified_enc["kind"] == "files", verified_enc
    assert enc["key_id"] == backup_crypto.key_id()

    # 4) restore diff preview: added/changed/unchanged
    dest = fs_root / "restore-dest"
    dest.mkdir()
    (dest / "same.txt").write_text("same")
    (dest / "changed.txt").write_text("old")
    preview_tar = backup_dir / "preview.tar.gz"
    with tarfile.open(preview_tar, "w:gz") as tf:
        for name, content in [("same.txt", "same"), ("changed.txt", "new"), ("added.txt", "new")]:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tf.addfile(info, __import__("io").BytesIO(content.encode()))
    preview = backup_ops.preview_restore_files("preview.tar.gz", str(dest))
    assert preview["added"] == 1 and preview["changed"] == 1 and preview["unchanged"] == 1, preview
    assert (dest / "changed.txt").read_text() == "old"

    # 5) lock heartbeat, stale recovery and interrupted run correction
    assert db.acquire_job_lock("backup-7", "owner", 3600) is True
    assert db.heartbeat_job_lock("backup-7", "owner") is True
    with db.connect() as conn:
        conn.execute("UPDATE job_locks SET heartbeat_at=? WHERE lock_key=?", (time.time() - 400, "backup-7"))
    assert "backup-7" in db.recover_stale_job_locks(300)
    job_id = db.upsert_backup_job({
        "name": "v07-interrupt", "kind": "files", "paths": "[]",
        "schedule_type": "interval", "schedule_value": 3600, "enabled": False,
    })
    db.add_backup_run(job_id, "x.tar.gz", "running", time.time(), time.time(), 1, "", "", {})
    assert db.mark_interrupted_runs() >= 1
    runs = db.list_backup_runs(10)
    assert any(r["status"] == "interrupted" for r in runs)

    # 6) database input validation and process guard (no real kill)
    try:
        database_ops.test_connection("unknown")
        raise AssertionError("unknown database accepted")
    except ValueError:
        pass
    for pid in (1, os.getpid(), os.getppid()):
        try:
            system_ops.kill_process(pid, "TERM", True)
            raise AssertionError(f"protected pid {pid} accepted")
        except (ValueError, PermissionError):
            pass
    try:
        system_ops.kill_process(999999, "KILL", False)
        raise AssertionError("unconfirmed kill accepted")
    except ValueError:
        pass

print("V07_UNIT_TESTS_OK")
