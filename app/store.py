"""软件商店 / 一键安装：内置软件目录，基于 apt-get 的安装与卸载。

- 目录覆盖常见运行环境：Nginx、MariaDB、MySQL、PostgreSQL、Redis、PHP 多版本、Node.js、Docker、Certbot、Composer；
- 安装 / 卸载为后台任务（`store_jobs` 表记录状态与日志），可通过 API 轮询；
- 未安装 apt-get（非 Debian 系或容器内）时给出明确错误；
- 安装完成后可选自动启动服务（systemctl enable --now）。
"""
from __future__ import annotations

import os
import re
import shutil
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from .config import DATA_DIR
from .db import connect
from .system_commands import CommandError, run_command

PHP_EXTENSIONS = ["fpm", "cli", "mysql", "curl", "xml", "mbstring", "zip", "gd", "intl", "bcmath"]

CATALOG: list[dict[str, Any]] = [
    {"id": "nginx", "name": "Nginx", "category": "web", "description": "高性能 Web 服务器 / 反向代理",
     "packages": ["nginx"], "service": "nginx"},
    {"id": "mariadb", "name": "MariaDB", "category": "database", "description": "MySQL 兼容数据库（推荐）",
     "packages": ["mariadb-server", "mariadb-client"], "service": "mariadb"},
    {"id": "mysql", "name": "MySQL", "category": "database", "description": "Oracle MySQL Server",
     "packages": ["mysql-server", "mysql-client"], "service": "mysql"},
    {"id": "postgresql", "name": "PostgreSQL", "category": "database", "description": "关系型数据库",
     "packages": ["postgresql", "postgresql-client"], "service": "postgresql"},
    {"id": "redis", "name": "Redis", "category": "database", "description": "内存键值缓存",
     "packages": ["redis-server"], "service": "redis-server"},
    {"id": "php", "name": "PHP", "category": "runtime", "description": "PHP + PHP-FPM（多版本）",
     "versions": {v: [f"php{v}-{ext}" for ext in PHP_EXTENSIONS] for v in ("8.1", "8.2", "8.3")},
     "service": "php{version}-fpm"},
    {"id": "nodejs", "name": "Node.js", "category": "runtime", "description": "JavaScript 运行时（NodeSource 源）",
     "versions": {"20": ["nodejs"], "22": ["nodejs"]}, "service": "",
     "repos": {
         "20": {"name": "nodesource", "key_url": "https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key",
                "line": "deb [signed-by={keyring}] https://deb.nodesource.com/node_20.x nodistro main"},
         "22": {"name": "nodesource", "key_url": "https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key",
                "line": "deb [signed-by={keyring}] https://deb.nodesource.com/node_22.x nodistro main"},
     }},
    {"id": "docker", "name": "Docker", "category": "container", "description": "容器运行时（docker.io）",
     "packages": ["docker.io"], "service": "docker"},
    {"id": "certbot", "name": "Certbot", "category": "security", "description": "Let's Encrypt 证书客户端（命令行）",
     "packages": ["certbot"]},
    {"id": "composer", "name": "Composer", "category": "runtime", "description": "PHP 依赖管理器",
     "packages": ["composer"]},
]

_BY_ID = {item["id"]: item for item in CATALOG}
_job_lock = threading.Lock()


def apt_available() -> bool:
    return shutil.which("apt-get") is not None


def catalog() -> list[dict[str, Any]]:
    items = []
    for item in CATALOG:
        entry = {k: v for k, v in item.items() if k not in ("versions", "repos")}
        if "versions" in item:
            entry["versions"] = sorted(item["versions"].keys())
        entry["repo_versions"] = sorted((item.get("repos") or {}).keys())
        items.append(entry)
    return items


def _packages_for(software: str, version: str | None = None) -> tuple[list[str], str]:
    item = _BY_ID.get(software)
    if not item:
        raise ValueError(f"软件不存在: {software}")
    versions = item.get("versions")
    if versions:
        version = version or sorted(versions.keys())[-1]
        if version not in versions:
            raise ValueError(f"{item['name']} 不支持版本 {version}，可选: {', '.join(sorted(versions))}")
        return versions[version], version
    return item["packages"], ""


