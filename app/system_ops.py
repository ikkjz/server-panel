from __future__ import annotations

import os
import re
import shutil
import signal
from typing import Any

from . import change_tx
from .system_commands import CommandError, run_command

SERVICE_RE = re.compile(r"^[A-Za-z0-9_@.:/-]{1,128}$")
ACTIONS = {"start", "stop", "restart", "reload", "status", "is-active", "is-enabled", "enable", "disable"}
KILL_SIGNALS = {
    "TERM": getattr(signal, "SIGTERM", 15),
    "KILL": getattr(signal, "SIGKILL", 9),
    "HUP": getattr(signal, "SIGHUP", 1),
}


def systemd_available() -> bool:
    return shutil.which("systemctl") is not None


def service_status(name: str) -> dict[str, Any]:
    if not SERVICE_RE.match(name or ""):
        raise ValueError("服务名包含非法字符")
    if not systemd_available():
        return {"available": False, "name": name, "active": "unknown", "enabled": "unknown", "raw": "本机未安装 systemctl；当前为本地模拟/不支持真实服务管理。"}
    active = run_command(["systemctl", "is-active", name], timeout=10)
    enabled = run_command(["systemctl", "is-enabled", name], timeout=10)
    detail = run_command(["systemctl", "status", name, "--no-pager", "-l"], timeout=15)
    return {
        "available": True, "name": name,
        "active": active["stdout"].strip() or active["stderr"].strip(),
        "enabled": enabled["stdout"].strip() or enabled["stderr"].strip(),
        "detail": detail["stdout"][-12000:] or detail["stderr"][-4000:],
        "code": active["code"],
    }


def service_action(name: str, action: str, confirm: bool = False,
                   user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not SERVICE_RE.match(name or ""):
        raise ValueError("服务名包含非法字符")
    if action not in ACTIONS:
        raise ValueError("不支持的服务操作")
    if action in {"start", "stop", "restart", "reload"} and not confirm:
        raise ValueError("该操作会影响真实服务，必须显式确认 confirm=true")
    if not systemd_available():
        raise CommandError("本机没有 systemctl，无法执行真实服务操作", 127)
    if action == "status":
        return service_status(name)
    before = service_status(name)
    before_active = str(before.get("active", ""))
    before_enabled = str(before.get("enabled", ""))
    undo: list[dict[str, Any]] = []
    if action in {"stop", "restart"} and before_active == "active":
        undo.append(change_tx.command_op(["systemctl", "start", name], f"恢复服务 {name} 为 active"))
    elif action == "start" and before_active not in {"active", "activating"}:
        undo.append(change_tx.command_op(["systemctl", "stop", name], f"撤销启动，恢复服务 {name} 为 {before_active or 'inactive'}"))
    if action == "enable" and before_enabled != "enabled":
        undo.append(change_tx.command_op(["systemctl", "disable", name], f"撤销开机启动"))
    elif action == "disable" and before_enabled == "enabled":
        undo.append(change_tx.command_op(["systemctl", "enable", name], f"恢复开机启动"))
    snapshot = {"active_before": before_active, "enabled_before": before_enabled}

    def do() -> dict[str, Any]:
        result = run_command(["systemctl", action, name], timeout=30)
        if result["code"] != 0:
            raise CommandError(result["stderr"].strip() or f"systemctl {action} 失败", result["code"], result["stdout"], result["stderr"])
        return {"name": name, "action": action, "result": result}

    out = change_tx.run_tx("service_action", f"{name}:{action}", snapshot, undo, do, user=user)
    out["status"] = service_status(name)
    return out


def service_logs(name: str, lines: int = 200) -> dict[str, Any]:
    if not SERVICE_RE.match(name or ""):
        raise ValueError("服务名包含非法字符")
    lines = min(max(int(lines or 200), 20), 2000)
    if shutil.which("journalctl") is None:
        return {"available": False, "name": name, "logs": "", "message": "本机没有 journalctl"}
    result = run_command(["journalctl", "-u", name, "-n", str(lines), "--no-pager"], timeout=20)
    if result["code"] != 0:
        raise CommandError(result["stderr"].strip() or "读取日志失败", result["code"], result["stdout"], result["stderr"])
    return {"available": True, "name": name, "lines": lines, "logs": result["stdout"][-50000:]}


def _process_list_windows(limit: int) -> dict[str, Any]:
    import csv
    import io

    result = run_command(["tasklist", "/FO", "CSV", "/NH"], timeout=15)
    if result["code"] != 0:
        raise CommandError(result["stderr"].strip() or "读取进程失败", result["code"])
    items = []
    for row in csv.reader(io.StringIO(result["stdout"])):
        if len(row) < 5:
            continue
        name, pid, session, _session_no, mem = row[:5]
        mem_kb = int("".join(ch for ch in mem if ch.isdigit()) or 0)
        try:
            pid_value = int(pid)
        except ValueError:
            continue
        items.append({
            "PID": pid_value, "PPID": "", "USER": session, "%CPU": 0.0, "%MEM": 0.0,
            "RSS": mem_kb, "COMM": name, "ARGS": name,
        })
        if len(items) >= limit:
            break
    return {"items": items, "limit": limit, "raw": result["stdout"][-20000:]}


def process_list(limit: int = 50) -> dict[str, Any]:
    limit = min(max(int(limit or 50), 10), 200)
    if os.name == "nt":
        return _process_list_windows(limit)
    result = run_command([
        "ps", "-eo", "pid,ppid,user,pcpu,pmem,rss,comm,args",
        "--sort=-pcpu",
    ], timeout=15)
    if result["code"] != 0:
        raise CommandError(result["stderr"].strip() or "读取进程失败", result["code"])
    lines = result["stdout"].splitlines()
    if not lines:
        return {"items": [], "raw": ""}
    header = lines[0].split()
    items = []
    for line in lines[1:limit + 1]:
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        row = dict(zip(header, parts))
        try:
            row["pid"] = int(row.get("PID", 0))
            row["ppid"] = int(row.get("PPID", 0))
            row["pcpu"] = float(row.get("%CPU", 0))
            row["pmem"] = float(row.get("%MEM", 0))
            row["rss_kb"] = int(row.get("RSS", 0))
        except (TypeError, ValueError):
            pass
        items.append(row)
    return {"items": items, "limit": limit, "raw": result["stdout"][-20000:]}


def kill_process(pid: int, sig: str = "TERM", confirm: bool = False) -> dict[str, Any]:
    pid = int(pid or 0)
    if pid <= 1:
        raise ValueError("不能终止系统关键 PID")
    if pid == os.getpid() or pid == os.getppid():
        raise ValueError("不能终止面板自身或其父进程")
    if sig not in KILL_SIGNALS:
        raise ValueError("仅支持 TERM/KILL/HUP")
    if not confirm:
        raise ValueError("终止进程会中断对应服务，必须显式确认 confirm=true")
    try:
        os.kill(pid, KILL_SIGNALS[sig])
    except ProcessLookupError:
        raise FileNotFoundError(f"进程 {pid} 不存在")
    except PermissionError as exc:
        raise PermissionError(f"无权终止进程 {pid}") from exc
    return {"pid": pid, "signal": sig, "sent": True}
