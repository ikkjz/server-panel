#!/usr/bin/env python3
"""Server Panel 看门狗：探测 /api/health，连续失败达到阈值后自动重启面板（自愈）。

两种用法：
  python scripts/watchdog.py                 # 常驻循环模式（默认每 5 秒探测一次）
  python scripts/watchdog.py --once          # 单次探测（配合 systemd timer / cron，每 10 秒跑一次）

自愈动作（按优先级）：
  1. --restart-cmd / 环境变量 PANEL_WATCHDOG_RESTART_CMD 指定的命令；
  2. 本机存在 systemctl 且装有 server-panel.service 时执行 `systemctl restart server-panel`；
  3. --spawn：直接后台拉起 `python run.py`（无 systemd 的场景）。

v1.2 新增（对齐 KWAF 看门狗的深度）：
  - 指数退避：第 n 次重启后需等 min_restart_interval * 2^(n-1)，上限 --backoff-max（默认 600s）；
  - 熔断降级：--restart-window（默认 1800s）内重启达到 --max-restarts（默认 5）次仍未恢复，
    打开断路器 → 进入 degraded 状态、执行一次 --degrade-cmd（PANEL_WATCHDOG_DEGRADE_CMD）
    并告警，之后不再反复重启；健康恢复后自动复位；
  - 退出码：0 正常/已重启，1 失败未到阈值或被节流，2 重启失败，3 熔断降级中。

状态保存在 <PANEL_DATA_DIR>/watchdog_state.json（失败计数、最近一次重启时间），
日志追加到 <PANEL_DATA_DIR>/watchdog.log（超过 1MB 自动轮转一份 .1）。
"""
from __future__ import annotations


import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_LIMIT = 1024 * 1024


def _data_dir() -> Path:
    return Path(os.getenv("PANEL_DATA_DIR") or (ROOT / "data")).expanduser().resolve()


def _default_url() -> str:
    env = os.getenv("PANEL_WATCHDOG_URL", "").strip()
    if env:
        return env
    port = os.getenv("PANEL_PORT", "8787")
    return f"http://127.0.0.1:{port}/api/health"


def _state_path(arg: str | None) -> Path:
    return Path(arg).expanduser() if arg else _data_dir() / "watchdog_state.json"


def _log_path(arg: str | None) -> Path:
    return Path(arg).expanduser() if arg else _data_dir() / "watchdog.log"


def log_line(path: Path, message: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > DEFAULT_LOG_LIMIT:
            rotated = path.with_name(path.name + ".1")
            rotated.unlink(missing_ok=True)
            path.replace(rotated)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {message}\n")
    except OSError:
        pass


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "failures": int(data.get("failures", 0)),
            "last_restart": float(data.get("last_restart", 0) or 0),
            "last_ok": float(data.get("last_ok", 0) or 0),
            "restarts": int(data.get("restarts", 0)),
            "window_start": float(data.get("window_start", 0) or 0),
            "window_restarts": int(data.get("window_restarts", 0)),
            "degraded": bool(data.get("degraded", False)),
            "last_degrade": float(data.get("last_degrade", 0) or 0),
        }
    except (OSError, ValueError, TypeError):
        return {"failures": 0, "last_restart": 0.0, "last_ok": 0.0, "restarts": 0,
                "window_start": 0.0, "window_restarts": 0, "degraded": False, "last_degrade": 0.0}


