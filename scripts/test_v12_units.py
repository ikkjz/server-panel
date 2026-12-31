#!/usr/bin/env python3
"""v1.2 local unit tests: license, deterministic packaging, release workflow, watchdog circuit breaker.

No SSH, remote install, deployment, or remote access is used. All packaging happens in temp dirs.
"""
from __future__ import annotations


import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"panel_v12_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


watchdog = load_script("watchdog")
checksums = load_script("checksums")

with tempfile.TemporaryDirectory(prefix="panel-v12-unit-", ignore_cleanup_errors=True) as tmp:
    tmp_path = Path(tmp)
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()

    # ------------------------------------------------------------------
    # 1) LICENSE / NOTICE
    # ------------------------------------------------------------------
    license_text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text and "Version 2.0, January 2004" in license_text, "LICENSE 不是 Apache-2.0 全文"
    assert "END OF TERMS AND CONDITIONS" in license_text
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "Apache License, Version 2.0" in notice and "Server Panel" in notice

    # ------------------------------------------------------------------
    # 2) 确定性打包：两次构建 SHA-256 一致、mtime/权限固定、BUILD_INFO 完整
    # ------------------------------------------------------------------
    out1 = tmp_path / "dist1"
    out2 = tmp_path / "dist2"
    for out in (out1, out2):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "package_release.py"), "--out", str(out), "--reproducible"],
            capture_output=True, text=True, cwd=ROOT, timeout=300,
        )
        assert proc.returncode == 0, (proc.returncode, proc.stdout[-800:], proc.stderr[-800:])
        assert "REPRODUCIBLE_OK" in proc.stdout, proc.stdout

    zip_name = f"server-panel-v{version}.zip"
    z1 = out1 / zip_name
    z2 = out2 / zip_name
    assert z1.is_file() and z2.is_file(), (z1, z2)
    assert z1.read_bytes() == z2.read_bytes(), "两次打包的 zip 字节不一致（不可复现）"

    sha_line = (out1 / f"{zip_name}.sha256").read_text(encoding="utf-8").strip()
    assert sha_line.endswith(f"  {zip_name}") and len(sha_line.split()[0]) == 64, sha_line
    import hashlib

    assert hashlib.sha256(z1.read_bytes()).hexdigest() == sha_line.split()[0]

    info = (out1 / "BUILD_INFO.txt").read_text(encoding="utf-8")
    assert f"Server Panel v{version}" in info and "Zip SHA-256:" in info and "deterministic" in info, info
    assert sha_line.split()[0] in info

    with zipfile.ZipFile(z1) as zf:
        names = zf.namelist()
        assert all(n.startswith(f"server-panel-{version}/") for n in names), names[:3]
        assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
        assert not any("/data/" in n or n.startswith(f"server-panel-{version}/dist/") for n in names)
        for required in ("LICENSE", "NOTICE", "SHA256SUMS", "Dockerfile", "docker-compose.yml",
                         ".github/workflows/ci.yml", ".github/workflows/release.yml",
                         "deploy/server-panel.service", "scripts/package_release.py",
                         "scripts/install_watchdog.sh", "scripts/watchdog.py"):
            assert f"server-panel-{version}/{required}" in names, f"包内缺少 {required}"
        for item in zf.infolist()[:20]:
            assert item.date_time == (1980, 1, 1, 0, 0, 0), item.date_time
            mode = item.external_attr >> 16
            assert mode in (0o100644, 0o100755), oct(mode)
            if item.filename.endswith(".sh"):
                assert mode == 0o100755, item.filename

    # 篡改后不可复现：改一个字节应导致 SHA-256 变化
    src_copy = tmp_path / "src_copy"
    shutil.copytree(ROOT, src_copy, ignore=shutil.ignore_patterns("__pycache__", "data", "dist", "*.pyc"))
    tampered = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "package_release.py"), "--src", str(src_copy),
         "--out", str(tmp_path / "dist3"), "--no-verify"],
        capture_output=True, text=True, timeout=300,
    )
    assert tampered.returncode == 0
    (src_copy / "README.md").write_text((src_copy / "README.md").read_text(encoding="utf-8") + "\n", encoding="utf-8")
    tampered2 = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "package_release.py"), "--src", str(src_copy),
         "--out", str(tmp_path / "dist4"), "--no-verify"],
        capture_output=True, text=True, timeout=300,
    )
    assert tampered2.returncode == 0
    h3 = hashlib.sha256((tmp_path / "dist3" / zip_name).read_bytes()).hexdigest()
    h4 = hashlib.sha256((tmp_path / "dist4" / zip_name).read_bytes()).hexdigest()
    assert h3 != h4, "改动源码后打包哈希未变化"

    # ------------------------------------------------------------------
    # 3) release.yml / CI 关键字段
    # ------------------------------------------------------------------
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    for needle in ("tags:", '"v*"', "permissions:", "contents: write", "package_release.py --out dist --reproducible",
                   "checksums.py generate", "gh release create", "gh release upload", "Tag matches VERSION"):
        assert needle in release, needle
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "test_v12_units.py" in ci and "package_release.py --out dist --reproducible" in ci

    # ------------------------------------------------------------------
    # 4) 看门狗：指数退避 + 熔断降级只执行一次 + 健康恢复复位
    # ------------------------------------------------------------------
    marker = tmp_path / "restart_count.txt"
    degrade_marker = tmp_path / "degrade.txt"
    helper = tmp_path / "marker_writer.py"
    helper.write_text(
        "import pathlib, sys\n"
        "path = pathlib.Path(sys.argv[1])\n"
        "path.write_text((path.read_text(encoding='utf-8') if path.exists() else '') + 'x', encoding='utf-8')\n",
        encoding="utf-8",
    )
    restart_cmd = f'"{sys.executable}" "{helper}" "{marker}"'
    degrade_cmd = f'"{sys.executable}" "{helper}" "{degrade_marker}"'
    dead_url = "http://127.0.0.1:9/api/health"
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "watchdog.log"
    base = [
        "--url", dead_url, "--once", "--failures", "1", "--timeout", "1",
        "--state-file", str(state_file), "--log-file", str(log_file),
        "--restart-cmd", restart_cmd, "--degrade-cmd", degrade_cmd,
        "--min-restart-interval", "0", "--backoff-max", "0",
        "--max-restarts", "2", "--restart-window", "3600",
    ]
    args = watchdog.build_parser().parse_args(base)

    assert watchdog.once(args) == 0, "第 1 次失败应重启"
    assert marker.read_text(encoding="utf-8") == "x"
    assert watchdog.once(args) == 0, "第 2 次失败应重启（窗口内第 2 次）"
    assert marker.read_text(encoding="utf-8") == "xx"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["window_restarts"] == 2 and state["restarts"] == 2 and not state["degraded"], state

    assert watchdog.once(args) == 3, "窗口内重启用尽后应熔断降级（退出码 3）"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["degraded"] is True and state["last_degrade"] > 0, state
    assert degrade_marker.exists() and degrade_marker.read_text(encoding="utf-8") == "x", "降级命令应执行一次"
    assert marker.read_text(encoding="utf-8") == "xx", "熔断后不应再重启"

    # 再次探测失败：仍在降级中，不重复执行降级命令
    assert watchdog.once(args) == 3
    assert degrade_marker.read_text(encoding="utf-8") == "x", "降级命令不应重复执行"

    # 健康恢复 → 退出降级、窗口清零
    state["degraded"] = True
    state_file.write_text(json.dumps(state), encoding="utf-8")
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Alive(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"ok": True, "data": {"status": "alive"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Alive)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        alive_args = watchdog.build_parser().parse_args(
            [a if a != dead_url else f"http://127.0.0.1:{server.server_port}/api/health" for a in base]
        )
        assert watchdog.once(alive_args) == 0
        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["degraded"] is False and state["window_restarts"] == 0 and state["failures"] == 0, state
    finally:
        server.shutdown()

    # 指数退避：min_restart_interval=60 → 第 2 次重启需要等 120s，阈值内被节流
    backoff_state = tmp_path / "state_backoff.json"
    backoff_args = watchdog.build_parser().parse_args([
        "--url", dead_url, "--once", "--failures", "1", "--timeout", "1",
        "--state-file", str(backoff_state), "--log-file", str(tmp_path / "w_backoff.log"),
        "--restart-cmd", restart_cmd, "--min-restart-interval", "60", "--backoff-max", "600",
        "--max-restarts", "5",
    ])
    assert watchdog.once(backoff_args) == 0
    assert watchdog.once(backoff_args) == 1, "退避期内应被节流"
    bstate = json.loads(backoff_state.read_text(encoding="utf-8"))
    assert bstate["restarts"] == 1, bstate
    assert "throttled" in (tmp_path / "w_backoff.log").read_text(encoding="utf-8")

    # ------------------------------------------------------------------
    # 5) 看门狗安装脚本 / 单元文件关键字段
    # ------------------------------------------------------------------
    unit = (ROOT / "deploy" / "server-panel.service").read_text(encoding="utf-8")
    assert "Restart=always" in unit and "RestartSec=2" in unit and "OOMScoreAdjust=-500" in unit
    assert "StartLimitIntervalSec=0" in unit
    timer = (ROOT / "deploy" / "server-panel-watchdog.timer").read_text(encoding="utf-8")
    assert "OnUnitActiveSec=10s" in timer
    iw = (ROOT / "scripts" / "install_watchdog.sh").read_text(encoding="utf-8")
    for needle in ("/etc/cron.d/", "has_systemd", "OOMScoreAdjust=-500", "Restart=always", "uninstall", "status"):
        assert needle in iw, needle
    inst = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert "install_watchdog.sh" in inst and "HAS_SYSTEMD" in inst

    bash = shutil.which("bash")
    if bash:
        for sh in ("install.sh", "uninstall.sh", "rollback.sh", "install_watchdog.sh"):
            proc = subprocess.run([bash, "-n", str(ROOT / "scripts" / sh)], capture_output=True, text=True)
            assert proc.returncode == 0, (sh, proc.stderr)

    # ------------------------------------------------------------------
    # 6) SHA256SUMS 不再包含自身（重复生成后 verify 仍通过）
    # ------------------------------------------------------------------
    sample = tmp_path / "sample"
    (sample / "sub").mkdir(parents=True)
    (sample / "a.txt").write_text("alpha", encoding="utf-8")
    (sample / "sub" / "b.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    sums = sample / "SHA256SUMS"
    for _ in range(2):
        entries = checksums.generate(sample, sums)
        assert all(name != "SHA256SUMS" for _, name in entries), entries
    total, bad, problems = checksums.verify(sample, sums)
    assert total == 2 and bad == 0, (total, bad, problems)

    print("V12_UNIT_TESTS_OK")
