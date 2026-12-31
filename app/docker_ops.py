"""Docker / Compose 管理：封装系统 docker CLI，零第三方依赖。

- 容器：列表、启停、重启、暂停、删除、日志（写操作走变更事务 + 审计）；
- 镜像：列表、拉取、删除、清理悬空镜像；
- Compose：项目列表、up / down / ps / logs，配置文件保存在 ``DATA_DIR/compose/<name>/docker-compose.yml``；
- 未安装 docker 时所有接口给出明确错误而不是崩溃。
"""
from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import change_tx
from .config import DATA_DIR
from .system_commands import CommandError, run_command

COMPOSE_DIR = DATA_DIR / "compose"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
IMAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,255}$")
ACTIONS = {"start", "stop", "restart", "pause", "unpause", "remove"}


def docker_available() -> bool:
    return shutil.which("docker") is not None


def _require_docker() -> None:
    if not docker_available():
        raise CommandError("本机未安装 docker（或不在 PATH）；无法使用容器管理", 127)


def _run(args: list[str], timeout: int = 60) -> dict[str, Any]:
    _require_docker()
    return run_command(["docker", *args], timeout=timeout)


def _json_lines(text: str) -> list[dict[str, Any]]:
    items = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except ValueError:
            continue
    return items


def version_info() -> dict[str, Any]:
    if not docker_available():
        return {"available": False, "version": "", "note": "本机未安装 docker"}
    res = run_command(["docker", "version", "--format", "{{.Server.Version}}"], timeout=15)
    return {
        "available": res["code"] == 0,
        "version": (res["stdout"] or "").strip(),
        "error": (res["stderr"] or "").strip()[:300] if res["code"] != 0 else "",
    }


def containers(all_items: bool = True) -> list[dict[str, Any]]:
    args = ["ps", "--format", "{{json .}}"]
    if all_items:
        args.insert(1, "-a")
    res = _run(args, timeout=30)
    if res["code"] != 0:
        raise CommandError((res["stderr"] or "docker ps 失败").strip()[:500], res["code"])
    items = []
    for raw in _json_lines(res["stdout"]):
        items.append({
            "id": raw.get("ID", ""),
            "name": raw.get("Names", ""),
            "image": raw.get("Image", ""),
            "state": (raw.get("State") or raw.get("Status") or "").lower(),
            "status": raw.get("Status", ""),
            "ports": raw.get("Ports", ""),
            "created": raw.get("CreatedAt", ""),
            "running_for": raw.get("RunningFor", ""),
        })
    return items


def container_logs(cid: str, tail: int = 200) -> dict[str, Any]:
    if not CONTAINER_RE.match(cid or ""):
        raise ValueError("容器 ID / 名称不合法")
    tail = min(max(int(tail or 200), 1), 5000)
    res = _run(["logs", "--tail", str(tail), cid], timeout=30)
    text = (res["stdout"] or "") + (res["stderr"] or "")
    return {"id": cid, "tail": tail, "logs": text[-200_000:]}