def save_state(path: Path, state: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def probe(url: str, timeout: float = 4.0) -> tuple[bool, str]:
    """返回 (是否健康, 说明)。健康 = HTTP 200 且 JSON 中 data.status == alive。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read(4096).decode("utf-8", errors="replace")
            if resp.status != 200:
                return False, f"HTTP {resp.status}"
        try:
            payload = json.loads(body)
        except ValueError:
            return False, "响应不是 JSON"
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(payload, dict) and payload.get("ok") and isinstance(data, dict) and data.get("status") == "alive":
            return True, "ok"
        return False, "响应内容异常"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return False, f"{type(exc).__name__}: {exc}"[:200]


def default_restart_command() -> str:
    env = os.getenv("PANEL_WATCHDOG_RESTART_CMD", "").strip()
    if env:
        return env
    if os.name != "nt" and shutil.which("systemctl"):
        try:
            proc = subprocess.run(["systemctl", "cat", "server-panel"], capture_output=True, timeout=10)
            if proc.returncode == 0:
                return "systemctl restart server-panel"
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


def run_restart(command: str, log_path: Path, timeout: int = 60) -> tuple[bool, str]:
    if not command:
        return False, "未配置重启命令（--restart-cmd / systemd 单元 / --spawn）"
    try:
        proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        detail = ((proc.stdout or "") + (proc.stderr or "")).strip()[:300]
        ok = proc.returncode == 0
        log_line(log_path, f"restart {'OK' if ok else 'FAILED'} rc={proc.returncode} cmd={command!r} {detail}")
        return ok, detail or f"exit {proc.returncode}"
    except subprocess.TimeoutExpired:
        log_line(log_path, f"restart TIMEOUT cmd={command!r}")
        return False, f"重启命令超时（{timeout}s）"
    except OSError as exc:
        log_line(log_path, f"restart ERROR {exc}")
        return False, str(exc)


def spawn_panel(log_path: Path) -> tuple[bool, str]:
    """无 systemd 时直接后台拉起 `python run.py`（独立会话，输出写入看门狗日志）。"""
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        out = log_path.open("a", encoding="utf-8")
        kwargs: dict = {"cwd": str(ROOT), "stdout": out, "stderr": out, "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen([sys.executable, str(ROOT / "run.py")], **kwargs)
        log_line(log_path, f"spawned panel pid={proc.pid}")
        return True, f"spawned pid={proc.pid}"
    except OSError as exc:
        log_line(log_path, f"spawn ERROR {exc}")
        return False, str(exc)


def notify(message: str) -> None:
    """已配置通知通道时发一条告警；任何失败都静默，不影响看门狗。"""
    try:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from app import notifications  # 延迟导入，避免探测路径依赖

        notifications.dispatch("Server Panel 看门狗", message, "warning", "watchdog")
    except Exception:
        pass


def degrade_command(arg: str | None = None) -> str:
    return (arg or os.getenv("PANEL_WATCHDOG_DEGRADE_CMD", "")).strip()


def run_degrade(command: str, log_path: Path, timeout: int = 60) -> tuple[bool, str]:
    """熔断降级动作：比如把流量交还直连、停掉面板进程、或只发一条告警。"""
    if not command:
        return False, "未配置降级命令"
    try:
        proc = subprocess.run(command, shell=True, capture_output=True, text=True, timeout=timeout)
        detail = ((proc.stdout or "") + (proc.stderr or "")).strip()[:300]
        ok = proc.returncode == 0
        log_line(log_path, f"degrade {'OK' if ok else 'FAILED'} rc={proc.returncode} cmd={command!r} {detail}")
        return ok, detail or f"exit {proc.returncode}"
    except subprocess.TimeoutExpired:
        log_line(log_path, f"degrade TIMEOUT cmd={command!r}")
        return False, f"降级命令超时（{timeout}s）"
    except OSError as exc:
        log_line(log_path, f"degrade ERROR {exc}")
        return False, str(exc)


def once(args: argparse.Namespace) -> int:
    state_path = _state_path(args.state_file)
    log_path = _log_path(args.log_file)
    state = load_state(state_path)
    ok, detail = probe(args.url, args.timeout)
    now = time.time()
    if ok:
        if state.get("degraded"):
            log_line(log_path, "recovered from degraded state")
            if args.notify:
                notify("面板健康检查已恢复，看门狗已退出熔断降级状态")
        elif state["failures"] >= args.failures:
            log_line(log_path, f"recovered after {state['failures']} failures")
            if args.notify:
                notify(f"面板健康检查已恢复（之前连续失败 {state['failures']} 次）")
        state["failures"] = 0
        state["last_ok"] = now
        state["degraded"] = False
        state["window_start"] = 0.0
        state["window_restarts"] = 0
        save_state(state_path, state)
        if args.verbose:
            print(f"OK {detail}")
        return 0

    state["failures"] += 1
    log_line(log_path, f"probe failed ({state['failures']}/{args.failures}): {detail}")
    if state["failures"] < args.failures:
        save_state(state_path, state)
        if args.verbose:
            print(f"FAIL {detail} ({state['failures']}/{args.failures})")
        return 1

    # 熔断窗口：窗口过期就重新计数
    if not state["window_start"] or now - state["window_start"] > args.restart_window:
        state["window_start"] = now
        state["window_restarts"] = 0

    # 熔断：窗口内重启次数用尽仍未恢复 → 降级，不再反复重启
    if state["window_restarts"] >= args.max_restarts:
        if not state["degraded"]:
            state["degraded"] = True
            state["last_degrade"] = now
            log_line(log_path, f"circuit OPEN: {state['window_restarts']} restarts in {int(now - state['window_start'])}s")
            command = degrade_command(args.degrade_cmd)
            if command:
                ok_d, info_d = run_degrade(command, log_path)
            else:
                ok_d, info_d = False, "未配置降级命令"
            if args.notify:
                notify(f"面板连续自愈失败（窗口内 {state['window_restarts']} 次重启），已熔断降级：{info_d}")
            save_state(state_path, state)
            print(f"DEGRADED {info_d}")
            return 3
        save_state(state_path, state)
        if args.verbose:
            print("DEGRADED (circuit open)")
        return 3

    # 指数退避：第 n 次重启后需要等 min_restart_interval * 2^(n-1)，上限 backoff_max
    backoff = min(args.min_restart_interval * (2 ** max(0, state["window_restarts"])), args.backoff_max)
    since_last = now - state["last_restart"]
    if state["last_restart"] and since_last < backoff:
        log_line(log_path, f"restart throttled: {int(since_last)}s < {int(backoff)}s")
        save_state(state_path, state)
        return 1

    command = args.restart_cmd or default_restart_command()
    if command:
        ok, info = run_restart(command, log_path)
    elif args.spawn:
        ok, info = spawn_panel(log_path)
    else:
        ok, info = False, "未找到 systemctl 单元，也未提供 --restart-cmd / --spawn"
        log_line(log_path, info)
    state["last_restart"] = now
    state["restarts"] += 1
    state["window_restarts"] += 1
    state["failures"] = 0
    save_state(state_path, state)
    if args.notify:
        notify(f"面板健康检查连续失败，已尝试自愈重启：{'成功' if ok else '失败'}（{info}）")
    print(f"RESTART {'OK' if ok else 'FAILED'} {info}")
    return 0 if ok else 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Server Panel watchdog / self-healing")
    parser.add_argument("--url", default=_default_url(), help="健康检查地址（默认 http://127.0.0.1:PORT/api/health）")
    parser.add_argument("--interval", type=float, default=5.0, help="循环模式探测间隔秒（默认 5）")
    parser.add_argument("--failures", type=int, default=3, help="连续失败多少次后触发重启（默认 3）")
    parser.add_argument("--timeout", type=float, default=4.0, help="单次探测超时秒（默认 4）")
    parser.add_argument("--min-restart-interval", type=float, default=60.0, help="两次重启的最小间隔秒（默认 60）")
    parser.add_argument("--restart-cmd", default="", help="自定义重启命令")
    parser.add_argument("--spawn", action="store_true", help="无 systemctl 时直接后台拉起 run.py")
    parser.add_argument("--state-file", default=None)
    parser.add_argument("--log-file", default=None)
    parser.add_argument("--once", action="store_true", help="只探测一次（给 systemd timer / cron 用）")
    parser.add_argument("--max-restarts", type=int, default=5, help="熔断窗口内最多重启几次（默认 5）")
    parser.add_argument("--restart-window", type=float, default=1800.0, help="熔断统计窗口秒（默认 1800）")
    parser.add_argument("--backoff-max", type=float, default=600.0, help="指数退避上限秒（默认 600）")
    parser.add_argument("--degrade-cmd", default="", help="熔断后执行的降级命令（或 PANEL_WATCHDOG_DEGRADE_CMD）")
    parser.add_argument("--notify", action="store_true", help="重启/恢复/降级时通过已配置通知通道告警")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.once:
        return once(args)
    try:
        while True:
            once(args)
            time.sleep(max(0.5, args.interval))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
