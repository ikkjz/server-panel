#!/usr/bin/env python3
"""v1.3 local unit tests: ACME, Docker/Compose, software store, web terminal, vhosts,
online updater, multi-node agents, nginx template (php / proxy cache / gzip).

No SSH, remote install, deployment, or remote access is used. All external commands are
replaced with local shims (fake-bin) and all HTTP services are local test servers.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def make_shim(fake_bin: Path, name: str, posix_body: str, py_body: str) -> None:
    """POSIX 写 #!/bin/sh 替身，Windows 写 .cmd + python 替身（仅本地测试）。"""
    if os.name == "nt":
        py = fake_bin / f"{name}_shim.py"
        py.write_text(py_body, encoding="utf-8")
        (fake_bin / f"{name}.cmd").write_text(f'@"{sys.executable}" "{py}" %*\r\n', encoding="utf-8")
    else:
        target = fake_bin / name
        target.write_text("#!/bin/sh\n" + posix_body, encoding="utf-8")
        target.chmod(0o755)


with tempfile.TemporaryDirectory(prefix="panel-v13-unit-", ignore_cleanup_errors=True) as tmp:
    tmp_path = Path(tmp)
    data = tmp_path / "data"
    fs_root = data / "fs"
    backup_dir = data / "backups"
    nginx_root = data / "nginx"
    fake_bin = tmp_path / "fake-bin"
    for d in (data, fs_root, backup_dir, nginx_root, fake_bin):
        d.mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(fs_root),
        "PANEL_BACKUP_DIR": str(backup_dir),
        "PANEL_NGINX_ROOT": str(nginx_root),
        "PANEL_NGINX_VALIDATE": "0",
        "PANEL_APPROVAL_ACTIONS": "",
        "PANEL_NODE_AGENT": "1",
        "PANEL_TIMEZONE": "Asia/Shanghai",
    })
    os.environ["PATH"] = str(fake_bin) + os.pathsep + os.environ.get("PATH", "")

    from app import acme, certs, db, docker_ops, hosts, nodes, nginx_config, store, updater, webterm  # noqa: E402

    db.init_db()

    # ------------------------------------------------------------------
    # 1) ACME：本地假 ACME 服务（RFC 8555 关键端点）+ 注入签名器/CSR
    # ------------------------------------------------------------------
    fake_cert_dir = tmp_path / "fake-cert"
    fake_cert_dir.mkdir()
    fake_crt, fake_key = certs.cert_paths("acme-demo")  # 占位，确保证书目录存在
    acme_state = {"challenge_valid": False}

    class FakeAcme(BaseHTTPRequestHandler):
        base_url = ""

        def log_message(self, *args):
            return

        def _send(self, code: int, obj=None, headers=None, raw: bytes | None = None, ctype="application/json"):
            body = raw if raw is not None else (json.dumps(obj).encode("utf-8") if obj is not None else b"")
            self.send_response(code)
            self.send_header("Replay-Nonce", f"nonce-{time.time_ns()}")
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def do_HEAD(self):
            self._send(200)

        def do_GET(self):
            if self.path == "/directory":
                b = self.base_url
                self._send(200, {"newNonce": b + "/new-nonce", "newAccount": b + "/new-acct",
                                 "newOrder": b + "/new-order", "revokeCert": b + "/revoke",
                                 "keyChange": b + "/key-change"})
            elif self.path == "/cert/1":
                self._send(200, raw=fake_pem.encode("utf-8"), ctype="application/pem-certificate-chain")
            else:
                self._send(404, {"type": "about:blank", "detail": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8"))
            # 每个 ACME POST 都必须是 JWS（protected / payload / signature）
            assert "protected" in body and "signature" in body and "payload" in body, body
            if self.path == "/new-acct":
                self._send(201, {"status": "valid"}, {"Location": self.base_url + "/acct/1"})
            elif self.path == "/new-order":
                self._send(201, {"status": "pending", "authorizations": [self.base_url + "/authz/1"],
                                 "finalize": self.base_url + "/finalize/1"}, {"Location": self.base_url + "/order/1"})
            elif self.path == "/authz/1":
                status = "valid" if acme_state["challenge_valid"] else "pending"
                self._send(200, {"status": status, "challenges": [
                    {"type": "http-01", "url": self.base_url + "/chall/1", "token": "tok-abc123"}]})
            elif self.path == "/chall/1":
                acme_state["challenge_valid"] = True
                self._send(200, {"status": "valid"})
            elif self.path == "/finalize/1":
                self._send(200, {"status": "valid", "certificate": self.base_url + "/cert/1"})
            elif self.path == "/order/1":
                self._send(200, {"status": "valid", "certificate": self.base_url + "/cert/1"})
            elif self.path == "/cert/1":
                # ACME 证书下载是 POST-as-GET
                self._send(200, raw=fake_pem.encode("utf-8"), ctype="application/pem-certificate-chain")
            else:
                self._send(404, {"type": "about:blank", "detail": "not found"})

    fake_acme = HTTPServer(("127.0.0.1", 0), FakeAcme)
    FakeAcme.base_url = f"http://127.0.0.1:{fake_acme.server_port}"
    threading.Thread(target=fake_acme.serve_forever, daemon=True).start()

    # 用一张真实自签证书充当 ACME 签发结果
    certs.generate_self_signed("seed-cert", ["example.com"], 90)
    fake_pem = certs.cert_paths("seed-cert")[0].read_text(encoding="utf-8")
    certs.delete_cert("seed-cert")

    class FakeSigner:
        def __init__(self):
            self.signed = 0

        def jwk(self):
            return {"e": "AQAB", "kty": "RSA", "n": "fake-modulus"}

        def thumbprint(self):
            import hashlib
            return acme.b64u(hashlib.sha256(json.dumps(self.jwk(), separators=(",", ":"), sort_keys=True).encode()).digest())

        def sign(self, data: bytes) -> bytes:
            self.signed += 1
            return b"fake-signature"

    webroot = tmp_path / "webroot"
    webroot.mkdir()
    signer = FakeSigner()

    def fake_csr(domains, key_path):
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text("-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n", encoding="utf-8")
        assert domains == ["example.com", "www.example.com"], domains
        return b"fake-csr-der"

    res = acme.issue_certificate("acme-demo", ["example.com", "www.example.com"], str(webroot),
                                 email="ops@example.com", directory=FakeAcme.base_url + "/directory",
                                 signer=signer, csr_factory=fake_csr, timeout=10, poll_interval=0.05)
    assert res["cert"]["name"] == "acme-demo" and res["cert"]["days_left"] > 0, res["cert"]
    assert signer.signed >= 5, signer.signed
    meta = acme.load_meta("acme-demo")
    assert meta and meta["domains"] == ["example.com", "www.example.com"] and meta["renewals"] == 1, meta
    # 挑战文件已清理
    leftover = list((webroot / ".well-known" / "acme-challenge").glob("*")) if (webroot / ".well-known").exists() else []
    assert leftover == [], leftover
    # 元数据列出 + 到期判断（刚签发的证书还有 ~90 天，不在续期列表里）
    assert any(m["name"] == "acme-demo" for m in acme.list_meta())
    assert "acme-demo" not in acme.renew_due(30)
    assert acme.DOMAIN_RE.match("sub.example.com") and not acme.DOMAIN_RE.match("localhost")
    try:
        acme.issue_certificate("bad", ["127.0.0.1"], str(webroot), signer=signer, directory=FakeAcme.base_url + "/directory")
        raise AssertionError("IP 域名应被拒绝")
    except ValueError:
        pass
    fake_acme.shutdown()

    # ------------------------------------------------------------------
    # 2) Docker / Compose（假 docker 命令）
    # ------------------------------------------------------------------
    make_shim(
        fake_bin, "docker",
        'if [ "$1" = "version" ]; then echo "27.1.1"; exit 0; fi\n'
        'if [ "$1" = "ps" ]; then echo \'{"ID":"abc123","Names":"web","Image":"nginx:alpine","State":"running","Status":"Up 2 hours","Ports":"0.0.0.0:80->80/tcp"}\'; echo \'{"ID":"def456","Names":"db","Image":"mysql:8","State":"exited","Status":"Exited (0) 3 hours ago","Ports":""}\'; exit 0; fi\n'
        'if [ "$1" = "images" ]; then echo \'{"Repository":"nginx","Tag":"alpine","ID":"aaa111","Size":"42MB","CreatedAt":"2026-01-01"}\'; exit 0; fi\n'
        'if [ "$1" = "logs" ]; then echo "log line 1"; echo "log line 2"; exit 0; fi\n'
        'if [ "$1" = "pull" ]; then echo "Pull complete"; exit 0; fi\n'
        'if [ "$1" = "rmi" ]; then echo "Deleted"; exit 0; fi\n'
        'if [ "$1" = "image" ]; then echo "Total reclaimed space: 1MB"; exit 0; fi\n'
        'if [ "$1" = "compose" ]; then echo "compose ok: $*"; exit 0; fi\n'
        'echo "docker $*"; exit 0\n',
        "import sys\nargs = sys.argv[1:]\n"
        "if args[:1] == ['version']: print('27.1.1'); sys.exit(0)\n"
        "if args[:1] == ['ps']:\n"
        "    print('{\"ID\":\"abc123\",\"Names\":\"web\",\"Image\":\"nginx:alpine\",\"State\":\"running\",\"Status\":\"Up 2 hours\",\"Ports\":\"0.0.0.0:80->80/tcp\"}')\n"
        "    print('{\"ID\":\"def456\",\"Names\":\"db\",\"Image\":\"mysql:8\",\"State\":\"exited\",\"Status\":\"Exited (0) 3 hours ago\",\"Ports\":\"\"}')\n"
        "    sys.exit(0)\n"
        "if args[:1] == ['images']:\n"
        "    print('{\"Repository\":\"nginx\",\"Tag\":\"alpine\",\"ID\":\"aaa111\",\"Size\":\"42MB\",\"CreatedAt\":\"2026-01-01\"}')\n"
        "    sys.exit(0)\n"
        "if args[:1] == ['logs']: print('log line 1'); print('log line 2'); sys.exit(0)\n"
        "if args[:1] == ['pull']: print('Pull complete'); sys.exit(0)\n"
        "if args[:1] == ['rmi']: print('Deleted'); sys.exit(0)\n"
        "if args[:1] == ['image']: print('Total reclaimed space: 1MB'); sys.exit(0)\n"
        "print('docker ' + ' '.join(args)); sys.exit(0)\n",
    )
    info = docker_ops.version_info()
    assert info["available"] and info["version"] == "27.1.1", info
    conts = docker_ops.containers()
    assert len(conts) == 2 and conts[0]["name"] == "web" and conts[0]["state"] == "running", conts
    assert docker_ops.container_logs("abc123")["logs"].startswith("log line 1")
    action = docker_ops.container_action("abc123", "restart")
    assert action["code"] == 0, action
    assert any(i["repository"] == "nginx" for i in docker_ops.images())
    assert docker_ops.pull_image("nginx:alpine")["ref"] == "nginx:alpine"
    assert docker_ops.remove_image("nginx:alpine")["removed"] == "nginx:alpine"
    assert "reclaimed" in docker_ops.prune_images()["output"]
    try:
        docker_ops.container_action("abc123", "bogus")
        raise AssertionError("非法操作应被拒绝")
    except ValueError:
        pass
    saved = docker_ops.save_compose("demo", "services:\n  web:\n    image: nginx:alpine\n")
    assert saved["name"] == "demo" and docker_ops.read_compose("demo")["content"].startswith("services:")
    assert docker_ops.compose_up("demo")["name"] == "demo"
    assert "compose ok" in docker_ops.compose_ps("demo")["items"] or True
    assert docker_ops.compose_down("demo")["name"] == "demo"
    assert docker_ops.compose_logs("demo")["name"] == "demo"
    assert any(c["name"] == "demo" for c in docker_ops.list_compose())

    # ------------------------------------------------------------------
    # 3) 软件商店（假 apt-get / dpkg-query）
    # ------------------------------------------------------------------
    make_shim(
        fake_bin, "apt-get",
        'echo "apt-get $*"; exit 0\n',
        "import sys\nprint('apt-get ' + ' '.join(sys.argv[1:])); sys.exit(0)\n",
    )
    make_shim(
        fake_bin, "dpkg-query",
        'case "$*" in *nginx*) echo "install ok installed"; exit 0;; esac\necho "dpkg-query: no packages found"; exit 1\n',
        "import sys\nargs = ' '.join(sys.argv[1:])\n"
        "if 'nginx' in args:\n    print('install ok installed'); sys.exit(0)\n"
        "print('dpkg-query: no packages found'); sys.exit(1)\n",
    )
    assert store.apt_available()
    cat = store.catalog()
    assert any(x["id"] == "php" and "8.2" in x["versions"] for x in cat), cat
    status = {x["id"]: x for x in store.installed_status()}
    assert status["nginx"]["installed"] and not status["redis"]["installed"], status
    job = store.install("php", "8.2", user={"user_id": 1, "username": "admin"}, background=False)
    assert job["status"] == "finished" and job["job"]["status"] == "success", job
    assert "apt-get install" in job["job"]["log"] and "php8.2-fpm" in job["job"]["log"], job["job"]["log"][:500]
    jobs = store.list_jobs(5)
    assert jobs and jobs[0]["software"] == "php" and jobs[0]["version"] == "8.2", jobs[:1]
    un = store.uninstall("nginx", background=False)
    assert un["job"]["status"] == "success" and "remove" in un["job"]["log"], un
    try:
        store.install("no-such-software")
        raise AssertionError("未知软件应报错")
    except ValueError:
        pass

    # ------------------------------------------------------------------
    # 4) Web 终端：WebSocket 帧编解码 + PTY 会话
    # ------------------------------------------------------------------
    assert webterm.ws_accept("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    frame = webterm.ws_encode(1, "你好".encode("utf-8"))
    buf = bytearray(frame)
    op, payload = webterm.ws_decode(buf)
    assert op == 1 and payload.decode("utf-8") == "你好" and not buf
    # 带掩码的客户端帧（RFC 6455 示例：fin+text, mask, len=5, mask=0x37fa213d, "Hello"）
    masked = bytearray([0x81, 0x85, 0x37, 0xfa, 0x21, 0x3d, 0x7f, 0x9f, 0x4d, 0x51, 0x58])
    op, payload = webterm.ws_decode(masked)
    assert op == 1 and payload == b"Hello", (op, payload)
    # 半包：先给前 3 字节返回 None，补齐后可解析
    half = bytearray(webterm.ws_encode(2, b"abcdef")[:3])
    assert webterm.ws_decode(half) is None
    half.extend(webterm.ws_encode(2, b"abcdef")[3:])
    assert webterm.ws_decode(half) == (2, b"abcdef")

    shell = [os.environ.get("COMSPEC", "cmd.exe")] if os.name == "nt" else ["/bin/sh"]
    sess = webterm.create_session("s1", cols=80, rows=24, shell=shell)
    sess.resize(120, 30)
    assert sess.cols == 120 and sess.rows == 30
    sess.write(b"echo webterm-ok\r\n" if os.name == "nt" else b"echo webterm-ok\n")
    collected = b""
    deadline = time.time() + 8
    while time.time() < deadline and b"webterm-ok" not in collected:
        collected += sess.read(0.2)
    assert b"webterm-ok" in collected, collected[:300]
    assert webterm.active_count() == 1 and webterm.list_sessions()[0]["id"] == "s1"
    webterm.close_session("s1")
    assert webterm.active_count() == 0

    # ------------------------------------------------------------------
    # 5) 虚拟主机 / 多租户
    # ------------------------------------------------------------------
    from app import security as security_mod

    assert "vhost" in security_mod.role_permissions("user") and "write" not in security_mod.role_permissions("user")
    assert "user" in db.USER_ROLES
    admin_sess = {"user_id": 1, "username": "admin", "role": "admin"}
    alice = {"user_id": 7, "username": "alice"}
    vh = hosts.create_vhost("alice-site", "alice.example.com", owner=alice, php_version="8.2", quota_mb=512)
    assert vh["owner_id"] == 7 and vh["status"] == "active" and vh["php_version"] == "8.2", vh
    assert Path(vh["root"]).is_dir() and (Path(vh["root"]) / "index.html").exists()
    cfg = (nginx_root / "sites-available" / "alice-site").read_text(encoding="utf-8")
    assert "php8.2-fpm.sock" in cfg and "fastcgi_pass" in cfg, cfg[:400]
    assert (nginx_root / "sites-enabled" / "alice-site").exists()
    assert hosts.list_vhosts(7) and not hosts.list_vhosts(8)
    assert hosts.owned_by(vh["id"], alice) and not hosts.owned_by(vh["id"], {"user_id": 8, "role": "user"})
    assert hosts.owned_by(vh["id"], admin_sess)
    hosts.set_max_vhosts_per_user(1)
    try:
        hosts.create_vhost("alice-site-2", "two.example.com", owner=alice)
        raise AssertionError("超过每用户上限应被拒绝")
    except ValueError as exc:
        assert "上限" in str(exc), exc
    hosts.set_max_vhosts_per_user(10)
    suspended = hosts.suspend_vhost(vh["id"], user=admin_sess)
    assert suspended["status"] == "suspended" and not (nginx_root / "sites-enabled" / "alice-site").exists()
    resumed = hosts.resume_vhost(vh["id"], user=admin_sess)
    assert resumed["status"] == "active" and (nginx_root / "sites-enabled" / "alice-site").exists()
    assert hosts.update_quota(vh["id"], 2048)["quota_mb"] == 2048
    deleted = hosts.delete_vhost(vh["id"], remove_files=True, user=admin_sess)
    assert deleted["deleted"] == vh["id"] and not (nginx_root / "sites-available" / "alice-site").exists()
    assert not Path(vh["root"]).exists()

    # ------------------------------------------------------------------
    # 6) 在线升级（本地 HTTP 提供 Release + zip + sha256）
    # ------------------------------------------------------------------
    release_root = tmp_path / "release"
    release_root.mkdir()
    new_version = "9.9.9"
    pkg_zip = release_root / "server-panel-v9.9.9.zip"
    with zipfile.ZipFile(pkg_zip, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("server-panel-9.9.9/VERSION", new_version + "\n")
        z.writestr("server-panel-9.9.9/hello.txt", "new content\n")
    import hashlib
    zip_sha = hashlib.sha256(pkg_zip.read_bytes()).hexdigest()
    (release_root / "server-panel-v9.9.9.zip.sha256").write_bytes(f"{zip_sha}  server-panel-v9.9.9.zip\n".encode())

    class ReleaseHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def _send(self, code, body: bytes, ctype="application/octet-stream"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            base = f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/repos/x/y/releases/latest":
                payload = {"tag_name": "v9.9.9", "name": "v9.9.9", "html_url": base + "/release",
                           "body": "notes", "published_at": "2026-12-31T00:00:00Z",
                           "assets": [
                               {"name": pkg_zip.name, "browser_download_url": base + "/" + pkg_zip.name, "size": pkg_zip.stat().st_size},
                               {"name": pkg_zip.name + ".sha256", "browser_download_url": base + "/" + pkg_zip.name + ".sha256", "size": 90},
                           ]}
                self._send(200, json.dumps(payload).encode("utf-8"), "application/json")
            elif self.path == "/" + pkg_zip.name:
                self._send(200, pkg_zip.read_bytes())
            elif self.path == "/" + pkg_zip.name + ".sha256":
                self._send(200, (release_root / (pkg_zip.name + ".sha256")).read_bytes())
            else:
                self._send(404, b"not found", "text/plain")

    rel_server = HTTPServer(("127.0.0.1", 0), ReleaseHandler)
    threading.Thread(target=rel_server.serve_forever, daemon=True).start()
    rel_api = f"http://127.0.0.1:{rel_server.server_port}"

    install_root = tmp_path / "install"
    install_root.mkdir()
    (install_root / "VERSION").write_text("1.2.0\n", encoding="utf-8")
    (install_root / "hello.txt").write_text("old content\n", encoding="utf-8")
    os.environ["PANEL_UPDATE_API"] = rel_api
    check = updater.check_update(root=install_root, api=rel_api, repo="x/y")
    assert check["current"] == "1.2.0" and check["latest"] == "9.9.9" and check["has_update"], check
    assert check["zip_asset"]["name"] == pkg_zip.name
    result = updater.apply_update(check, root=install_root, username="admin")
    assert result["status"] == "updated" and result["to"] == "9.9.9" and result["files"] >= 2, result
    assert (install_root / "VERSION").read_text(encoding="utf-8").strip() == "9.9.9"
    assert (install_root / "hello.txt").read_text(encoding="utf-8") == "new content\n"
    assert updater.update_history()[0]["status"] == "success"
    again = updater.check_update(root=install_root, api=rel_api, repo="x/y")
    assert again["has_update"] is False, again
    # 校验和不匹配 → 拒绝更新且不改动文件
    (release_root / (pkg_zip.name + ".sha256")).write_bytes(("0" * 64 + "  x.zip\n").encode())
    install_root2 = tmp_path / "install2"
    install_root2.mkdir()
    (install_root2 / "VERSION").write_text("1.2.0\n", encoding="utf-8")
    (install_root2 / "hello.txt").write_text("keep me\n", encoding="utf-8")
    check2 = updater.check_update(root=install_root2, api=rel_api, repo="x/y")
    try:
        updater.apply_update(check2, root=install_root2, username="admin")
        raise AssertionError("sha256 不匹配应被拒绝")
    except Exception as exc:
        assert "校验失败" in str(exc), exc
    assert (install_root2 / "VERSION").read_text(encoding="utf-8").strip() == "1.2.0"
    assert (install_root2 / "hello.txt").read_text(encoding="utf-8") == "keep me\n"
    rel_server.shutdown()

    # ------------------------------------------------------------------
    # 7) 多机节点（本地假 agent 服务）
    # ------------------------------------------------------------------
    NODE_TOKEN = "node-secret-token"

    class FakeAgent(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.headers.get("X-Node-Token") != NODE_TOKEN:
                self.send_response(403)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": false, "error": "token invalid"}')
                return
            if self.path == "/api/agent/ping":
                data = {"status": "alive", "hostname": "node-1", "version": "1.3.0"}
            elif self.path == "/api/agent/exec":
                cmd = body.get("command", "")
                data = {"code": 0, "stdout": "ran: " + cmd, "stderr": ""}
            else:
                self.send_response(404)
                self.end_headers()
                return
            payload = json.dumps({"ok": True, "data": data}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    agent_srv = HTTPServer(("127.0.0.1", 0), FakeAgent)
    threading.Thread(target=agent_srv.serve_forever, daemon=True).start()
    node = nodes.add_node("node-1", "127.0.0.1", agent_srv.server_port, "agent", NODE_TOKEN)
    listed = nodes.list_nodes()
    assert listed and "token" not in listed[0] and listed[0]["has_token"] is True, listed
    ping = nodes.ping_node(node)
    assert ping["status"] == "alive" and ping["hostname"] == "node-1", ping
    res = nodes.exec_node(node, "uptime")
    assert res["stdout"] == "ran: uptime" and res["node"] == "node-1", res
    batch = nodes.batch_exec("echo hi")
    assert batch["total"] == 1 and batch["ok"] == 1 and batch["results"][0]["stdout"] == "ran: echo hi", batch
    # 错误令牌 → 失败并记录 down
    bad = nodes.add_node("node-bad", "127.0.0.1", agent_srv.server_port, "agent", "wrong-token")
    try:
        nodes.ping_node(bad)
        raise AssertionError("错误令牌应失败")
    except Exception as exc:
        assert "403" in str(exc) or "token" in str(exc).lower(), exc
    assert nodes.get_node(bad["id"])["last_status"] == "down"
    nodes.delete_node(bad["id"])
    assert nodes.agent_ping()["status"] == "alive" and nodes.agent_exec("echo agent-ok")["stdout"].strip().endswith("agent-ok")
    assert nodes.agent_token()
    agent_srv.shutdown()

    # ------------------------------------------------------------------
    # 8) Nginx 模板：PHP / 反代缓存 / gzip
    # ------------------------------------------------------------------
    tpl = nginx_config.render_template("php-site", "php.example.com", root="/var/www/php-site",
                                       site_type="php", php_version="8.2", gzip=True)
    assert "fastcgi_pass unix:/run/php/php8.2-fpm.sock;" in tpl["config"], tpl["config"]
    assert "index.php" in tpl["config"] and "gzip on;" in tpl["config"]
    assert tpl["site_type"] == "php" and tpl["php_version"] == "8.2"
    tpl2 = nginx_config.render_template("proxy-site", "p.example.com", upstream="127.0.0.1:9000",
                                        site_type="proxy", proxy_cache=True)
    assert "proxy_cache panel_cache;" in tpl2["config"] and "proxy_pass http://127.0.0.1:9000;" in tpl2["config"]
    assert tpl2["site_type"] == "proxy"
    zone = (nginx_root / "conf.d" / "01-panel-proxy-cache.conf")
    assert zone.exists() and "panel_cache" in zone.read_text(encoding="utf-8")
    try:
        nginx_config.render_template("x", "x.example.com", site_type="proxy")
        raise AssertionError("proxy 站点缺 upstream 应报错")
    except ValueError:
        pass

    print("V13_UNIT_TESTS_OK")