def _package_installed(pkg: str) -> bool:
    if shutil.which("dpkg-query"):
        res = run_command(["dpkg-query", "-W", "-f=${Status}", pkg], timeout=10)
        return res["code"] == 0 and "installed" in (res["stdout"] or "")
    return False


def installed_status() -> list[dict[str, Any]]:
    result = []
    for item in CATALOG:
        versions = item.get("versions")
        if versions:
            installed_versions = []
            for ver, pkgs in versions.items():
                core = pkgs[0]
                if _package_installed(core):
                    installed_versions.append(ver)
            result.append({"id": item["id"], "name": item["name"], "installed": bool(installed_versions),
                           "installed_versions": installed_versions, "versions": sorted(versions.keys())})
        else:
            installed = all(_package_installed(p) for p in item["packages"]) if item["packages"] else False
            result.append({"id": item["id"], "name": item["name"], "installed": installed,
                           "installed_versions": [""] if installed else [], "versions": []})
    return result


def _init_jobs_table(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS store_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at REAL NOT NULL,
            finished_at REAL,
            software TEXT NOT NULL,
            version TEXT,
            action TEXT NOT NULL,
            packages TEXT,
            status TEXT NOT NULL,
            log TEXT,
            user_id INTEGER,
            username TEXT
        )"""
    )


def _new_job(software: str, version: str, action: str, packages: list[str], user: dict[str, Any] | None) -> int:
    now = time.time()
    with connect() as conn:
        _init_jobs_table(conn)
        cur = conn.execute(
            "INSERT INTO store_jobs(created_at, software, version, action, packages, status, log, user_id, username) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (now, software, version, action, " ".join(packages), "running", "", (user or {}).get("user_id"), (user or {}).get("username")),
        )
        return int(cur.lastrowid)


def _update_job(job_id: int, status: str, log: str, finished: bool = False) -> None:
    with connect() as conn:
        _init_jobs_table(conn)
        conn.execute(
            "UPDATE store_jobs SET status=?, log=?, finished_at=? WHERE id=?",
            (status, log[-20000:], time.time() if finished else None, job_id),
        )


def get_job(job_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        _init_jobs_table(conn)
        row = conn.execute("SELECT * FROM store_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None


def list_jobs(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        _init_jobs_table(conn)
        rows = conn.execute("SELECT * FROM store_jobs ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]


def _keyring_dir() -> Path:
    return Path(os.getenv("PANEL_APT_KEYRING_DIR", "/usr/share/keyrings"))


def _sources_dir() -> Path:
    return Path(os.getenv("PANEL_APT_SOURCES_DIR", "/etc/apt/sources.list.d"))


def add_apt_repo(name: str, key_url: str, line: str, keyring_name: str = "") -> dict[str, Any]:
    """添加第三方 apt 源：下载 GPG 公钥到 keyring 目录，写 sources.list.d/<name>.list。

    line 中的 {keyring} 会替换为实际 keyring 路径（用于 signed-by）。
    """
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,40}$", name or ""):
        raise ValueError("apt 源名称不合法")
    keyring = _keyring_dir() / f"{keyring_name or name}.gpg"
    keyring.parent.mkdir(parents=True, exist_ok=True)
    tmp = keyring.with_suffix(".tmp")
    if key_url.startswith("http://") or key_url.startswith("https://"):
        with urllib.request.urlopen(key_url, timeout=30) as resp:
            data = resp.read()
    else:
        data = Path(key_url).read_bytes()
    tmp.write_bytes(data)
    gpg = shutil.which("gpg")
    if gpg:
        res = run_command([gpg, "--batch", "--yes", "--dearmor", "-o", str(keyring), str(tmp)], timeout=30)
        if res["code"] != 0:
            tmp.replace(keyring)
    else:
        tmp.replace(keyring)
    tmp.unlink(missing_ok=True)
    sources = _sources_dir() / f"{name}.list"
    sources.parent.mkdir(parents=True, exist_ok=True)
    sources.write_text(line.replace("{keyring}", str(keyring)) + "\n", encoding="utf-8")
    return {"name": name, "keyring": str(keyring), "list": str(sources)}


def _apply_repo(software: str, version: str) -> dict[str, Any] | None:
    item = _BY_ID.get(software) or {}
    repo = (item.get("repos") or {}).get(version or "")
    if not repo:
        return None
    return add_apt_repo(repo["name"], repo["key_url"], repo["line"])


def _apt(args: list[str], timeout: int = 900) -> tuple[int, str]:
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    res = run_command(["apt-get", *args], timeout=timeout, env=env)
    return res["code"], ((res["stdout"] or "") + (res["stderr"] or ""))[-20000:]


def _run_job(job_id: int, software: str, version: str, action: str, packages: list[str], start_service: bool) -> None:
    logs: list[str] = []
    try:
        logs.append(f"$ apt-get {'install -y' if action == 'install' else 'remove -y'} {' '.join(packages)}\n")
        if action == "install":
            try:
                repo = _apply_repo(software, version)
                if repo:
                    logs.append(f"$ added apt repo {repo['name']} -> {repo['list']}\n")
            except Exception as exc:
                logs.append(f"\nWARN: 添加第三方源失败: {exc}\n")
            code, out = _apt(["update"], timeout=600)
            logs.append(out)
            if code != 0:
                _update_job(job_id, "failed", "".join(logs), finished=True)
                return
            code, out = _apt(["install", "-y", "--no-install-recommends", *packages])
        else:
            code, out = _apt(["remove", "-y", *packages])
        logs.append(out)
        if code != 0:
            _update_job(job_id, "failed", "".join(logs), finished=True)
            return
        if start_service and action == "install":
            item = _BY_ID.get(software) or {}
            service = (item.get("service") or "").replace("{version}", version or "")
            if service and shutil.which("systemctl"):
                res = run_command(["systemctl", "enable", "--now", service], timeout=120)
                logs.append(f"\n$ systemctl enable --now {service}\n{(res['stdout'] or '') + (res['stderr'] or '')}")
        _update_job(job_id, "success", "".join(logs), finished=True)
    except Exception as exc:  # 任务失败要落库，不能只抛线程异常
        logs.append(f"\nERROR: {exc}")
        _update_job(job_id, "failed", "".join(logs), finished=True)


def install(software: str, version: str | None = None, user: dict[str, Any] | None = None,
            start_service: bool = True, background: bool = True) -> dict[str, Any]:
    if not apt_available():
        raise CommandError("本机没有 apt-get（非 Debian/Ubuntu 或容器内精简环境），无法一键安装", 127)
    packages, ver = _packages_for(software, version)
    job_id = _new_job(software, ver, "install", packages, user)
    if background:
        threading.Thread(target=_run_job, args=(job_id, software, ver, "install", packages, start_service),
                         daemon=True).start()
        return {"job_id": job_id, "status": "running", "software": software, "version": ver, "packages": packages}
    _run_job(job_id, software, ver, "install", packages, start_service)
    return {"job_id": job_id, "status": "finished", "job": get_job(job_id)}


def uninstall(software: str, version: str | None = None, user: dict[str, Any] | None = None,
              background: bool = True) -> dict[str, Any]:
    if not apt_available():
        raise CommandError("本机没有 apt-get，无法卸载", 127)
    packages, ver = _packages_for(software, version)
    job_id = _new_job(software, ver, "uninstall", packages, user)
    if background:
        threading.Thread(target=_run_job, args=(job_id, software, ver, "uninstall", packages, False),
                         daemon=True).start()
        return {"job_id": job_id, "status": "running", "software": software, "version": ver}
    _run_job(job_id, software, ver, "uninstall", packages, False)
    return {"job_id": job_id, "status": "finished", "job": get_job(job_id)}
