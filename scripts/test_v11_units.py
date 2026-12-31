#!/usr/bin/env python3
"""v1.1 local unit tests: watchdog/self-healing, version consistency, checksums, release scripts.

No SSH, remote install, deployment, or remote access is used. The watchdog probes a local
HTTP server started inside this test; the restart command is a local script that writes a marker.
"""
from __future__ import annotations


import importlib.util
import json
import os
import socket
import subprocess
import sys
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


def load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"panel_script_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


watchdog = load_script("watchdog")
checksums = load_script("checksums")


class AliveHandler(BaseHTTPRequestHandler):
    status = 200
    payload = {"ok": True, "data": {"status": "alive", "version": "test", "time": 0}}

    def do_GET(self):  # noqa: N802
        body = json.dumps(self.payload).encode()
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def start_server(status: int = 200, payload: dict | None = None) -> tuple[HTTPServer, str]:
    handler = type("Handler", (AliveHandler,), {
        "status": status,
        "payload": payload or AliveHandler.payload,
    })
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}/api/health"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


with tempfile.TemporaryDirectory(prefix="panel-v11-unit-", ignore_cleanup_errors=True) as tmp:
    tmp_path = Path(tmp)

    # ------------------------------------------------------------------
    # 1) 健康探测：200+alive / 500 / 非 JSON / 端口关闭
    # ------------------------------------------------------------------
    server, url = start_server()
    ok, detail = watchdog.probe(url, 3)
    assert ok and detail == "ok", (ok, detail)
    server.shutdown()

    bad, bad_url = start_server(500)
    ok, detail = watchdog.probe(bad_url, 3)
    assert not ok and "500" in detail, (ok, detail)
    bad.shutdown()

    odd, odd_url = start_server(200, {"ok": True, "data": {"status": "degraded"}})
    ok, detail = watchdog.probe(odd_url, 3)
    assert not ok, (ok, detail)
    odd.shutdown()

    dead_url = f"http://127.0.0.1:{free_port()}/api/health"
    ok, detail = watchdog.probe(dead_url, 1)
    assert not ok, (ok, detail)

    # ------------------------------------------------------------------
    # 2) 单次模式：连续失败达到阈值 → 执行重启命令 → 状态重置；节流；恢复日志
    # ------------------------------------------------------------------
    marker = tmp_path / "restarted.txt"
    marker_script = tmp_path / "restart_marker.py"
    marker_script.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path(r'{marker}').write_text('restarted', encoding='utf-8')\n",
        encoding="utf-8",
    )
    restart_cmd = f'"{sys.executable}" "{marker_script}"'
    state_file = tmp_path / "state.json"
    log_file = tmp_path / "watchdog.log"
    base_args = [
        "--url", dead_url, "--once", "--failures", "2", "--timeout", "1",
        "--state-file", str(state_file), "--log-file", str(log_file),
        "--restart-cmd", restart_cmd, "--min-restart-interval", "60",
    ]
    args = watchdog.build_parser().parse_args(base_args)
    assert watchdog.once(args) == 1, "first failure should not restart"
    assert not marker.exists()
    assert json.loads(state_file.read_text(encoding="utf-8"))["failures"] == 1
    assert watchdog.once(args) == 0, "second failure should trigger restart"
    assert marker.exists() and marker.read_text(encoding="utf-8") == "restarted"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["failures"] == 0 and state["restarts"] == 1 and state["last_restart"] > 0, state

    # 节流：阈值内再次失败不重复重启
    marker.unlink()
    assert watchdog.once(args) == 1
    assert watchdog.once(args) == 1, "restart should be throttled inside min-restart-interval"
    assert not marker.exists(), "throttled restart should not run the command"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["restarts"] == 1, state

    # 恢复：探测成功后 failures 清零并写 recovered 日志
    port = int(dead_url.split(":")[2].split("/")[0])
    recovered = HTTPServer(("127.0.0.1", port), AliveHandler)
    threading.Thread(target=recovered.serve_forever, daemon=True).start()
    try:
        assert watchdog.once(args) == 0
        state = json.loads(state_file.read_text(encoding="utf-8"))
        assert state["failures"] == 0 and state["last_ok"] > 0, state
    finally:
        recovered.shutdown()
    log_text = log_file.read_text(encoding="utf-8")
    assert "probe failed" in log_text and "restart OK" in log_text and "recovered" in log_text, log_text

    # 重启命令失败 → 返回 2，状态里记录失败重启次数
    fail_args = watchdog.build_parser().parse_args([
        "--url", dead_url, "--once", "--failures", "1", "--timeout", "1",
        "--state-file", str(tmp_path / "state2.json"), "--log-file", str(tmp_path / "w2.log"),
        "--restart-cmd", "exit 1" if os.name == "nt" else "false",
    ])
    assert watchdog.once(fail_args) == 2
    assert json.loads((tmp_path / "state2.json").read_text(encoding="utf-8"))["restarts"] == 1

    # 未配置任何重启手段时给出明确失败（不静默成功）
    none_args = watchdog.build_parser().parse_args([
        "--url", dead_url, "--once", "--failures", "1", "--timeout", "1",
        "--state-file", str(tmp_path / "state3.json"), "--log-file", str(tmp_path / "w3.log"),
    ])
    saved_cmd = os.environ.pop("PANEL_WATCHDOG_RESTART_CMD", None)
    old_systemctl_which = watchdog.default_restart_command
    watchdog.default_restart_command = lambda: ""
    try:
        assert watchdog.once(none_args) == 2
    finally:
        watchdog.default_restart_command = old_systemctl_which
        if saved_cmd is not None:
            os.environ["PANEL_WATCHDOG_RESTART_CMD"] = saved_cmd

    # ------------------------------------------------------------------
    # 3) 版本一致性校验
    # ------------------------------------------------------------------
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_version.py")],
                          capture_output=True, text=True, cwd=ROOT)
    assert proc.returncode == 0 and "VERSION_OK" in proc.stdout, (proc.returncode, proc.stdout, proc.stderr)
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    assert f"VERSION_OK {version}" in proc.stdout

    # 故意改坏一个副本里的版本号 → 校验应失败（不修改真实工作区）
    broken = tmp_path / "broken_pkg"
    broken.mkdir()
    for rel in ("VERSION", "app/__init__.py", "app/api.py", "app/static/index.html", "app/static/app.js",
                "README.md", "docs/FEATURE_MATRIX.md", "docs/TEST_REPORT.md", "docs/NEXT_TODO.md",
                "docs/CHANGELOG.md", "scripts/selftest.py", "Dockerfile", "scripts/verify_version.py",
                "LICENSE", "NOTICE"):
        src = ROOT / rel
        if not src.exists():
            continue
        dst = broken / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    (broken / "app" / "__init__.py").write_text('__version__ = "0.0.0"\n', encoding="utf-8")
    proc = subprocess.run([sys.executable, str(broken / "scripts" / "verify_version.py")],
                          capture_output=True, text=True, cwd=broken)
    assert proc.returncode == 1 and "VERSION_MISMATCH" in proc.stdout, (proc.returncode, proc.stdout)

    # ------------------------------------------------------------------
    # 4) 校验和：生成 / 校验 / 篡改检测
    # ------------------------------------------------------------------
    sample = tmp_path / "sample"
    (sample / "sub").mkdir(parents=True)
    (sample / "a.txt").write_text("alpha", encoding="utf-8")
    (sample / "sub" / "b.txt").write_text("beta", encoding="utf-8")
    sums = tmp_path / "SHA256SUMS"
    entries = checksums.generate(sample, sums, exclude_dirs=("__pycache__", "data"))
    assert len(entries) == 2 and sums.is_file(), entries
    assert checksums.verify(sample, sums) == (2, 0, []), checksums.verify(sample, sums)
    (sample / "a.txt").write_text("tampered", encoding="utf-8")
    total, bad, problems = checksums.verify(sample, sums)
    assert bad == 1 and any("a.txt" in p for p in problems), (total, bad, problems)
    # 缺文件也算失败
    (sample / "a.txt").write_text("alpha", encoding="utf-8")
    (sample / "sub" / "b.txt").unlink()
    total, bad, problems = checksums.verify(sample, sums)
    assert bad == 1, (total, bad, problems)

    # ------------------------------------------------------------------
    # 5) 发布脚本/单元文件静态检查
    # ------------------------------------------------------------------
    shell_scripts = [ROOT / "scripts" / "install.sh", ROOT / "scripts" / "rollback.sh",
                     ROOT / "scripts" / "uninstall.sh"]
    bash = None
    for candidate in ("bash", "/usr/bin/bash", "/bin/bash"):
        from shutil import which
        bash = which(candidate)
        if bash:
            break
    if bash:
        for script in shell_scripts:
            if script.exists():
                res = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True)
                assert res.returncode == 0, (script.name, res.stderr)
    for unit in ("server-panel.service", "server-panel-watchdog.service", "server-panel-watchdog.timer"):
        path = ROOT / "deploy" / unit
        assert path.is_file(), unit
        text = path.read_text(encoding="utf-8")
        assert "[Unit]" in text, unit
        assert ("[Timer]" if unit.endswith(".timer") else "[Service]") in text, unit
    main_service = (ROOT / "deploy" / "server-panel.service").read_text(encoding="utf-8")
    assert "Restart=always" in main_service and "[Install]" in main_service
    timer = (ROOT / "deploy" / "server-panel-watchdog.timer").read_text(encoding="utf-8")
    assert "OnUnitActiveSec=10s" in timer and "[Install]" in timer

print("V11_UNIT_TESTS_OK")
