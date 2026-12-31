#!/usr/bin/env python3
"""v1.0 local unit tests: change transactions, HTTPS certs, IP allowlist,
approvals, email/IM notifications, encrypted offsite backup and online DB restore.

No SSH, remote install, deployment, or remote access is used. External commands
(ufw/crontab/systemctl/mysql/mysqldump) are replaced with local shims in a temp PATH.
"""
from __future__ import annotations


import hashlib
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


def make_shim(fake_bin: Path, name: str, py_body: str) -> None:
    """写一个本地命令替身：POSIX 用 #!/bin/sh 启动 python，Windows 用 .cmd 启动 python。"""
    py = fake_bin / f"{name}_shim.py"
    py.write_text(py_body, encoding="utf-8")
    if os.name == "nt":
        (fake_bin / f"{name}.cmd").write_text(f'@"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
    else:
        launcher = fake_bin / name
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{py}" "$@"\n', encoding="utf-8")
        launcher.chmod(0o755)


with tempfile.TemporaryDirectory(prefix="panel-v10-unit-", ignore_cleanup_errors=True) as tmp:
    tmp_path = Path(tmp)
    data = tmp_path / "data"
    fs_root = data / "fs"
    backup_dir = data / "backups"
    fs_root.mkdir(parents=True)
    backup_dir.mkdir(parents=True)
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(fs_root),
        "PANEL_BACKUP_DIR": str(backup_dir),
        "PANEL_BACKUP_KEY": "v10-local-test-key",
        "PANEL_TIMEZONE": "Asia/Shanghai",
        "PANEL_APPROVAL_ACTIONS": "",
    })

    from app import (  # noqa: E402
        approvals, backup_ops, backups, certs, change_tx, database_ops, db,
        ip_acl, mailer, nginx_config, notifications, offsite, services, system_ops,
    )

    db.init_db()
    db.ensure_admin("admin", "local-test-password")
    admin = {"user_id": 1, "username": "admin", "role": "admin"}

    # ------------------------------------------------------------------
    # 1) 变更事务：提交 / 手动回滚 / 失败自动回滚
    # ------------------------------------------------------------------
    note = fs_root / "note.txt"
    note.write_text("before", encoding="utf-8")
    op = change_tx.snapshot_file(note)
    change_tx.run_tx("test_write", str(note), {"k": 1}, [op], lambda: note.write_text("after", encoding="utf-8"), user=admin)
    assert note.read_text(encoding="utf-8") == "after"
    tx = db.list_change_tx(1)[0]
    assert tx["status"] == "committed" and tx["undo"][0]["type"] == "file_restore", tx
    rolled = change_tx.manual_rollback(tx["id"], admin)
    assert rolled["rolled_back"] is True and note.read_text(encoding="utf-8") == "before", rolled
    assert db.get_change_tx(tx["id"])["status"] == "rolled_back"

    note.write_text("before2", encoding="utf-8")
    op2 = change_tx.snapshot_file(note)

    def _boom():
        note.write_text("broken", encoding="utf-8")
        raise RuntimeError("boom")

    try:
        change_tx.run_tx("test_fail", str(note), {}, [op2], _boom, user=admin)
        raise AssertionError("run_tx did not propagate failure")
    except RuntimeError:
        pass
    assert note.read_text(encoding="utf-8") == "before2", "auto rollback did not restore file"
    failed_tx = db.list_change_tx(1)[0]
    assert failed_tx["status"] == "rolled_back" and "boom" in failed_tx["message"], failed_tx

    # 新建文件的事务：回滚应删除文件
    new_file = fs_root / "created.txt"
    op3 = change_tx.snapshot_file(new_file)
    change_tx.run_tx("test_create", str(new_file), {}, [op3], lambda: new_file.write_text("x", encoding="utf-8"), user=admin)
    assert new_file.exists()
    change_tx.manual_rollback(db.list_change_tx(1)[0]["id"], admin)
    assert not new_file.exists(), "rollback should delete newly created file"

    # ------------------------------------------------------------------
    # 2) 外部命令替身：ufw / crontab / systemctl / mysql / mysqldump
    # ------------------------------------------------------------------
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    make_shim(fake_bin, "ufw", """
import os, sys
args = sys.argv[1:]
log = os.environ.get("FAKE_UFW_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(" ".join(args) + "\\n")
if os.environ.get("FAKE_UFW_FAIL") == "1" and args and args[0] in {"allow", "deny"}:
    sys.stderr.write("ufw failed\\n")
    sys.exit(1)
print("ufw-ok " + " ".join(args))
""")
    make_shim(fake_bin, "crontab", """
import os, sys
path = os.environ["FAKE_CRONTAB_FILE"]
args = sys.argv[1:]
if args == ["-l"]:
    if not os.path.exists(path) or not open(path, encoding="utf-8").read().strip():
        sys.stderr.write("no crontab for user\\n")
        sys.exit(1)
    sys.stdout.write(open(path, encoding="utf-8").read())
    sys.exit(0)
if args == ["-r"]:
    if os.path.exists(path):
        os.remove(path)
    sys.exit(0)
if len(args) == 1:
    with open(args[0], encoding="utf-8") as f:
        data = f.read()
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    sys.exit(0)
sys.exit(1)
""")
    make_shim(fake_bin, "systemctl", """
import os, sys
args = sys.argv[1:]
state_file = os.environ["FAKE_SYSTEMD_STATE"]
log = os.environ.get("FAKE_SYSTEMD_LOG")
if log:
    with open(log, "a", encoding="utf-8") as f:
        f.write(" ".join(args) + "\\n")
state = open(state_file, encoding="utf-8").read().strip() if os.path.exists(state_file) else "active"
if args and args[0] == "is-active":
    print(state)
    sys.exit(0 if state == "active" else 3)
if args and args[0] == "is-enabled":
    print("enabled")
    sys.exit(0)
if args and args[0] == "status":
    print("fake status: " + state)
    sys.exit(0)
if os.environ.get("FAKE_SYSTEMD_FAIL") == (args[0] if args else ""):
    sys.stderr.write("systemctl failed\\n")
    sys.exit(1)
if args and args[0] in {"start", "restart", "reload"}:
    open(state_file, "w", encoding="utf-8").write("active")
elif args and args[0] == "stop":
    open(state_file, "w", encoding="utf-8").write("inactive")
print("fake-systemctl " + " ".join(args))
""")
    make_shim(fake_bin, "mysql", """
import os, sys
args = sys.argv[1:]
log = os.environ["FAKE_MYSQL_LOG"]
if "-e" in args:
    print("0" if os.environ.get("FAKE_MYSQL_VERIFY_ZERO") == "1" else "5")
    sys.exit(0)
data = sys.stdin.buffer.read()
with open(log, "ab") as f:
    f.write(data)
sys.exit(0)
""")
    make_shim(fake_bin, "mysqldump", """
import sys
sys.stdout.write("-- MySQL dump\\nCREATE TABLE t (id INT);\\nINSERT INTO t VALUES (1);\\n")
""")
    make_shim(fake_bin, "gzip", """
import gzip, sys
data = sys.stdin.buffer.read()
sys.stdout.buffer.write(gzip.compress(data))
""")
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = str(fake_bin) + os.pathsep + old_path
    os.environ["FAKE_UFW_LOG"] = str(tmp_path / "ufw.log")
    os.environ["FAKE_CRONTAB_FILE"] = str(tmp_path / "crontab.txt")
    os.environ["FAKE_SYSTEMD_STATE"] = str(tmp_path / "systemd.state")
    os.environ["FAKE_SYSTEMD_LOG"] = str(tmp_path / "systemd.log")
    os.environ["FAKE_MYSQL_LOG"] = str(tmp_path / "mysql.log")
    (tmp_path / "systemd.state").write_text("active", encoding="utf-8")
    try:
        # 2a) 防火墙：成功提交 + 手动回滚执行逆向命令
        fw = services.firewall_rule("allow", "80/tcp", user=admin)
        assert fw["action"] == "allow", fw
        fw_tx = db.list_change_tx(1)[0]
        assert fw_tx["action"] == "firewall" and fw_tx["status"] == "committed", fw_tx
        assert fw_tx["undo"] and fw_tx["undo"][0]["type"] == "command", fw_tx["undo"]
        change_tx.manual_rollback(fw_tx["id"], admin)
        ufw_log = Path(os.environ["FAKE_UFW_LOG"]).read_text(encoding="utf-8")
        assert "allow 80/tcp" in ufw_log and "delete 80/tcp" in ufw_log, ufw_log

        # 2b) 防火墙：命令失败 → 自动执行撤销命令 → 事务标记 rolled_back
        os.environ["FAKE_UFW_FAIL"] = "1"
        try:
            services.firewall_rule("allow", "443/tcp", user=admin)
            raise AssertionError("failing ufw command was accepted")
        except Exception:
            pass
        finally:
            os.environ.pop("FAKE_UFW_FAIL", None)
        ufw_log = Path(os.environ["FAKE_UFW_LOG"]).read_text(encoding="utf-8")
        assert "allow 443/tcp" in ufw_log and "delete 443/tcp" in ufw_log, ufw_log
        assert db.list_change_tx(1)[0]["status"] == "rolled_back", db.list_change_tx(1)[0]

        # 2c) crontab：新增 → 手动回滚；删除 → 回滚恢复
        services.cron_add("*/5 * * * *", "echo hello", user=admin)
        assert "*/5 * * * * echo hello" in Path(os.environ["FAKE_CRONTAB_FILE"]).read_text(encoding="utf-8")
        assert db.list_change_tx(1)[0]["action"] == "cron_add"
        change_tx.manual_rollback(db.list_change_tx(1)[0]["id"], admin)
        assert not Path(os.environ["FAKE_CRONTAB_FILE"]).exists(), "crontab rollback should remove new crontab"
        services.cron_add("0 3 * * *", "echo a", user=admin)
        services.cron_add("0 4 * * *", "echo b", user=admin)
        services.cron_delete(0, user=admin)
        crontab_text = Path(os.environ["FAKE_CRONTAB_FILE"]).read_text(encoding="utf-8")
        assert "echo b" in crontab_text and "echo a" not in crontab_text, crontab_text
        change_tx.manual_rollback(db.list_change_tx(1)[0]["id"], admin)
        crontab_text = Path(os.environ["FAKE_CRONTAB_FILE"]).read_text(encoding="utf-8")
        assert "echo a" in crontab_text and "echo b" in crontab_text, crontab_text

        # 2d) systemd：重启成功提交并记录恢复步骤；失败自动回滚
        svc = system_ops.service_action("demo", "restart", True, user=admin)
        assert svc["status"]["active"] == "active", svc
        svc_tx = db.list_change_tx(1)[0]
        assert svc_tx["action"] == "service_action" and svc_tx["status"] == "committed", svc_tx
        assert svc_tx["snapshot"]["active_before"] == "active"
        assert svc_tx["undo"][0]["argv"][:2] == ["systemctl", "start"], svc_tx["undo"]
        os.environ["FAKE_SYSTEMD_FAIL"] = "stop"
        try:
            system_ops.service_action("demo", "stop", True, user=admin)
            raise AssertionError("failing systemctl stop was accepted")
        except Exception:
            pass
        finally:
            os.environ.pop("FAKE_SYSTEMD_FAIL", None)
        systemd_log = Path(os.environ["FAKE_SYSTEMD_LOG"]).read_text(encoding="utf-8")
        assert "stop demo" in systemd_log and "start demo" in systemd_log, systemd_log
        assert db.list_change_tx(1)[0]["status"] == "rolled_back", db.list_change_tx(1)[0]

        # 2e) 数据库备份也进入事务记录
        database_ops.backup_database("mysql", "appdb", "127.0.0.1", 3306, "root", "pw", actor=admin)
        assert db.list_change_tx(1)[0]["action"] == "database_backup"
        assert db.list_change_tx(1)[0]["status"] == "committed"
    finally:
        os.environ["PATH"] = old_path

    # ------------------------------------------------------------------
    # 3) HTTPS 证书与模板
    # ------------------------------------------------------------------
    short = certs.generate_self_signed("short", ["example.com", "www.example.com"], 30)
    assert short["status"] == "expiring" and 0 <= short["days_left"] <= 30, short
    assert "example.com" in short["domains"] and short["subject"] == "example.com", short
    long_cert = certs.generate_self_signed("long", ["blog.example.com"], 365)
    assert long_cert["status"] == "ok" and long_cert["days_left"] > 300, long_cert
    cert_pem = Path(long_cert["cert_path"]).read_text(encoding="utf-8")
    key_pem = Path(long_cert["key_path"]).read_text(encoding="utf-8")
    imported = certs.import_cert("imported", cert_pem, key_pem)
    assert imported["subject"] == "blog.example.com", imported
    other = certs.generate_self_signed("other", ["other.example.com"], 365)
    try:
        certs.import_cert("bad", cert_pem, Path(other["key_path"]).read_text(encoding="utf-8"))
        raise AssertionError("mismatched cert/key was accepted")
    except ValueError:
        pass
    try:
        certs.import_cert("bad", "not a cert", key_pem)
        raise AssertionError("non-PEM cert was accepted")
    except ValueError:
        pass
    try:
        certs.generate_self_signed("short", ["example.com"], 30)
        raise AssertionError("duplicate cert name was accepted")
    except ValueError:
        pass
    names = {c["name"] for c in certs.list_certs()}
    assert {"short", "long", "imported", "other"} <= names, names
    assert certs.expiring_certs(14) == [] or all(c["name"] != "long" for c in certs.expiring_certs(14))
    assert certs.delete_cert("other")["deleted"] == "other"

    tpl = nginx_config.render_template(
        "s1", "example.com", https=True, cert_name="imported", allow_ips=["127.0.0.1", "10.0.0.0/8"],
    )
    cfg = tpl["config"]
    assert "listen 443 ssl http2;" in cfg and "ssl_certificate " in cfg and "ssl_certificate_key " in cfg, cfg
    assert "Strict-Transport-Security" in cfg and "return 301 https://$host$request_uri;" in cfg, cfg
    assert "allow 10.0.0.0/8;" in cfg and "deny all;" in cfg, cfg
    try:
        nginx_config.render_template("s2", "example.com", https=True, cert_name="missing-cert")
        raise AssertionError("https template accepted a missing cert")
    except ValueError:
        pass
    try:
        nginx_config.render_template("s3", "example.com", allow_ips=["not-an-ip"])
        raise AssertionError("invalid allow_ips entry was accepted")
    except ValueError:
        pass

    # ------------------------------------------------------------------
    # 4) IP 白名单
    # ------------------------------------------------------------------
    try:
        ip_acl.save_config(True, ["10.0.0.0/8"], "127.0.0.1")
        raise AssertionError("enabling allowlist without current IP was accepted")
    except ValueError:
        pass
    try:
        ip_acl.save_config(False, ["999.1.1.1"], "127.0.0.1")
        raise AssertionError("invalid IP entry was accepted")
    except ValueError:
        pass
    saved = ip_acl.save_config(True, ["127.0.0.1", "10.0.0.0/8"], "127.0.0.1")
    assert saved["enabled"] is True
    assert ip_acl.is_allowed("127.0.0.1") and ip_acl.is_allowed("10.1.2.3")
    assert not ip_acl.is_allowed("192.168.1.50")
    ip_acl.save_config(False, ["127.0.0.1"], "127.0.0.1")
    assert ip_acl.is_allowed("8.8.8.8") is True
    os.environ["PANEL_IP_ALLOWLIST"] = "172.16.0.0/12"
    try:
        ip_acl.save_config(True, [], "172.16.5.5")
        assert ip_acl.is_allowed("172.16.5.5") and not ip_acl.is_allowed("127.0.0.1")
    finally:
        os.environ.pop("PANEL_IP_ALLOWLIST", None)
        ip_acl.save_config(False, [], "127.0.0.1")

    # ------------------------------------------------------------------
    # 5) 审批流
    # ------------------------------------------------------------------
    assert approvals.policy() == [], approvals.policy()
    approvals.set_policy(["terminal_exec"])
    assert approvals.is_required("terminal_exec") and not approvals.is_required("firewall")
    rec = approvals.request("terminal_exec", "echo hi", {"command": "echo hi"}, "测试审批", admin)
    assert rec["status"] == "pending" and rec["requested_by"] == 1, rec
    try:
        approvals.approve(rec["id"], admin)
        raise AssertionError("self approval was accepted")
    except PermissionError:
        pass
    approver_id = db.create_user("approver", "Approver12345", "admin")
    approver = {"user_id": approver_id, "username": "approver", "role": "admin"}
    approved = approvals.approve(rec["id"], approver, "同意")
    assert approved["status"] == "executed" and "hi" in json.dumps(approved["result"]), approved
    try:
        approvals.approve(rec["id"], approver)
        raise AssertionError("double approval was accepted")
    except ValueError:
        pass
    rec2 = approvals.request("terminal_exec", "echo no", {"command": "echo no"}, "驳回测试", admin)
    rejected = approvals.reject(rec2["id"], approver, "不需要")
    assert rejected["status"] == "rejected", rejected
    rec3 = approvals.request("terminal_exec", "echo cancel", {"command": "echo cancel"}, "撤回测试", admin)
    cancelled = approvals.cancel(rec3["id"], admin)
    assert cancelled["status"] == "cancelled", cancelled
    assert len(approvals.history(10)) >= 3
    approvals.set_policy([])
    try:
        approvals.set_policy(["not_a_real_action"])
        raise AssertionError("unknown approval action was accepted")
    except ValueError:
        pass

    # ------------------------------------------------------------------
    # 6) 通知：IM 通道 + 邮件（本地 HTTP 接收）
    # ------------------------------------------------------------------
    received = {}

    class HookHandler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length", 0))
            received["path"] = self.path
            received["body"] = json.loads(self.rfile.read(length))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    hook_server = HTTPServer(("127.0.0.1", 0), HookHandler)
    threading.Thread(target=hook_server.serve_forever, daemon=True).start()
    try:
        os.environ["PANEL_IM_CHANNELS"] = json.dumps([
            {"type": "dingtalk", "url": f"http://127.0.0.1:{hook_server.server_port}/ding"},
        ])
        assert notifications.im_channels()[0]["type"] == "dingtalk"
        summary = notifications.channels_summary()
        assert summary[0]["type"] == "dingtalk" and summary[0]["configured"] is True, summary
        result = notifications.dispatch("标题", "内容", "error", "test")
        assert result["status"] == "delivered", result
        assert received["body"]["msgtype"] == "text" and "标题" in received["body"]["text"]["content"], received
        channels = {r["channel"]: r for r in result["results"]}
        assert channels["email"]["status"] == "skipped", channels
        os.environ["PANEL_IM_CHANNELS"] = json.dumps([{"type": "feishu", "url": f"http://127.0.0.1:{hook_server.server_port}/feishu"}])
        notifications.dispatch("t", "m")
        assert received["body"]["msg_type"] == "text", received
        os.environ["PANEL_IM_CHANNELS"] = "not-json"
        assert notifications.im_channels() == []
        assert mailer.configured() is False and mailer.send_email("s", "b")["status"] == "skipped"
    finally:
        os.environ.pop("PANEL_IM_CHANNELS", None)
        hook_server.shutdown()

    # ------------------------------------------------------------------
    # 7) 加密异地备份：目录目标 + S3 兼容目标（本地 HTTP 接收）
    # ------------------------------------------------------------------
    backup = backups.create_database_backup()
    dir_target = offsite.save_target("本地异地", "dir", {"path": str(tmp_path / "offsite-dir")})
    upload = offsite.upload_backup(backup["filename"], dir_target["id"])
    remote_file = tmp_path / "offsite-dir" / backup["filename"]
    assert remote_file.is_file() and upload["sha256"] == hashlib.sha256(remote_file.read_bytes()).hexdigest(), upload
    enc_upload = offsite.upload_backup(backup["filename"], dir_target["id"], encrypt=True)
    assert enc_upload["filename"].endswith(".enc") and (tmp_path / "offsite-dir" / enc_upload["filename"]).is_file(), enc_upload
    assert offsite.test_target(dir_target["id"])["ok"] is True
    assert offsite.uploads(10)[0]["status"] == "success"

    s3_seen = {}

    class S3Handler(BaseHTTPRequestHandler):
        def _handle(self, method: str):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            s3_seen[method] = {"path": self.path, "auth": self.headers.get("Authorization", ""), "body": body,
                               "amz_date": self.headers.get("X-Amz-Date", "")}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def do_PUT(self):  # noqa: N802
            self._handle("PUT")

        def do_DELETE(self):  # noqa: N802
            self._handle("DELETE")

        def log_message(self, *args):
            pass

    s3_server = HTTPServer(("127.0.0.1", 0), S3Handler)
    threading.Thread(target=s3_server.serve_forever, daemon=True).start()
    try:
        os.environ["PANEL_OFFSITE_S3_ACCESS_KEY"] = "test-access-key"
        os.environ["PANEL_OFFSITE_S3_SECRET_KEY"] = "test-secret-key"
        os.environ["PANEL_OFFSITE_S3_REGION"] = "us-east-1"
        s3_target = offsite.save_target("S3", "s3", {
            "endpoint": f"http://127.0.0.1:{s3_server.server_port}", "bucket": "panel-backups",
            "region": "us-east-1", "prefix": "daily/",
        })
        s3_upload = offsite.upload_backup(backup["filename"], s3_target["id"])
        assert s3_upload["remote_path"].endswith(f"/panel-backups/daily/{backup['filename']}"), s3_upload
        assert s3_seen["PUT"]["auth"].startswith("AWS4-HMAC-SHA256 Credential=test-access-key/"), s3_seen["PUT"]
        assert hashlib.sha256(s3_seen["PUT"]["body"]).hexdigest() == s3_upload["sha256"]
        assert s3_seen["PUT"]["amz_date"]
        assert offsite.test_target(s3_target["id"])["ok"] is True
        assert offsite.delete_target(s3_target["id"])["deleted"] == s3_target["id"]
        try:
            offsite.save_target("bad", "s3", {"endpoint": "ftp://x", "bucket": "b"})
            raise AssertionError("invalid s3 endpoint was accepted")
        except ValueError:
            pass
    finally:
        for key in ("PANEL_OFFSITE_S3_ACCESS_KEY", "PANEL_OFFSITE_S3_SECRET_KEY", "PANEL_OFFSITE_S3_REGION"):
            os.environ.pop(key, None)
        s3_server.shutdown()

    # ------------------------------------------------------------------
    # 8) MySQL 在线自动恢复（替身命令链）：成功 + 校验失败自动回滚
    # ------------------------------------------------------------------
    sql_file = backup_dir / "mysql-appdb-20260101-000000.sql"
    sql_file.write_text("-- MySQL dump\nCREATE TABLE t (id INT);\n", encoding="utf-8")
    db.add_backup_record(sql_file.name, "mysql", sql_file.stat().st_size, "127.0.0.1:3306/appdb", "unit")
    os.environ["PATH"] = str(fake_bin) + os.pathsep + old_path
    try:
        restored = database_ops.automatic_restore("mysql", sql_file.name, "appdb", "127.0.0.1", 3306, "root", "pw", actor=admin)
        assert restored["status"] == "success" and restored["tables"] == 5, restored
        mysql_log = Path(os.environ["FAKE_MYSQL_LOG"]).read_text(encoding="utf-8", errors="replace")
        assert "CREATE TABLE t" in mysql_log, mysql_log[:200]
        assert db.list_restore_reports(1)[0]["status"] == "success"

        os.environ["FAKE_MYSQL_VERIFY_ZERO"] = "1"
        try:
            database_ops.automatic_restore("mysql", sql_file.name, "appdb", "127.0.0.1", 3306, "root", "pw", actor=admin)
            raise AssertionError("zero-table verification was accepted")
        except Exception as exc:
            assert "回滚" in str(exc), exc
        finally:
            os.environ.pop("FAKE_MYSQL_VERIFY_ZERO", None)
        report = db.list_restore_reports(1)[0]
        assert report["status"] == "rolled_back" and report["kind"] == "database", report
        try:
            database_ops.automatic_restore("redis", "x.rdb", "0", "127.0.0.1", 6379)
            raise AssertionError("redis auto restore should be rejected")
        except ValueError:
            pass
    finally:
        os.environ["PATH"] = old_path

    # ------------------------------------------------------------------
    # 9) SQLite 在线自动替换恢复（面板库）
    # ------------------------------------------------------------------
    sqlite_backup = backups.create_database_backup()
    db.set_setting("marker_after_backup", "should-disappear-after-restore")
    assert db.get_setting("marker_after_backup") is not None
    auto = backup_ops.automatic_restore_sqlite(sqlite_backup["filename"], user=admin)
    assert auto["status"] == "success" and auto["integrity"] == "ok", auto
    assert db.get_setting("marker_after_backup") is None, "restore did not replace live database content"
    assert db.list_change_tx(1)[0]["action"] == "database_restore"
    # 恢复后可用恢复前快照回滚
    pre_name = auto["prebackup"]
    rb = change_tx.manual_rollback(db.list_change_tx(1)[0]["id"], admin)
    assert rb["rolled_back"] is True, rb
    assert db.get_setting("marker_after_backup") == "should-disappear-after-restore", "rollback did not restore pre-restore snapshot"

    bad = backup_dir / "broken.sqlite"
    bad.write_bytes(b"this is not sqlite")
    db.add_backup_record(bad.name, "database", bad.stat().st_size, "", "broken")
    try:
        backup_ops.automatic_restore_sqlite(bad.name, user=admin)
        raise AssertionError("corrupted sqlite backup was accepted")
    except ValueError:
        pass

print("V10_UNIT_TESTS_OK")