def container_action(cid: str, action: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not CONTAINER_RE.match(cid or ""):
        raise ValueError("容器 ID / 名称不合法")
    if action not in ACTIONS:
        raise ValueError("不支持的容器操作")
    args = {"start": ["start", cid], "stop": ["stop", cid], "restart": ["restart", cid],
            "pause": ["pause", cid], "unpause": ["unpause", cid], "remove": ["rm", "-f", cid]}[action]
    _require_docker()
    return change_tx.run_tx(
        f"docker_{action}", cid, {"container": cid, "action": action},
        [change_tx.note_op(f"docker {action} {cid} 无自动撤销；如需恢复请手动处理")],
        lambda: _run(args, timeout=120), user=user,
    )


def images() -> list[dict[str, Any]]:
    res = _run(["images", "--format", "{{json .}}"], timeout=30)
    if res["code"] != 0:
        raise CommandError((res["stderr"] or "docker images 失败").strip()[:500], res["code"])
    items = []
    for raw in _json_lines(res["stdout"]):
        items.append({
            "repository": raw.get("Repository", ""),
            "tag": raw.get("Tag", ""),
            "id": raw.get("ID", ""),
            "size": raw.get("Size", ""),
            "created": raw.get("CreatedAt", ""),
        })
    return items


def pull_image(ref: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not IMAGE_RE.match(ref or ""):
        raise ValueError("镜像名不合法")
    _require_docker()
    return change_tx.run_tx(
        "docker_pull", ref, {"image": ref}, [change_tx.note_op("拉取镜像无需撤销")],
        lambda: {"ref": ref, "output": (_run(["pull", ref], timeout=600)["stdout"] or "")[-2000:]},
        user=user,
    )


def remove_image(ref: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    if not IMAGE_RE.match(ref or ""):
        raise ValueError("镜像名不合法")
    _require_docker()
    return change_tx.run_tx(
        "docker_image_remove", ref, {"image": ref}, [change_tx.note_op("删除镜像不可自动恢复")],
        lambda: {"removed": ref, "output": (_run(["rmi", ref], timeout=120)["stdout"] or "")[-1000:]},
        user=user,
    )


def prune_images(user: dict[str, Any] | None = None) -> dict[str, Any]:
    _require_docker()
    return change_tx.run_tx(
        "docker_prune", "images", {}, [change_tx.note_op("清理悬空镜像不可恢复")],
        lambda: {"output": (_run(["image", "prune", "-f"], timeout=300)["stdout"] or "")[-1000:]},
        user=user,
    )


# ---------------------------------------------------------------------------
# Compose
# ---------------------------------------------------------------------------

def compose_root() -> Path:
    COMPOSE_DIR.mkdir(parents=True, exist_ok=True)
    return COMPOSE_DIR


def compose_path(name: str) -> Path:
    if not NAME_RE.match(name or ""):
        raise ValueError("项目名只能包含字母、数字、点、下划线和短横线")
    return compose_root() / name / "docker-compose.yml"


def list_compose() -> list[dict[str, Any]]:
    items = []
    for p in sorted(compose_root().glob("*/docker-compose.yml")):
        items.append({"name": p.parent.name, "path": str(p), "size": p.stat().st_size,
                      "modified": p.stat().st_mtime})
    return items


def read_compose(name: str) -> dict[str, Any]:
    p = compose_path(name)
    return {"name": name, "path": str(p), "content": p.read_text(encoding="utf-8") if p.exists() else ""}


def save_compose(name: str, content: str) -> dict[str, Any]:
    if not content.strip():
        raise ValueError("compose 内容不能为空")
    if len(content) > 200_000:
        raise ValueError("compose 内容过大")
    p = compose_path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return {"name": name, "path": str(p), "size": p.stat().st_size}


def _compose(name: str, args: list[str], timeout: int = 300) -> dict[str, Any]:
    p = compose_path(name)
    if not p.exists():
        raise FileNotFoundError(f"compose 项目 {name} 不存在")
    _require_docker()
    res = run_command(["docker", "compose", "-p", name, "-f", str(p), *args], timeout=timeout)
    if res["code"] != 0:
        raise CommandError((res["stderr"] or res["stdout"] or "docker compose 失败").strip()[:1000], res["code"])
    return res


def compose_up(name: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    _require_docker()
    return change_tx.run_tx(
        "compose_up", name, {"project": name}, [change_tx.note_op("compose up 不自动回滚，请用 compose_down 停止")],
        lambda: {"name": name, "output": (_compose(name, ["up", "-d", "--remove-orphans"])["stdout"] or "")[-2000:]},
        user=user,
    )


def compose_down(name: str, user: dict[str, Any] | None = None) -> dict[str, Any]:
    _require_docker()
    return change_tx.run_tx(
        "compose_down", name, {"project": name}, [change_tx.note_op("compose down 不自动回滚")],
        lambda: {"name": name, "output": (_compose(name, ["down"])["stdout"] or "")[-2000:]},
        user=user,
    )


def compose_ps(name: str) -> dict[str, Any]:
    res = _compose(name, ["ps", "--format", "json"], timeout=60)
    text = (res["stdout"] or "").strip()
    items: list[dict[str, Any]] = []
    if text.startswith("["):
        try:
            items = json.loads(text)
        except ValueError:
            items = []
    else:
        items = _json_lines(text)
    return {"name": name, "items": items}


def compose_logs(name: str, tail: int = 200) -> dict[str, Any]:
    tail = min(max(int(tail or 200), 1), 5000)
    res = _compose(name, ["logs", "--tail", str(tail)], timeout=60)
    return {"name": name, "logs": ((res["stdout"] or "") + (res["stderr"] or ""))[-200_000:]}
