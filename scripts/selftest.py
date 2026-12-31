#!/usr/bin/env python3
"""Local smoke test for Server Panel. Starts an isolated server on 127.0.0.1."""
from __future__ import annotations


import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent


def request(opener, base, method, path, payload=None, csrf=None, raw=None):
    url = base + path
    headers = {}
    data = None
    if raw is not None:
        data = raw
        headers["Content-Type"] = "application/octet-stream"
    elif payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if csrf and method.upper() != "GET":
        headers["X-CSRF-Token"] = csrf
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=10) as resp:
            body = resp.read().decode()
            return resp.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return e.code, parsed


def ws_terminal_roundtrip(base: str, cookie: str, command: bytes | None = None) -> bytes:
    """最小 WebSocket 客户端：握手 → 发送一帧文本命令 → 读回显（服务端帧不带掩码）。"""
    import base64
    import socket
    import struct

    host, port = base.replace("http://", "").split(":")
    sock = socket.create_connection((host, int(port)), timeout=15)
    key = base64.b64encode(os.urandom(16)).decode()
    request_text = (
        f"GET /api/terminal/ws HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
        f"Cookie: {cookie}\r\n\r\n"
    )
    sock.sendall(request_text.encode("ascii"))
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    assert b" 101 " in head.split(b"\r\n")[0], head[:200]
    payload = command or (b"echo ws-ok\r\n" if os.name == "nt" else b"echo ws-ok\n")
    mask = os.urandom(4)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(bytes([0x81, 0x80 | len(payload)]) + mask + masked)
    data = rest
    collected = b""
    deadline = time.time() + 20
    while time.time() < deadline and b"ws-ok" not in collected:
        sock.settimeout(1.0)
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            break
        data += chunk
        while True:
            if len(data) < 2:
                break
            b0, b1 = data[0], data[1]
            ln = b1 & 0x7F
            idx = 2
            if ln == 126:
                if len(data) < 4:
                    break
                ln = struct.unpack(">H", data[2:4])[0]
                idx = 4
            elif ln == 127:
                if len(data) < 10:
                    break
                ln = struct.unpack(">Q", data[2:10])[0]
                idx = 10
            if len(data) < idx + ln:
                break
            payload_bytes = data[idx:idx + ln]
            data = data[idx + ln:]
            if (b0 & 0x0F) == 2:
                collected += payload_bytes
    sock.close()
    return collected


