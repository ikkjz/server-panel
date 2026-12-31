"""多机管理 / 节点。

两种模式：
- agent：在节点上跑一个 Server Panel（设置 PANEL_NODE_AGENT=1 与共享令牌），本面板通过 HTTP 调
  `/api/agent/ping|info|exec`（`X-Node-Token` 校验）；
- ssh：本机有 ssh 客户端时，用 `ssh -o BatchMode=yes user@host <command>` 执行。

节点信息存 `nodes` 表；支持添加 / 删除 / 测试 / 单节点执行 / 批量执行（结果写入命令历史与审计）。
"""
from __future__ import annotations

import hmac
import json
import os
import platform
import shutil
import socket
import time
import urllib.error
import urllib.request
from typing import Any

from .config import DATA_DIR
from .db import connect, get_setting, set_setting
from .system_commands import CommandError, run_command, run_shell

NAME_RE_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
NODE_TOKEN_SETTING = "node_agent_token"


def _init(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at REAL NOT NULL,
            name TEXT NOT NULL UNIQUE,
            host TEXT NOT NULL,
            port INTEGER NOT NULL DEFAULT 8787,
            mode TEXT NOT NULL DEFAULT 'agent',
            token TEXT,
            ssh_user TEXT,
            ssh_port INTEGER NOT NULL DEFAULT 22,
            enabled INTEGER NOT NULL DEFAULT 1,
            last_seen REAL,
            last_status TEXT,
            last_error TEXT
        )"""
    )


def agent_token() -> str:
    """本机作为节点时的共享令牌（首次自动生成）。"""
    token = get_setting(NODE_TOKEN_SETTING) or os.getenv("PANEL_NODE_AGENT_TOKEN", "")
    if not token:
        import secrets

        token = secrets.token_urlsafe(24)
        set_setting(NODE_TOKEN_SETTING, token)
    return token


def agent_enabled() -> bool:
    return os.getenv("PANEL_NODE_AGENT", "1") == "1"


def _validate_node(name: str, host: str, port: int, mode: str) -> None:
    if not name or len(name) > 64 or not set(name) <= NAME_RE_CHARS:
        raise ValueError("节点名只能包含字母、数字、下划线、点和短横线")
    if not host or len(host) > 255 or any(c.isspace() for c in host):
        raise ValueError("主机地址不合法")
    if not (1 <= int(port) <= 65535):
        raise ValueError("端口不合法")
    if mode not in {"agent", "ssh"}:
        raise ValueError("节点模式只能是 agent 或 ssh")


def add_node(name: str, host: str, port: int = 8787, mode: str = "agent", token: str = "",
             ssh_user: str = "", ssh_port: int = 22) -> dict[str, Any]:
    _validate_node(name, host, int(port), mode)
    with connect() as conn:
        _init(conn)
        if conn.execute("SELECT 1 FROM nodes WHERE name=?", (name,)).fetchone():
            raise ValueError(f"节点 {name} 已存在")
        cur = conn.execute(
            "INSERT INTO nodes(created_at,name,host,port,mode,token,ssh_user,ssh_port,enabled) "
            "VALUES(?,?,?,?,?,?,?,?,1)",
            (time.time(), name, host.strip(), int(port), mode, token.strip(), ssh_user.strip(), int(ssh_port or 22)),
        )
        node_id = int(cur.lastrowid)
    return get_node(node_id)


def list_nodes() -> list[dict[str, Any]]:
    with connect() as conn:
        _init(conn)
        rows = conn.execute("SELECT * FROM nodes ORDER BY id").fetchall()
        items = []
        for r in rows:
            item = dict(r)
            item.pop("token", None)  # 不通过列表接口泄露令牌
            item["has_token"] = bool(r["token"])
            items.append(item)
        return items


def get_node(node_id: int) -> dict[str, Any]:
    with connect() as conn:
        _init(conn)
        row = conn.execute("SELECT * FROM nodes WHERE id=?", (int(node_id),)).fetchone()
    if not row:
        raise FileNotFoundError("节点不存在")
    return dict(row)


def delete_node(node_id: int) -> dict[str, Any]:
    node = get_node(node_id)
    with connect() as conn:
        _init(conn)
        conn.execute("DELETE FROM nodes WHERE id=?", (node_id,))
    return {"deleted": node_id, "name": node["name"]}


def _mark(node_id: int, status: str, error: str = "") -> None:
    with connect() as conn:
        _init(conn)
        conn.execute("UPDATE nodes SET last_seen=?, last_status=?, last_error=? WHERE id=?",
                     (time.time(), status, error[:500], node_id))


def _agent_post(node: dict[str, Any], path: str, payload: dict[str, Any], timeout: int = 15) -> dict[str, Any]:
    url = f"http://{node['host']}:{int(node.get('port') or 8787)}{path}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "X-Node-Token": node.get("token") or "",
        "User-Agent": "ServerPanel-Node/1.0",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise CommandError(f"节点返回 HTTP {exc.code}: {detail}", exc.code) from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise CommandError(f"节点不可达: {exc}") from exc
    if not data.get("ok"):
        raise CommandError(str(data.get("error") or "节点调用失败"))
    return data.get("data") or {}


def _ssh_base(node: dict[str, Any]) -> list[str]:
    if shutil.which("ssh") is None:
        raise CommandError("本机没有 ssh 客户端，无法使用 ssh 模式节点", 127)
    user = node.get("ssh_user") or "root"
    return ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
            "-o", "ConnectTimeout=5", "-p", str(int(node.get("ssh_port") or 22)),
            f"{user}@{node['host']}"]


def ping_node(node: dict[str, Any], timeout: int = 10) -> dict[str, Any]:
    try:
        if node.get("mode") == "ssh":
            res = run_command([*_ssh_base(node), "uname -a; hostname"], timeout=timeout)
            if res["code"] != 0:
                raise CommandError((res["stderr"] or "ssh 执行失败").strip()[:300], res["code"])
            out = {"status": "alive", "mode": "ssh", "output": (res["stdout"] or "").strip()[:500]}
        else:
            out = _agent_post(node, "/api/agent/ping", {}, timeout=timeout)
            out["mode"] = "agent"
        _mark(int(node["id"]), "alive", "")
        return out
    except Exception as exc:
        _mark(int(node["id"]), "down", str(exc))
        raise


def exec_node(node: dict[str, Any], command: str, timeout: int = 30) -> dict[str, Any]:
    if not (command or "").strip():
        raise ValueError("命令不能为空")
    if node.get("mode") == "ssh":
        res = run_command([*_ssh_base(node), command], timeout=timeout)
        return {"node": node["name"], "code": res["code"], "stdout": res["stdout"][-20000:],
                "stderr": res["stderr"][-20000:], "mode": "ssh"}
    data = _agent_post(node, "/api/agent/exec", {"command": command, "timeout": timeout}, timeout=timeout + 10)
    data["node"] = node["name"]
    data["mode"] = "agent"
    return data


def batch_exec(command: str, node_ids: list[int] | None = None, timeout: int = 30) -> dict[str, Any]:
    nodes = list_nodes()
    if node_ids:
        wanted = {int(i) for i in node_ids}
        nodes = [n for n in nodes if int(n["id"]) in wanted]
    results = []
    for item in nodes:
        try:
            node = get_node(int(item["id"]))
            results.append({"node": item["name"], "ok": True, **exec_node(node, command, timeout=timeout)})
        except Exception as exc:
            results.append({"node": item["name"], "ok": False, "error": str(exc)[:500]})
    return {"command": command, "total": len(results), "ok": sum(1 for r in results if r.get("ok")),
            "results": results}


# ---------------------------------------------------------------------------
# 节点侧：被调用的 agent 端点实现
# ---------------------------------------------------------------------------

def agent_ping() -> dict[str, Any]:
    from . import __version__

    return {"status": "alive", "hostname": socket.gethostname(), "platform": platform.platform(),
            "version": __version__, "time": time.time()}


def agent_info() -> dict[str, Any]:
    from . import __version__
    from . import metrics

    info: dict[str, Any] = {"hostname": socket.gethostname(), "version": __version__,
                            "platform": platform.platform()}
    try:
        info["metrics"] = metrics.overview()
    except Exception as exc:  # 指标采集失败不应影响 ping
        info["metrics_error"] = str(exc)[:200]
    return info


def agent_exec(command: str, timeout: int = 30) -> dict[str, Any]:
    timeout = min(max(int(timeout or 30), 1), 300)
    res = run_shell(command, timeout=timeout)
    return {"code": res["code"], "stdout": res["stdout"][-20000:], "stderr": res["stderr"][-20000:]}
