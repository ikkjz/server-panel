from __future__ import annotations

import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from . import change_tx
from .config import BACKUP_DIR, NGINX_ROOT
from .system_commands import CommandError, run_command, run_shell

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9_*-]+\.)*[A-Za-z0-9_-]+$|^localhost$")
CRON_RE = re.compile(r"^(\S+\s+){4}\S+")


def _nginx_dirs() -> tuple[Path, Path]:
    available = NGINX_ROOT / "sites-available"
    enabled = NGINX_ROOT / "sites-enabled"
    available.mkdir(parents=True, exist_ok=True)
    enabled.mkdir(parents=True, exist_ok=True)
    return available, enabled


def nginx_installed() -> bool:
    return shutil.which("nginx") is not None


def nginx_test() -> dict[str, Any]:
    return run_command(["nginx", "-t"], timeout=15)


def _reload_nginx_raw() -> dict[str, Any]:
    result = run_command(["nginx", "-t"], timeout=15)
    if result["code"] != 0:
        raise CommandError("nginx 配置校验失败，未执行 reload", result["code"], result["stdout"], result["stderr"])
    return run_command(["systemctl", "reload", "nginx"], timeout=15)


def nginx_reload(user: dict[str, Any] | None = None) -> dict[str, Any]:
    return change_tx.run_tx(
        "nginx_reload", "nginx",
        {"step": "nginx -t 通过后才 systemctl reload nginx；配置内容回滚由站点备份负责"},
        [], _reload_nginx_raw, user=user,
    )


def _parse_site(path: Path, enabled: bool) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    domains = re.findall(r"server_name\s+([^;]+);", text)
    roots = re.findall(r"root\s+([^;]+);", text)
    return {
        "name": path.name,
        "domains": " ".join(domains[0].split()) if domains else "",
        "root": roots[0] if roots else "",
        "enabled": enabled,
        "config": text,
    }


def list_sites() -> dict[str, Any]:
    available, enabled = _nginx_dirs()
    sites = []
    for path in sorted(available.iterdir()):
        if not path.is_file():
            continue
        link = enabled / path.name
        sites.append(_parse_site(path, link.exists()))
    return {"installed": nginx_installed(), "root": str(NGINX_ROOT), "sites": sites}