def wait_ready(base, proc):
    for _ in range(60):
        if proc.poll() is not None:
            raise RuntimeError(f"server exited: {proc.stderr.read().decode()}")
        try:
            urllib.request.urlopen(base + "/", timeout=1).read()
            return
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("server did not become ready")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="server-panel-test-") as tmp:
        data = Path(tmp) / "data"
        fs = data / "fs"
        backups = data / "backups"
        env = os.environ.copy()
        env.update({
            "PANEL_DATA_DIR": str(data), "PANEL_FILE_ROOT": str(fs),
            "PANEL_BACKUP_DIR": str(backups), "PANEL_HOST": "127.0.0.1",
            "PANEL_PORT": "8791", "PANEL_ADMIN_USER": "admin",
            "PANEL_ADMIN_PASSWORD": "test12345", "PANEL_ENABLE_EXEC": "1",
            "PANEL_NGINX_VALIDATE": "0", "PANEL_NGINX_ROOT": str(data / "nginx"),
            # 旧回归路径直接执行；审批流由 test_v10_units.py / selftest v1.0 段落单独验证
            "PANEL_APPROVAL_ACTIONS": "",
        })
        log = Path(tmp) / "server.log"
        with log.open("w") as lf:
            proc = subprocess.Popen([sys.executable, str(ROOT / "run.py")], cwd=ROOT, env=env, stdout=lf, stderr=subprocess.STDOUT)
        try:
            base = "http://127.0.0.1:8791"
            wait_ready(base, proc)
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
            with opener.open(base + "/", timeout=10) as resp:
                html = resp.read().decode()
                assert resp.status == 200 and "Server Panel" in html
            with opener.open(base + "/static/app.js", timeout=10) as resp:
                js = resp.read().decode()
                assert resp.status == 200 and "loadOverview" in js
            status, body = request(opener, base, "GET", "/api/me")
            assert status == 401, (status, body)
            # v1.1 健康检查：免登录、给看门狗 / Docker HEALTHCHECK 使用
            status, body = request(opener, base, "GET", "/api/health")
            assert status == 200 and body["data"]["status"] == "alive" and body["data"]["version"], (status, body)
            status, body = request(opener, base, "POST", "/api/login", {"username": "admin", "password": "test12345"})
            assert status == 200, (status, body)
            csrf = body["data"]["csrf"]
            status, body = request(opener, base, "GET", "/api/overview")
            assert status == 200 and body["data"]["current"]["cpu"]["cores"] > 0, body
            status, body = request(opener, base, "POST", "/api/files/write", {"path": "hello.txt", "content": "ok"}, csrf)
            assert status == 200, (status, body)
            status, body = request(opener, base, "GET", "/api/files/read?path=hello.txt")
            assert status == 200 and body["data"]["content"] == "ok", body
            status, body = request(opener, base, "POST", "/api/terminal/exec", {"command": "echo panel-ok"}, csrf)
            assert status == 200 and "panel-ok" in body["data"]["stdout"], body
            status, body = request(opener, base, "POST", "/api/backups/create-database", {}, csrf)
            assert status == 200 and body["data"]["filename"].endswith(".sqlite"), body
            status, body = request(opener, base, "GET", "/api/backups")
            assert status == 200 and body["data"]["items"], body
            for path in ("/api/sites", "/api/firewall", "/api/cron", "/api/audit", "/api/me"):
                status, body = request(opener, base, "GET", path)
                assert status == 200, (path, status, body)
            backup_name = request(opener, base, "GET", "/api/backups")[1]["data"]["items"][0]["filename"]
            with opener.open(base + "/api/backups/download?filename=" + backup_name, timeout=10) as resp:
                raw = resp.read()
                assert resp.status == 200 and len(raw) > 100, "backup download failed"
                assert raw[:2] == b"\x1f\x8b" or raw[:15] == b"SQLite format 3", raw[:32]
            # v0.4 文件高级操作与回收站
            status, body = request(opener, base, "POST", "/api/files/mkdir", {"path": "ops"}, csrf)
            assert status == 200, (status, body)
            status, body = request(opener, base, "POST", "/api/files/write", {"path": "ops/a.txt", "content": "a"}, csrf)
            assert status == 200, (status, body)
            status, body = request(opener, base, "POST", "/api/files/move", {"source": "ops/a.txt", "target": "ops/moved.txt"}, csrf)
            assert status == 200 and body["data"]["name"] == "moved.txt", body
            status, body = request(opener, base, "POST", "/api/files/copy", {"source": "ops/moved.txt", "target": "ops/copied.txt"}, csrf)
            assert status == 200 and body["data"]["name"] == "copied.txt", body
            status, body = request(opener, base, "POST", "/api/files/chmod", {"path": "ops/moved.txt", "mode": "600"}, csrf)
            if os.name == "nt":
                # Windows 上 os.chmod 只能切换只读位，不校验 POSIX 权限位
                assert status == 200, (status, body)
            else:
                assert status == 200 and body["data"]["mode"] in ("600", "0o600"), body
            status, body = request(opener, base, "POST", "/api/files/archive", {"paths": ["ops/moved.txt"], "archive_name": "ops.zip"}, csrf)
            assert status == 200 and body["data"]["name"] == "ops.zip", body
            status, body = request(opener, base, "POST", "/api/files/extract", {"archive": "ops.zip", "destination": "ops/unzipped"}, csrf)
            assert status == 200 and body["data"]["extracted"] == 1, body
            status, body = request(opener, base, "POST", "/api/files/archive", {"paths": ["ops/moved.txt"], "archive_name": "ops.tar.gz"}, csrf)
            assert status == 200 and body["data"]["name"] == "ops.tar.gz", body
            status, body = request(opener, base, "POST", "/api/files/extract", {"archive": "ops.tar.gz", "destination": "ops/tar-extracted"}, csrf)
            assert status == 200 and body["data"]["extracted"] == 1, body
            status, body = request(opener, base, "POST", "/api/files/delete", {"path": "ops/copied.txt"}, csrf)
            assert status == 200 and body["data"]["original"].replace("\\", "/").endswith("ops/copied.txt"), body
            status, body = request(opener, base, "GET", "/api/files/trash")
            assert status == 200 and body["data"]["items"], body
            trash_id = body["data"]["items"][0]["id"]
            status, body = request(opener, base, "POST", "/api/files/trash/restore", {"id": trash_id}, csrf)
            assert status == 200, (status, body)

            # v0.4 命令历史与默认 sudo 拒绝
            status, body = request(opener, base, "POST", "/api/terminal/exec", {"command": "echo history-ok"}, csrf)
            assert status == 200, (status, body)
            status, body = request(opener, base, "GET", "/api/terminal/history?limit=10")
            assert status == 200 and any("history-ok" in x["command"] for x in body["data"]["items"]), body
            command_id = next(x["id"] for x in body["data"]["items"] if "history-ok" in x["command"])
            with opener.open(base + f"/api/terminal/download?id={command_id}", timeout=10) as resp:
                command_text = resp.read().decode()
                assert resp.status == 200 and "history-ok" in command_text
            status, body = request(opener, base, "POST", "/api/terminal/exec", {"command": "sudo whoami"}, csrf)
            assert status == 403 and "sudo" in body.get("error", ""), (status, body)

            # v0.4 监控持久化、范围查询和 CSV 导出
            for _ in range(8):
                status, body = request(opener, base, "GET", "/api/overview")
                assert status == 200, body
                status, body = request(opener, base, "GET", "/api/monitor/query?limit=10")
                if status == 200 and body["data"]["items"]:
                    break
                time.sleep(0.7)
            assert status == 200 and body["data"]["items"], "monitor samples not persisted"
            with opener.open(base + "/api/monitor/export?limit=10", timeout=10) as resp:
                csv_text = resp.read().decode()
                assert resp.status == 200 and "created_at,cpu,mem" in csv_text

            # v0.9 multi-user management, role enforcement and session revocation.
            # Run before the intentional admin login-lockout scenario below.
            status, body = request(opener, base, "GET", "/api/users")
            assert status == 200 and body["data"]["items"], body
            assert all("password_hash" not in u and "salt" not in u for u in body["data"]["items"])
            status, body = request(opener, base, "POST", "/api/users/create", {
                "username": "smoke_viewer", "password": "Smoke12345", "role": "viewer",
            }, csrf)
            assert status == 200 and body["data"]["id"] > 1, body
            smoke_user_id = body["data"]["id"]

            viewer_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
            status, body = request(viewer_opener, base, "POST", "/api/login", {
                "username": "smoke_viewer", "password": "Smoke12345",
            })
            assert status == 200, body
            viewer_csrf = body["data"]["csrf"]
            status, body = request(viewer_opener, base, "GET", "/api/users")
            assert status == 403, (status, body)
            status, body = request(viewer_opener, base, "POST", "/api/files/write", {
                "path": "viewer-should-deny.txt", "content": "x",
            }, viewer_csrf)
            assert status == 403, (status, body)

            status, body = request(opener, base, "POST", "/api/users/password", {
                "id": smoke_user_id, "password": "Reset12345",
            }, csrf)
            assert status == 200, body
            status, body = request(viewer_opener, base, "GET", "/api/me")
            assert status == 401, (status, body)

            status, body = request(opener, base, "POST", "/api/users/enabled", {
                "id": smoke_user_id, "enabled": False,
            }, csrf)
            assert status == 200, body
            # Disabled-login rejection is covered by test_v09_units.py; avoid
            # adding an IP login failure before the dedicated lockout scenario.
            status, body = request(opener, base, "POST", "/api/users/enabled", {
                "id": smoke_user_id, "enabled": True,
            }, csrf)
            assert status == 200, body
            status, body = request(opener, base, "POST", "/api/users/role", {
                "id": smoke_user_id, "role": "operator",
            }, csrf)
            assert status == 200, body
            status, body = request(opener, base, "POST", "/api/users/delete", {
                "id": smoke_user_id,
            }, csrf)
            assert status == 200, body

            # v0.4 安全补强
            status, body = request(opener, base, "GET", "/api/files/read?path=../../etc/passwd")
            assert status in (400, 403), (status, body)
            status, body = request(opener, base, "POST", "/api/files/write", {"path": "csrf.txt", "content": "x"}, None)
            assert status == 403, (status, body)
            status, body = request(opener, base, "POST", "/api/backups/create-files", {"paths": ["/etc/passwd"], "note": "should-deny"}, csrf)
            assert status == 403, (status, body)
            # v0.5 Nginx 模板/diff/备份/回滚（本地配置写入，不执行真实 nginx）
            site_payload = {"name": "v05demo", "domain": "v05.example", "root": "/var/www/v05", "upstream": "127.0.0.1:18099", "cache": True, "rate_limit": True, "security_headers": True}
            status, body = request(opener, base, "POST", "/api/sites/template", site_payload, csrf)
            assert status == 200 and "proxy_pass http://127.0.0.1:18099" in body["data"]["config"], body
            initial_conf = body["data"]["config"]
            status, body = request(opener, base, "POST", "/api/sites/save", {"name": "v05demo", "content": initial_conf}, csrf)
            assert status == 200 and body["data"]["validation"]["validated"] is False, body
            changed_conf = initial_conf + "# v05 local diff marker\n"
            status, body = request(opener, base, "POST", "/api/sites/diff", {"name": "v05demo", "content": changed_conf}, csrf)
            assert status == 200 and "v05 local diff marker" in body["data"]["diff"], body
            status, body = request(opener, base, "POST", "/api/sites/save", {"name": "v05demo", "content": changed_conf}, csrf)
            assert status == 200 and body["data"]["backup"] and body["data"]["backup"]["filename"], body
            status, body = request(opener, base, "GET", "/api/sites/backups?name=v05demo")
            assert status == 200 and body["data"]["items"], body
            rollback_file = body["data"]["items"][0]["filename"]
            status, body = request(opener, base, "POST", "/api/sites/rollback", {"name": "v05demo", "backup": rollback_file}, csrf)
            assert status == 200 and body["data"]["restored_from"] == rollback_file, body
            status, body = request(opener, base, "GET", "/api/sites/config?name=v05demo")
            assert status == 200 and "v05 local diff marker" not in body["data"]["content"], body

            # v0.5 备份校验、保留策略、文件恢复和数据库暂存恢复
            status, body = request(opener, base, "POST", "/api/backups/create-files", {"paths": ["hello.txt"], "note": "v05"}, csrf)
            assert status == 200, body
            file_backup = body["data"]["filename"]
            status, body = request(opener, base, "GET", "/api/backup/verify?filename=" + file_backup)
            assert status == 200 and body["data"]["status"] == "ok" and len(body["data"]["sha256"]) == 64, body
            status, body = request(opener, base, "POST", "/api/backup/restore-files", {"filename": file_backup, "destination": "v05-restore"}, csrf)
            assert status == 200 and body["data"]["entries"] >= 1, body
            restored = list((fs / "v05-restore").rglob("hello.txt"))
            assert restored and restored[0].read_text() == "ok", "restored file missing or mismatched"
            db_status, db_body = request(opener, base, "POST", "/api/backups/create-database", {}, csrf)
            assert db_status == 200 and db_body.get("data", {}).get("filename"), (db_status, db_body)
            db_backup = db_body["data"]["filename"]
            status, body = request(opener, base, "GET", "/api/backup/verify?filename=" + db_backup)
            assert status == 200 and body["data"]["kind"] == "database", body
            status, body = request(opener, base, "POST", "/api/backup/restore-database", {"filename": db_backup}, csrf)
            assert status == 200 and "staging_path" in body["data"] and "instructions" in body["data"], body

            # v0.5 定时备份任务和执行记录
            status, body = request(opener, base, "POST", "/api/backup/jobs/save", {
                "name": "v05-files", "kind": "files", "paths": ["hello.txt"],
                "schedule_type": "interval", "schedule_value": 3600, "retention": 1, "enabled": False,
            }, csrf)
            assert status == 200 and body["data"]["id"] > 0, body
            backup_job_id = body["data"]["id"]
            status, body = request(opener, base, "POST", "/api/backup/jobs/run", {"id": backup_job_id}, csrf)
            assert status == 200 and body["data"]["status"] == "success", body
            status, body = request(opener, base, "GET", "/api/backup/runs?limit=10")
            assert status == 200 and any(x.get("job_id") == backup_job_id and x["status"] == "success" for x in body["data"]["items"]), body

            # v0.5 面板任务成功、超时重试、输出下载和本地告警
            status, body = request(opener, base, "POST", "/api/jobs/save", {
                "name": "v05-ok", "command": "echo v05-job-ok", "schedule_type": "interval",
                "schedule_value": 3600, "timeout_seconds": 5, "retries": 0, "enabled": False,
            }, csrf)
            assert status == 200, body
            ok_job_id = body["data"]["id"]
            status, body = request(opener, base, "POST", "/api/jobs/run", {"id": ok_job_id}, csrf)
            assert status == 200 and body["data"]["status"] == "success", body
            status, body = request(opener, base, "GET", "/api/jobs/runs?limit=10")
            assert status == 200 and body["data"]["items"], body
            ok_run_id = next(x["id"] for x in body["data"]["items"] if x.get("job_id") == ok_job_id)
            with opener.open(base + f"/api/jobs/download?id={ok_run_id}", timeout=10) as resp:
                output = resp.read().decode()
                assert resp.status == 200 and "v05-job-ok" in output
            status, body = request(opener, base, "POST", "/api/jobs/save", {
                "name": "v05-timeout", "command": "sleep 2", "schedule_type": "interval",
                "schedule_value": 3600, "timeout_seconds": 1, "retries": 0, "enabled": False,
            }, csrf)
            assert status == 200, body
            timeout_job_id = body["data"]["id"]
            status, body = request(opener, base, "POST", "/api/jobs/run", {"id": timeout_job_id}, csrf)
            assert status == 200 and body["data"]["status"] == "timeout", body
            status, body = request(opener, base, "GET", "/api/jobs/alerts?limit=10")
            assert status == 200 and any(x.get("source") == "panel_job" and x.get("target") == "v05-timeout" and x.get("status") == "simulated" for x in body["data"]["items"]), body

            # v0.6 cron/timezone/retention/reports/inspection
            status, body = request(opener, base, "POST", "/api/backup/jobs/save", {
                "name": "v06-cron-backup", "kind": "files", "paths": ["hello.txt"],
                "schedule_type": "cron", "schedule_value": "*/5 * * * *",
                "timezone": "Asia/Shanghai", "retention": 2, "retention_days": 7,
                "enabled": True,
            }, csrf)
            assert status == 200 and body["data"]["id"] > 0, body
            v06_backup_job = body["data"]["id"]
            status, body = request(opener, base, "GET", "/api/backup/jobs")
            assert status == 200 and any(
                x["id"] == v06_backup_job and x["schedule_type"] == "cron"
                and x["timezone"] == "Asia/Shanghai" and x["retention_days"] == 7
                and x["next_run_at"] is not None
                for x in body["data"]["items"]
            ), body
            status, body = request(opener, base, "POST", "/api/backup/jobs/toggle",
                                   {"id": v06_backup_job, "enabled": True}, csrf)
            assert status == 200, body
            status, body = request(opener, base, "POST", "/api/backup/inspect", {}, csrf)
            assert status == 200 and {"total", "ok", "invalid", "missing"} <= set(body["data"]), body
            status, body = request(opener, base, "GET", "/api/backup/reports?limit=10")
            assert status == 200 and isinstance(body["data"]["items"], list), body

            status, body = request(opener, base, "POST", "/api/jobs/save", {
                "name": "v06-cron-panel", "command": "echo v06-cron",
                "schedule_type": "cron", "schedule_value": "0 9 * * 1-5",
                "timezone": "UTC", "timeout_seconds": 5, "retries": 0, "enabled": True,
            }, csrf)
            assert status == 200 and body["data"]["id"] > 0, body
            status, body = request(opener, base, "GET", "/api/jobs")
            assert status == 200 and any(
                x["schedule_type"] == "cron" and x["schedule_value"] == "0 9 * * 1-5"
                and x["next_run_at"] is not None for x in body["data"]["items"]
            ), body

            # v0.6 systemd/process/database endpoints. No real service mutation without confirm.
            status, body = request(opener, base, "GET", "/api/system/services?name=nginx")
            assert status == 200 and "available" in body["data"], body
            status, body = request(opener, base, "GET", "/api/system/processes?limit=10")
            assert status == 200 and "items" in body["data"], body
            status, body = request(opener, base, "GET", "/api/system/service/logs?name=nginx&lines=20")
            assert status == 200, body
            status, body = request(opener, base, "POST", "/api/system/service/action",
                                   {"name": "nginx", "action": "restart", "confirm": False}, csrf)
            assert status == 400, (status, body)
            status, body = request(opener, base, "GET", "/api/databases/status")
            assert status == 200 and all(k in body["data"] for k in ("mysql", "postgresql", "redis")), body
            status, body = request(opener, base, "POST", "/api/databases/backup", {
                "kind": "mysql", "database": "bad/name", "host": "127.0.0.1",
                "port": 3306, "user": "root", "password": "must-not-be-logged",
            }, csrf)
            assert status == 400 and "数据库名" in body.get("error", ""), (status, body)

            # v0.8 scheduler health, retention policy, drill and recovery verification plan
            status, body = request(opener, base, "GET", "/api/scheduler/health")
            assert status == 200 and "locks" in body["data"], body
            status, body = request(opener, base, "POST", "/api/backup/jobs/save", {
                "name": "v08-retention", "kind": "files", "paths": ["hello.txt"],
                "schedule_type": "cron", "schedule_value": "0 3 * * *",
                "retention": 1, "retention_days": 30, "retention_weekly": 4,
                "retention_monthly": 6, "missed_policy": "catch_up", "max_catchup": 3,
                "enabled": False,
            }, csrf)
            assert status == 200, body
            v08_job = body["data"]["id"]
            status, body = request(opener, base, "GET", "/api/backup/jobs")
            assert status == 200 and any(
                x["id"] == v08_job and x["retention_weekly"] == 4
                and x["retention_monthly"] == 6 and x["missed_policy"] == "catch_up"
                and x["max_catchup"] == 3 for x in body["data"]["items"]
            ), body
            status, body = request(opener, base, "POST", "/api/backups/create-files",
                                   {"paths": ["hello.txt"], "note": "v08-drill"}, csrf)
            assert status == 200, body
            drill_backup = body["data"]["filename"]
            status, body = request(opener, base, "POST", "/api/backup/drill",
                                   {"filename": drill_backup}, csrf)
            assert status == 200 and body["data"]["drill"]["restore_ready"] is True, body
            status, body = request(opener, base, "GET", "/api/security/info")
            assert status == 200 and "backup_key_rotation" in body["data"], body
            status, body = request(opener, base, "POST", "/api/databases/restore-plan", {
                "kind": "mysql", "filename": drill_backup, "database": "appdb",
                "host": "127.0.0.1", "port": 3306, "user": "root",
            }, csrf)
            assert status == 200 and all(k in body["data"] for k in (
                "prebackup_command", "verify_command", "rollback_command",
            )), body

            # v0.9 mobile drawer and responsive shell markers
            with opener.open(base + "/", timeout=10) as resp:
                html = resp.read().decode()
            assert all(marker in html for marker in (
                'id="nav-toggle"', 'id="nav-overlay"', 'id="view-users"',
                'data-view="users"', "v1.4.0",
            )), html[-500:]
            with opener.open(base + "/static/app.js", timeout=10) as resp:
                js = resp.read().decode()
            assert all(marker in js for marker in ("function loadUsers", "setNavOpen", "/api/users/create")), js[-500:]
            with opener.open(base + "/static/styles.css", timeout=10) as resp:
                css = resp.read().decode()
            assert all(marker in css for marker in (
                ".nav-overlay", "translateX(-100%)", "@media(max-width:640px)",
                "grid-template-columns:1fr", "-webkit-overflow-scrolling:touch",
            )), css[-500:]

            # v1.0 HTTPS 证书 / IP 白名单 / 审批流 / 变更事务 / 异地备份 / 自动恢复
            status, body = request(opener, base, "GET", "/api/certs")
            assert status == 200 and isinstance(body["data"]["items"], list), body
            status, body = request(opener, base, "POST", "/api/certs/generate", {
                "name": "v10demo", "domains": "v10.example.com www.v10.example.com", "days": 90,
            }, csrf)
            assert status == 200 and body["data"]["name"] == "v10demo" and body["data"]["status"] in ("ok", "expiring"), body
            https_tpl = {"name": "v10https", "domain": "v10.example.com", "root": "/var/www/v10",
                         "https": True, "cert_name": "v10demo", "allow_ips": ["127.0.0.1"]}
            status, body = request(opener, base, "POST", "/api/sites/template", https_tpl, csrf)
            assert status == 200 and "listen 443 ssl http2;" in body["data"]["config"] \
                and "allow 127.0.0.1;" in body["data"]["config"], body
            status, body = request(opener, base, "POST", "/api/certs/delete", {"name": "v10demo"}, csrf)
            assert status == 200, body

            status, body = request(opener, base, "GET", "/api/notifications/channels")
            assert status == 200 and "im" in body["data"] and "email" in body["data"], body
            status, body = request(opener, base, "GET", "/api/security/info")
            assert status == 200 and all(k in body["data"] for k in ("ip_allowlist", "approval_policy", "encryption_backend")), body

            status, body = request(opener, base, "GET", "/api/security/ip-allowlist")
            assert status == 200 and body["data"]["current_ip"] == "127.0.0.1", body
            status, body = request(opener, base, "POST", "/api/security/ip-allowlist/save", {"enabled": True, "entries": ["10.0.0.0/8"]}, csrf)
            assert status == 400, (status, body)
            status, body = request(opener, base, "POST", "/api/security/ip-allowlist/save", {"enabled": True, "entries": ["127.0.0.1"]}, csrf)
            assert status == 200 and body["data"]["enabled"] is True, body
            status, body = request(opener, base, "GET", "/api/me")
            assert status == 200, body
            status, body = request(opener, base, "POST", "/api/security/ip-allowlist/save", {"enabled": False, "entries": ["127.0.0.1"]}, csrf)
            assert status == 200, body

            # 审批流：terminal_exec 需审批 → 申请不执行 → 另一管理员批准后执行
            status, body = request(opener, base, "POST", "/api/approvals/policy", {"actions": ["terminal_exec"]}, csrf)
            assert status == 200 and body["data"]["actions"] == ["terminal_exec"], body
            status, body = request(opener, base, "POST", "/api/terminal/exec", {"command": "echo approval-path"}, csrf)
            assert status == 200 and body["data"].get("approval_required") is True, body
            approval_id = body["data"]["approval_id"]
            status, body = request(opener, base, "POST", "/api/approvals/approve", {"id": approval_id, "note": "self"}, csrf)
            assert status == 403, (status, body)
            status, body = request(opener, base, "POST", "/api/users/create", {
                "username": "smoke_admin2", "password": "Admin2Pass123", "role": "admin",
            }, csrf)
            assert status == 200, body
            admin2_id = body["data"]["id"]
            admin2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
            status, body = request(admin2, base, "POST", "/api/login", {"username": "smoke_admin2", "password": "Admin2Pass123"})
            assert status == 200, body
            admin2_csrf = body["data"]["csrf"]
            status, body = request(admin2, base, "POST", "/api/approvals/approve", {"id": approval_id, "note": "ok"}, admin2_csrf)
            assert status == 200 and body["data"]["status"] == "executed" and "approval-path" in json.dumps(body["data"]["result"]), body
            status, body = request(opener, base, "GET", "/api/approvals?status=executed")
            assert status == 200 and any(x["id"] == approval_id for x in body["data"]["items"]), body
            status, body = request(opener, base, "POST", "/api/approvals/policy", {"actions": []}, csrf)
            assert status == 200 and body["data"]["actions"] == [], body
            status, body = request(opener, base, "POST", "/api/users/delete", {"id": admin2_id}, csrf)
            assert status == 200, body

            status, body = request(opener, base, "GET", "/api/transactions?limit=20")
            assert status == 200 and body["data"]["items"], body
            status, body = request(opener, base, "POST", "/api/transactions/rollback", {"id": 999999}, csrf)
            assert status == 404, (status, body)

            offsite_dir = str(data / "offsite")
            status, body = request(opener, base, "POST", "/api/offsite/targets/save", {
                "name": "v10-dir", "type": "dir", "config": {"path": offsite_dir}, "enabled": True,
            }, csrf)
            assert status == 200 and body["data"]["id"] > 0, body
            offsite_id = body["data"]["id"]
            status, body = request(opener, base, "POST", "/api/offsite/targets/test", {"id": offsite_id}, csrf)
            assert status == 200 and body["data"]["ok"] is True, body
            status, body = request(opener, base, "POST", "/api/offsite/upload", {"filename": db_backup, "target_id": offsite_id, "encrypt": False}, csrf)
            assert status == 200 and body["data"]["status"] == "success", body
            assert (Path(offsite_dir) / db_backup).is_file()
            status, body = request(opener, base, "GET", "/api/offsite/uploads")
            assert status == 200 and body["data"]["items"], body
            status, body = request(opener, base, "POST", "/api/offsite/targets/delete", {"id": offsite_id}, csrf)
            assert status == 200, body

            status, body = request(opener, base, "POST", "/api/backup/restore-database-auto", {"filename": db_backup}, csrf)
            assert status == 200 and body["data"]["status"] == "success", (status, body)

            # v1.0 frontend markers
            with opener.open(base + "/", timeout=10) as resp:
                html = resp.read().decode()
            assert all(marker in html for marker in (
                'data-view="approvals"', 'id="view-approvals"', 'id="view-certs"',
                'id="ip-allowlist-form"', 'id="offsite-panel"', 'id="cert-rows"', 'v1.4.0',
                'data-view="vhosts"', 'data-view="docker"', 'data-view="store"', 'data-view="nodes"',
                'data-view="updates"', 'data-view="webterm"', 'id="acme-issue"', 'id="webterm-screen"',
            )), html[-500:]
            with opener.open(base + "/static/app.js", timeout=10) as resp:
                js = resp.read().decode()
            assert all(marker in js for marker in (
                "function loadCerts", "function loadApprovals", "/api/certs/generate",
                "/api/approvals/approve", "/api/transactions", "function loadOffsite",
                "function loadVhosts", "function loadDocker", "function loadStore", "function loadNodes",
                "function loadUpdates", "function webtermConnect", "/api/terminal/ws",
                "function termFeed", "function termRender", "/api/acme/dns/prepare", "/api/acme/dns/complete",
            )), js[-500:]

            # v1.3：虚拟主机 / Docker / 软件商店 / 节点 / 在线升级 / ACME / WebSocket 终端
            status, body = request(opener, base, "GET", "/api/acme/status")
            assert status == 200 and "directory" in body["data"] and isinstance(body["data"]["pending"], list), (status, body)
            status, body = request(opener, base, "POST", "/api/acme/dns/complete", {"name": "no-such-cert"}, csrf)
            assert status == 404, (status, body)
            status, body = request(opener, base, "GET", "/api/docker/info")
            assert status == 200 and "available" in body["data"], (status, body)
            status, body = request(opener, base, "GET", "/api/store/catalog")
            assert status == 200 and any(x["id"] == "php" for x in body["data"]["items"]), (status, body)
            status, body = request(opener, base, "GET", "/api/updates/history")
            assert status == 200 and isinstance(body["data"]["items"], list), (status, body)
            status, body = request(opener, base, "GET", "/api/nodes")
            assert status == 200 and isinstance(body["data"]["items"], list), (status, body)
            status, body = request(opener, base, "GET", "/api/nodes/agent")
            assert status == 200 and body["data"]["token"], (status, body)

            # 虚拟主机：创建 → 列表 → 暂停 → 恢复 → 删除
            status, body = request(opener, base, "POST", "/api/vhosts/create", {
                "name": "smoke-vh", "domain": "smoke.example.com", "owner_id": 1, "quota_mb": 64,
            }, csrf)
            assert status == 200 and body["data"]["name"] == "smoke-vh", (status, body)
            vh_id = body["data"]["id"]
            status, body = request(opener, base, "GET", "/api/vhosts")
            assert status == 200 and any(v["id"] == vh_id for v in body["data"]["items"]), body
            status, body = request(opener, base, "GET", f"/api/vhosts/quota?id={vh_id}")
            assert status == 200 and body["data"]["quota_bytes"] == 64 * 1024 * 1024, (status, body)
            status, body = request(opener, base, "POST", "/api/vhosts/suspend", {"id": vh_id}, csrf)
            assert status == 200 and body["data"]["status"] == "suspended", (status, body)
            status, body = request(opener, base, "POST", "/api/vhosts/resume", {"id": vh_id}, csrf)
            assert status == 200 and body["data"]["status"] == "active", (status, body)
            status, body = request(opener, base, "POST", "/api/vhosts/delete", {"id": vh_id}, csrf)
            assert status == 200, (status, body)

            # 虚拟主机用户（role=user）：只能读 + 管自己的 vhosts，其它写接口 403
            status, body = request(opener, base, "POST", "/api/users/create", {
                "username": "smoke_vhuser", "password": "VhUser12345", "role": "user",
            }, csrf)
            assert status == 200, (status, body)
            vh_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
            status, body = request(vh_opener, base, "POST", "/api/login", {"username": "smoke_vhuser", "password": "VhUser12345"})
            assert status == 200, (status, body)
            vh_csrf = body["data"]["csrf"]
            status, body = request(vh_opener, base, "GET", "/api/vhosts")
            assert status == 200 and body["data"]["can_manage_all"] is False, (status, body)
            status, body = request(vh_opener, base, "POST", "/api/vhosts/create", {
                "name": "vhuser-site", "domain": "vhuser.example.com",
            }, vh_csrf)
            assert status == 200 and body["data"]["owner_name"] == "smoke_vhuser", (status, body)
            vh_user_vhost = body["data"]["id"]
            status, body = request(vh_opener, base, "POST", "/api/files/write", {"path": "x.txt", "content": "no"}, vh_csrf)
            assert status == 403, (status, body)
            status, body = request(opener, base, "GET", "/api/vhosts")
            assert any(v["id"] == vh_user_vhost for v in body["data"]["items"]), body
            status, body = request(opener, base, "POST", "/api/vhosts/delete", {"id": vh_user_vhost}, csrf)
            assert status == 200, (status, body)

            # 节点：添加 → 列表 → 删除
            status, body = request(opener, base, "POST", "/api/nodes/add", {
                "name": "smoke-node", "host": "127.0.0.1", "port": 9, "mode": "agent", "token": "x",
            }, csrf)
            assert status == 200 and body["data"]["name"] == "smoke-node", (status, body)
            node_id = body["data"]["id"]
            status, body = request(opener, base, "GET", "/api/nodes")
            assert status == 200 and any(n["id"] == node_id for n in body["data"]["items"]), body
            status, body = request(opener, base, "POST", "/api/nodes/delete", {"id": node_id}, csrf)
            assert status == 200, (status, body)

            # WebSocket 终端：真实握手 + 发一行命令 + 读回显
            cj = next((h.cookiejar for h in opener.handlers if hasattr(h, "cookiejar")), None)
            cookie = "; ".join(f"{c.name}={c.value}" for c in cj) if cj else ""
            ws_echo = ws_terminal_roundtrip(base, cookie)
            assert b"ws-ok" in ws_echo, ws_echo[:300]

            lock_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
            for i in range(5):
                status, body = request(lock_opener, base, "POST", "/api/login", {"username": "admin", "password": "wrong-pass"})
                assert status == 401, (i, status, body)
            status, body = request(lock_opener, base, "POST", "/api/login", {"username": "admin", "password": "wrong-pass"})
            assert status == 429, (status, body)

            status, body = request(opener, base, "POST", "/api/logout", {}, csrf)
            assert status == 200, (status, body)
            print("SMOKE_TEST_OK")
            return 0
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            print(log.read_text(errors="replace")[-2000:], file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
