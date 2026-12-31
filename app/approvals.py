"""操作审批流：高风险操作先申请，由另一名管理员批准后执行。

- 策略：`PANEL_APPROVAL_ACTIONS`（逗号分隔）或面板设置里的 `approval_actions`；
  留空表示关闭审批（所有操作直接执行）；
- 默认策略：firewall, service_action, process_kill, restore_files, restore_database；
- 四眼原则：申请人不能批准自己的审批单（除非设置 PANEL_APPROVAL_SELF_APPROVE=1）；
- 审批通过后立即执行一次并把结果写回审批单；执行失败时状态为 failed，不会自动重试。
"""
from __future__ import annotations

import os
import time
from typing import Any

from . import notifications
from .db import (
    create_approval, decide_approval, finish_approval, get_approval,
    get_setting, list_approvals, set_setting,
)

GATED_ACTIONS = {
    "firewall": "防火墙规则/启停/重置",
    "nginx_reload": "Nginx 重载",
    "cron_change": "系统 crontab 增删",
    "service_action": "systemd 服务启停/重启",
    "process_kill": "终止进程",
    "restore_files": "恢复文件备份",
    "restore_database": "数据库恢复（SQLite / MySQL / PostgreSQL）",
    "terminal_exec": "命令执行",
}

DEFAULT_POLICY = "firewall,service_action,process_kill,restore_files,restore_database"


def policy() -> list[str]:
    stored = get_setting("approval_actions", None)
    raw = stored if stored is not None else os.getenv("PANEL_APPROVAL_ACTIONS", DEFAULT_POLICY)
    return [x.strip() for x in str(raw or "").split(",") if x.strip() in GATED_ACTIONS]


def set_policy(actions: list[str]) -> list[str]:
    cleaned = []
    for raw in actions or []:
        key = str(raw).strip()
        if key and key not in GATED_ACTIONS:
            raise ValueError(f"未知的审批动作: {key}")
        if key and key not in cleaned:
            cleaned.append(key)
    set_setting("approval_actions", ",".join(cleaned))
    return cleaned


def is_required(action: str) -> bool:
    return action in policy()


def policy_summary() -> dict[str, Any]:
    return {"actions": policy(), "available": GATED_ACTIONS,
            "self_approve_allowed": os.getenv("PANEL_APPROVAL_SELF_APPROVE", "0") == "1"}


def request(action: str, target: str, params: dict[str, Any], reason: str,
            user: dict[str, Any]) -> dict[str, Any]:
    approval_id = create_approval(action, target, params, reason, user)
    record = get_approval(approval_id) or {"id": approval_id}
    notifications.dispatch(
        "Server Panel 审批请求",
        f"{user.get('username', '')} 申请执行 {action}（{target}）：{reason or '未填写原因'}；审批单 #{approval_id}",
        "warning", "approval_request",
    )
    return record


def _execute(action: str, params: dict[str, Any], user: dict[str, Any]) -> Any:
    from . import backup_ops, database_ops, services, system_ops
    from .db import add_command_history
    from .system_commands import run_shell

    if action == "firewall":
        return services.firewall_rule(params.get("action", ""), params.get("rule", ""),
                                      bool(params.get("confirm_enable")), user=user)
    if action == "nginx_reload":
        return services.nginx_reload(user=user)
    if action == "cron_change":
        if params.get("op") == "add":
            return services.cron_add(params.get("schedule", ""), params.get("command", ""), user=user)
        return services.cron_delete(int(params.get("index", -1)), user=user)
    if action == "service_action":
        return system_ops.service_action(params.get("name", ""), params.get("action", ""), True, user=user)
    if action == "process_kill":
        return system_ops.kill_process(int(params.get("pid", 0)), params.get("signal", "TERM"), True)
    if action == "restore_files":
        return backup_ops.restore_files_backup(params.get("filename", ""), params.get("destination", ""), user=user)
    if action == "restore_database":
        engine = str(params.get("engine", "sqlite")).lower()
        if engine in {"mysql", "postgresql"}:
            return database_ops.automatic_restore(
                engine, params.get("filename", ""), params.get("database", ""),
                params.get("host", "127.0.0.1"), int(params.get("port") or 0),
                params.get("user", ""), params.get("password", ""), actor=user,
            )
        return backup_ops.automatic_restore_sqlite(params.get("filename", ""), user=user)
    if action == "terminal_exec":
        command = str(params.get("command", ""))
        timeout = min(int(params.get("timeout", 30) or 30), 120)
        started = time.perf_counter()
        result = run_shell(command, timeout)
        add_command_history(user.get("user_id") or user.get("id"), command, result.get("code"),
                            result.get("stdout", ""), result.get("stderr", ""),
                            int((time.perf_counter() - started) * 1000), str(params.get("ip", "")))
        return result
    raise ValueError(f"审批动作暂不支持自动执行: {action}")


def approve(approval_id: int, user: dict[str, Any], note: str = "") -> dict[str, Any]:
    record = get_approval(approval_id)
    if not record:
        raise FileNotFoundError("审批单不存在")
    if record["status"] != "pending":
        raise ValueError("该审批单已处理，不能重复审批")
    if record.get("requested_by") == (user.get("user_id") or user.get("id")) \
            and os.getenv("PANEL_APPROVAL_SELF_APPROVE", "0") != "1":
        raise PermissionError("申请人不能批准自己的审批单，需要另一名管理员审批")
    if not decide_approval(approval_id, "approved", user.get("user_id") or user.get("id"),
                           str(user.get("username", "")), note):
        raise ValueError("审批单已被其他管理员处理")
    try:
        result = _execute(record["action"], record.get("params") or {}, user)
    except Exception as exc:
        finish_approval(approval_id, "failed", None, str(exc))
        raise
    finish_approval(approval_id, "executed", result, "审批通过并已执行")
    return get_approval(approval_id) or record


def reject(approval_id: int, user: dict[str, Any], note: str = "") -> dict[str, Any]:
    record = get_approval(approval_id)
    if not record:
        raise FileNotFoundError("审批单不存在")
    if record["status"] != "pending":
        raise ValueError("该审批单已处理")
    if not decide_approval(approval_id, "rejected", user.get("user_id") or user.get("id"),
                           str(user.get("username", "")), note):
        raise ValueError("审批单已被其他管理员处理")
    return get_approval(approval_id) or record


def cancel(approval_id: int, user: dict[str, Any]) -> dict[str, Any]:
    record = get_approval(approval_id)
    if not record:
        raise FileNotFoundError("审批单不存在")
    if record["status"] != "pending":
        raise ValueError("只有待审批的申请可以撤回")
    uid = user.get("user_id") or user.get("id")
    if record.get("requested_by") != uid and user.get("role") != "admin":
        raise PermissionError("只有申请人或管理员可以撤回申请")
    decide_approval(approval_id, "cancelled", uid, str(user.get("username", "")), "申请人撤回")
    return get_approval(approval_id) or record


def history(limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
    return list_approvals(limit, status)