def _backup_nginx_file(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup_dir = BACKUP_DIR / "nginx"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"{path.name}.{stamp}.conf"
    shutil.copy2(path, target)
    return target


def create_site(name: str, domain: str, root: str = "", user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not NAME_RE.match(name or ""):
        raise ValueError("站点名只能包含字母、数字、下划线和短横线")
    domain = (domain or "").strip()
    if not domain or not all(DOMAIN_RE.match(x.strip()) for x in domain.split()):
        raise ValueError("请输入合法域名，多个域名用空格分隔")
    if root and not re.match(r"^/[A-Za-z0-9_./-]*$", root):
        raise ValueError("网站根目录只能包含安全的绝对路径字符")
    if not nginx_installed():
        raise CommandError("系统未安装 nginx；请先安装后再创建站点", 127)
    available, enabled = _nginx_dirs()
    conf = available / name
    if conf.exists():
        raise ValueError(f"站点 {name} 已存在")
    link = enabled / name
    undo = [
        change_tx.command_op(["systemctl", "reload", "nginx"], "重载 nginx 以回到操作前配置"),
        change_tx.file_delete_op(link, "删除新建的启用软链"),
        change_tx.file_delete_op(conf, "删除新建的站点配置"),
    ]

    def do() -> dict[str, Any]:
        web_root = Path(root or f"/var/www/{name}")
        web_root.mkdir(parents=True, exist_ok=True)
        index = web_root / "index.html"
        if not index.exists():
            index.write_text(f"<!doctype html><html><body><h1>{name}</h1><p>由 Server Panel 创建</p></body></html>", encoding="utf-8")
        config = f"""server {{
    listen 80;
    server_name {domain};
    root {web_root};
    index index.html index.htm;

    location / {{
        try_files $uri $uri/ =404;
    }}
}}
"""
        tmp = conf.with_suffix(".tmp")
        tmp.write_text(config, encoding="utf-8")
        tmp.replace(conf)
        test = nginx_test()
        if test["code"] != 0:
            conf.unlink(missing_ok=True)
            raise CommandError("nginx 配置校验失败，已回滚新配置", test["code"], test["stdout"], test["stderr"])
        try:
            link.symlink_to(conf)
        except FileExistsError:
            pass
        reload_result = _reload_nginx_raw()
        return {"name": name, "domain": domain, "root": str(web_root), "reload": reload_result}

    return change_tx.run_tx("site_create", name, {"domain": domain}, undo, do, user=user)


def set_site_enabled(name: str, enabled: bool, user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not NAME_RE.match(name or ""):
        raise ValueError("非法站点名")
    available, enabled_dir = _nginx_dirs()
    conf = available / name
    if not conf.is_file():
        raise FileNotFoundError("站点配置不存在")
    link = enabled_dir / name
    was_enabled = link.exists()
    undo = [change_tx.command_op(["systemctl", "reload", "nginx"], "重载 nginx 回到操作前状态")]
    if enabled:
        if not was_enabled:
            undo.append(change_tx.file_delete_op(link, "删除新建的启用软链"))
    else:
        if was_enabled:
            undo.append(change_tx.symlink_op(link, conf))

    def do() -> dict[str, Any]:
        if enabled:
            if not link.exists():
                link.symlink_to(conf)
        else:
            link.unlink(missing_ok=True)
        result = _reload_nginx_raw()
        return {"name": name, "enabled": enabled, "reload": result}

    return change_tx.run_tx("site_enable" if enabled else "site_disable", name, {"was_enabled": was_enabled}, undo, do, user=user)


def delete_site(name: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not NAME_RE.match(name or ""):
        raise ValueError("非法站点名")
    available, enabled = _nginx_dirs()
    conf = available / name
    if not conf.is_file():
        raise FileNotFoundError("站点配置不存在")
    link = enabled / name
    was_enabled = link.exists()
    backup = _backup_nginx_file(conf)
    undo = [change_tx.command_op(["systemctl", "reload", "nginx"], "重载 nginx 回到操作前配置")]
    if was_enabled:
        undo.append(change_tx.symlink_op(link, conf))
    if backup is not None:
        undo.append({"type": "file_restore", "backup": str(backup), "target": str(conf), "label": "恢复站点配置"})

    def do() -> dict[str, Any]:
        (enabled / name).unlink(missing_ok=True)
        conf.unlink()
        _reload_nginx_raw()
        return {"deleted": name}

    return change_tx.run_tx("site_delete", name, {"was_enabled": was_enabled, "backup": str(backup) if backup else None}, undo, do, user=user)


def firewall_status() -> dict[str, Any]:
    if shutil.which("ufw") is None:
        return {"installed": False, "status": "未安装 ufw", "raw": ""}
    result = run_command(["ufw", "status", "verbose"], timeout=15)
    return {"installed": True, "status": result["stdout"].strip() or result["stderr"].strip(), "raw": result}


def _ufw_undo_ops(action: str, rule: str) -> tuple[list[dict[str, Any]], str]:
    """优先用 /etc/ufw 规则文件快照回滚；读不到时退化为逆向命令。"""
    ops: list[dict[str, Any]] = []
    snapshots = []
    for candidate in (Path("/etc/ufw/user.rules"), Path("/etc/ufw/user6.rules")):
        try:
            if candidate.is_file():
                snapshots.append(change_tx.snapshot_file(candidate, f"ufw 规则文件 {candidate}"))
        except OSError:
            pass
    if snapshots:
        # perform_undo 逆序执行：先恢复文件，再 reload
        ops.append(change_tx.command_op(["ufw", "reload"], "重载 ufw 规则"))
        ops.extend(snapshots)
        return ops, "rules_file"
    if action in {"allow", "deny"}:
        ops.append(change_tx.command_op(["ufw", "delete", rule], f"撤销新增规则 {rule}"))
    elif action == "delete":
        ops.append(change_tx.note_op("删除的规则没有规则文件快照，无法自动恢复"))
    elif action == "enable":
        ops.append(change_tx.command_op(["ufw", "disable"], "撤销启用"))
    elif action == "disable":
        ops.append(change_tx.command_op(["ufw", "--force", "enable"], "撤销禁用"))
    elif action == "reset":
        ops.append(change_tx.note_op("reset 清空规则且无规则文件快照，无法自动恢复"))
    return ops, "inverse_command"


def firewall_rule(action: str, rule: str, confirm_enable: bool = False,
                  user: dict[str, Any] | None = None) -> dict[str, Any]:
    rule = (rule or "").strip()
    if action not in {"allow", "deny", "delete", "enable", "disable", "reset"}:
        raise ValueError("不支持的防火墙操作")
    if action in {"allow", "deny", "delete"}:
        if not re.match(r"^[A-Za-z0-9_.:/-]+(?:/(tcp|udp))?$", rule):
            raise ValueError("规则格式无效，例如 80/tcp、443、192.168.1.0/24")
        cmd = ["ufw", action, rule]
    else:
        if action == "enable" and not confirm_enable:
            raise ValueError("启用防火墙可能断开 SSH，请显式确认 confirm_enable=true")
        cmd = ["ufw", action]
    before = firewall_status()
    undo, undo_source = _ufw_undo_ops(action, rule)
    snapshot = {"status_before": (before.get("status") or "")[:2000], "undo_source": undo_source}

    def do() -> dict[str, Any]:
        result = run_command(cmd, timeout=20)
        if result["code"] != 0:
            raise CommandError(result["stderr"].strip() or "防火墙命令失败", result["code"], result["stdout"], result["stderr"])
        return {"action": action, "rule": rule, "result": result}

    return change_tx.run_tx("firewall", f"{action} {rule}".strip(), snapshot, undo, do, user=user)


def cron_list() -> dict[str, Any]:
    if shutil.which("crontab") is None:
        return {"jobs": [], "raw": "", "available": False, "message": "本机未安装 crontab；当前环境无法管理系统计划任务"}
    result = run_command(["crontab", "-l"], timeout=10)
    if result["code"] != 0 and "no crontab" in (result["stderr"] + result["stdout"]).lower():
        return {"jobs": [], "raw": "", "available": True}
    if result["code"] != 0:
        raise CommandError(result["stderr"].strip() or "读取 crontab 失败", result["code"])
    jobs = []
    for idx, line in enumerate(result["stdout"].splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        jobs.append({"id": idx, "line": stripped, "schedule": stripped.split(None, 5)[:5], "command": stripped.split(None, 5)[5] if len(stripped.split(None, 5)) > 5 else ""})
    return {"jobs": jobs, "raw": result["stdout"], "available": True}


def _cron_write(lines: list[str]) -> None:
    content = "\n".join(lines) + "\n"
    tmp = Path(tempfile.gettempdir()) / f"panel-cron-{os.getpid()}-{time.time_ns()}"
    tmp.write_text(content, encoding="utf-8")
    try:
        result = run_command(["crontab", str(tmp)], timeout=10)
        if result["code"] != 0:
            raise CommandError(result["stderr"].strip() or "写入 crontab 失败", result["code"])
    finally:
        tmp.unlink(missing_ok=True)


def cron_add(schedule: str, command: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    schedule = (schedule or "").strip()
    command = (command or "").strip()
    if not CRON_RE.match(schedule + " ") or not command:
        raise ValueError("请输入合法的 5 段 cron 表达式和执行命令")
    current = cron_list()
    if not current.get("available", True):
        raise CommandError("本机未安装 crontab，无法写入系统计划任务", 127)
    lines = [j["line"] for j in current["jobs"]]
    lines.append(f"{schedule} {command}")
    undo = [change_tx.crontab_op(current["raw"] if current["raw"].strip() else None, "恢复 crontab 到添加前")]
    snapshot = {"crontab_before": current["raw"][:4000]}
    return change_tx.run_tx("cron_add", f"{schedule} {command}"[:200], snapshot, undo,
                            lambda: (_cron_write(lines), cron_list())[1], user=user)


def cron_delete(index: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    current = cron_list()
    if not current.get("available", True):
        raise CommandError("本机未安装 crontab，无法管理系统计划任务", 127)
    if index < 0 or index >= len(current["jobs"]):
        raise FileNotFoundError("任务序号不存在")
    lines = [j["line"] for j in current["jobs"]]
    removed = lines.pop(index)
    undo = [change_tx.crontab_op(current["raw"] if current["raw"].strip() else None, "恢复被删除的计划任务")]
    snapshot = {"crontab_before": current["raw"][:4000], "removed": removed[:500]}
    return change_tx.run_tx("cron_delete", removed[:200], snapshot, undo,
                            lambda: (_cron_write(lines), cron_list())[1], user=user)


def service_status(name: str) -> dict[str, Any]:
    result = run_command(["systemctl", "is-active", name], timeout=10)
    return {"service": name, "active": result["stdout"].strip(), "code": result["code"]}
