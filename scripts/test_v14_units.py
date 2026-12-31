#!/usr/bin/env python3
"""v1.4 local unit tests: ACME DNS-01 (hook + manual two-step), vhost quota enforcement,
software store third-party apt repo (NodeSource style), real-env script additions.

No SSH, remote install, deployment, or remote access is used; ACME / apt key servers are local.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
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


with tempfile.TemporaryDirectory(prefix="panel-v14-unit-", ignore_cleanup_errors=True) as tmp:
    tmp_path = Path(tmp)
    data = tmp_path / "data"
    fs_root = data / "fs"
    backup_dir = data / "backups"
    nginx_root = data / "nginx"
    keyring_dir = tmp_path / "keyrings"
    sources_dir = tmp_path / "apt-sources"
    for d in (data, fs_root, backup_dir, nginx_root, keyring_dir, sources_dir):
        d.mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(fs_root),
        "PANEL_BACKUP_DIR": str(backup_dir),
        "PANEL_NGINX_ROOT": str(nginx_root),
        "PANEL_NGINX_VALIDATE": "0",
        "PANEL_APPROVAL_ACTIONS": "",
        "PANEL_APT_KEYRING_DIR": str(keyring_dir),
        "PANEL_APT_SOURCES_DIR": str(sources_dir),
    })

    from app import acme, certs, db, files, hosts, store  # noqa: E402

    db.init_db()

    # 一张真实自签证书充当 ACME 签发结果
    certs.generate_self_signed("seed", ["example.com"], 90)
    fake_pem = certs.cert_paths("seed")[0].read_text(encoding="utf-8")
    certs.delete_cert("seed")

    # ------------------------------------------------------------------
    # 1) ACME DNS-01：假 ACME 服务（同时提供 http-01 与 dns-01）+ hook 脚本 + 注入 dns_lookup
    # ------------------------------------------------------------------
    state = {"valid": {"http-01": False, "dns-01": False}, "order_count": 0}

    class FakeAcme(BaseHTTPRequestHandler):
        base_url = ""

        def log_message(self, *args):
            return

        def _send(self, code, obj=None, headers=None, raw=None, ctype="application/json"):
            body = raw if raw is not None else (json.dumps(obj).encode("utf-8") if obj is not None else b"")
            self.send_response(code)
            self.send_header("Replay-Nonce", f"n-{time.time_ns()}")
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
                self._send(404, {"detail": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8"))
            assert "protected" in body and "signature" in body, body
            b = self.base_url
            if self.path == "/new-acct":
                self._send(201, {"status": "valid"}, {"Location": b + "/acct/1"})
            elif self.path == "/new-order":
                state["order_count"] += 1
                self._send(201, {"status": "pending", "authorizations": [b + "/authz/1"],
                                 "finalize": b + "/finalize/1"}, {"Location": b + "/order/1"})
            elif self.path == "/authz/1":
                any_valid = state["valid"]["http-01"] or state["valid"]["dns-01"]
                self._send(200, {"status": "valid" if any_valid else "pending",
                                 "identifier": {"type": "dns", "value": "example.com"},
                                 "challenges": [
                                     {"type": "http-01", "url": b + "/chall/http/1", "token": "tok-http"},
                                     {"type": "dns-01", "url": b + "/chall/dns/1", "token": "tok-dns"},
                                 ]})
            elif self.path == "/chall/http/1":
                state["valid"]["http-01"] = True
                self._send(200, {"status": "valid"})
            elif self.path == "/chall/dns/1":
                state["valid"]["dns-01"] = True
                self._send(200, {"status": "valid"})
            elif self.path == "/finalize/1":
                self._send(200, {"status": "valid", "certificate": b + "/cert/1"})
            elif self.path == "/order/1":
                self._send(200, {"status": "valid", "certificate": b + "/cert/1"})
            elif self.path == "/cert/1":
                self._send(200, raw=fake_pem.encode("utf-8"), ctype="application/pem-certificate-chain")
            else:
                self._send(404, {"detail": "not found"})

    fake = HTTPServer(("127.0.0.1", 0), FakeAcme)
    FakeAcme.base_url = f"http://127.0.0.1:{fake.server_port}"
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    directory = FakeAcme.base_url + "/directory"

    class FakeSigner:
        def jwk(self):
            return {"e": "AQAB", "kty": "RSA", "n": "fake-modulus"}

        def thumbprint(self):
            import hashlib
            return acme.b64u(hashlib.sha256(json.dumps(self.jwk(), separators=(",", ":"), sort_keys=True).encode()).digest())

        def sign(self, data: bytes) -> bytes:
            return b"fake-signature"

    signer = FakeSigner()
    hook_log = tmp_path / "dns-hook.log"

    def fake_csr(domains, key_path):
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_text("-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n", encoding="utf-8")
        return b"fake-csr"

    # 1a) DNS-01 + hook：hook 把 action/record/value 追加到文件；dns_lookup 读这个文件
    hook_py = tmp_path / "dns_hook.py"
    hook_py.write_text(
        "import os, sys\n"
        f"p = r'{hook_log}'\n"
        "line = '|'.join([os.environ.get('PANEL_ACME_ACTION',''), os.environ.get('PANEL_ACME_RECORD',''), os.environ.get('PANEL_ACME_VALUE',''), os.environ.get('PANEL_ACME_DOMAIN','')])\n"
        "open(p, 'a', encoding='utf-8').write(line + '\\n')\n",
        encoding="utf-8",
    )
    hook_cmd = f'"{sys.executable}" "{hook_py}"'

    def fake_lookup(record: str) -> list[str]:
        if not hook_log.exists():
            return []
        present, removed = {}, {}
        for line in hook_log.read_text(encoding="utf-8").splitlines():
            parts = line.split("|")
            if len(parts) != 4:
                continue
            action, rec, value, _domain = parts
            if action == "present":
                present.setdefault(rec, set()).add(value)
            elif action == "cleanup":
                removed.setdefault(rec, set()).add(value)
        values = set(present.get(record, set())) - set(removed.get(record, set()))
        return sorted(values)

    res = acme.issue_certificate(
        "dns-demo", ["*.example.com", "example.com"], email="ops@example.com",
        directory=directory, signer=signer, csr_factory=fake_csr,
        challenge="dns-01", dns_hook=hook_cmd, dns_timeout=10, dns_interval=0.05,
        dns_lookup=fake_lookup, timeout=10, poll_interval=0.05,
    )
    assert res["cert"]["name"] == "dns-demo" and res["meta"]["challenge"] == "dns-01", res["meta"]
    assert res["meta"]["domains"] == ["*.example.com", "example.com"]
    lines = hook_log.read_text(encoding="utf-8").splitlines()
    assert any(l.startswith("present|_acme-challenge.example.com|") for l in lines), lines
    assert any(l.startswith("cleanup|_acme-challenge.example.com|") for l in lines), lines
    # TXT 值 = b64url(sha256(key_auth))，key_auth = token + "." + thumbprint
    expected = acme.dns_txt_value("tok-dns." + signer.thumbprint())
    assert any(l.split("|")[2] == expected for l in lines), lines
    assert acme.dns_record_name("*.a.example.com") == "_acme-challenge.a.example.com"

    # 1b) 通配符在 http-01 下应被拒绝；dns-01 没有 hook 也应被拒绝
    try:
        acme.issue_certificate("w", ["*.example.com"], str(tmp_path), directory=directory, signer=signer, csr_factory=fake_csr)
        raise AssertionError("http-01 通配符应被拒绝")
    except ValueError as exc:
        assert "通配符" in str(exc), exc
    try:
        acme.issue_certificate("w2", ["w2.example.com"], "", directory=directory, signer=signer, csr_factory=fake_csr, challenge="dns-01")
        raise AssertionError("dns-01 无 hook 应被拒绝")
    except ValueError as exc:
        assert "dns_hook" in str(exc), exc

    # 1c) 手动两步：prepare → （模拟用户添加 TXT）→ complete
    state["valid"]["dns-01"] = False
    prep = acme.prepare_dns01("manual-demo", ["manual.example.com"], email="ops@example.com",
                              directory=directory, signer=signer)
    assert prep["records"] and prep["records"][0]["record"] == "_acme-challenge.example.com", prep
    assert prep["records"][0]["value"] == acme.dns_txt_value("tok-dns." + signer.thumbprint())
    assert acme.pending_path("manual-demo").exists() and any(x["name"] == "manual-demo" for x in acme.list_pending())
    done = acme.complete_dns01("manual-demo", signer=signer, csr_factory=fake_csr,
                               wait_timeout=5, dns_interval=0.05, timeout=10, poll_interval=0.05,
                               dns_lookup=lambda rec: [prep["records"][0]["value"]])
    assert done["cert"]["name"] == "manual-demo" and done["meta"]["challenge"] == "dns-01"
    assert not acme.pending_path("manual-demo").exists()
    fake.shutdown()

    # ------------------------------------------------------------------
    # 2) 虚拟主机磁盘配额：写入 / 上传前强制 + 超额自动暂停
    # ------------------------------------------------------------------
    alice = {"user_id": 5, "username": "alice"}
    vh = hosts.create_vhost("quota-site", "quota.example.com", owner=alice, quota_mb=1)
    root = Path(vh["root"])
    rel = root.relative_to(Path(fs_root).resolve()).as_posix()
    # 1MB 配额：写 1.2MB 文本应被拒绝
    blocked = False
    try:
        files.write_file(f"{rel}/big.txt", "x" * (1200 * 1024))
    except PermissionError as exc:
        blocked = True
        assert "配额" in str(exc), exc
    assert blocked, "超过配额应被拒绝"
    files.write_file(f"{rel}/small.txt", "ok")
    assert files.read_file(f"{rel}/small.txt")["content"] == "ok"
    # 上传同理
    blocked = False
    try:
        files.upload_file(f"{rel}/big.bin", b"y" * (1200 * 1024))
    except PermissionError:
        blocked = True
    assert blocked, "上传超过配额应被拒绝"
    st = hosts.quota_status(vh["id"])
    assert st["quota_bytes"] == 1024 * 1024 and st["used_bytes"] >= 2 and st["percent"] >= 0, st
    # 不属于任何虚拟主机的路径不受影响
    files.write_file("outside.txt", "z" * 2048)
    # 超额自动暂停：把配额改成 0.000001MB 不现实，直接把 vhost 配额改小到 1MB 后写入 1.5MB 文件（绕过面板）再巡检
    (root / "extra.bin").write_bytes(b"q" * (1500 * 1024))
    actions = hosts.enforce_quotas()
    assert any(a["name"] == "quota-site" and a["action"] == "suspended" for a in actions), actions
    assert hosts.get_vhost(vh["id"])["status"] == "suspended"
    hosts.delete_vhost(vh["id"], remove_files=True, user=alice)

    # ------------------------------------------------------------------
    # 3) 软件商店：第三方 apt 源（NodeSource 风格）+ 本地 key 服务
    # ------------------------------------------------------------------
    key_bytes = b"-----BEGIN PGP PUBLIC KEY BLOCK-----\nfake\n-----END PGP PUBLIC KEY BLOCK-----\n"

    class KeyHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/pgp-keys")
            self.send_header("Content-Length", str(len(key_bytes)))
            self.end_headers()
            self.wfile.write(key_bytes)

    key_srv = HTTPServer(("127.0.0.1", 0), KeyHandler)
    threading.Thread(target=key_srv.serve_forever, daemon=True).start()
    key_url = f"http://127.0.0.1:{key_srv.server_port}/nodesource.gpg.key"
    repo = store.add_apt_repo("nodesource", key_url,
                              "deb [signed-by={keyring}] https://deb.nodesource.com/node_22.x nodistro main")
    assert Path(repo["keyring"]).is_file() and Path(repo["keyring"]).read_bytes() == key_bytes, repo
    assert Path(repo["keyring"]).parent == keyring_dir
    list_text = Path(repo["list"]).read_text(encoding="utf-8")
    assert list_text.startswith("deb [signed-by=") and str(keyring_dir) in list_text and "node_22.x" in list_text, list_text
    assert store._apply_repo("nodejs", "22") is not None and store._apply_repo("nodejs", "20") is not None
    assert store._apply_repo("nginx", "") is None
    cat = {x["id"]: x for x in store.catalog()}
    assert cat["nodejs"]["repo_versions"] == ["20", "22"], cat["nodejs"]
    try:
        store.add_apt_repo("../evil", key_url, "deb x y z")
        raise AssertionError("非法源名应被拒绝")
    except ValueError:
        pass
    key_srv.shutdown()

    print("V14_UNIT_TESTS_OK")
