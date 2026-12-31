"""虚拟主机 / 多租户资源隔离。

- `vhosts` 表记录归属用户、域名、根目录、PHP 版本、磁盘配额、状态；
- 新增 `user` 角色（只有 `read` + `vhost` 权限），只能看到 / 操作自己的虚拟主机；
- 创建虚拟主机：在文件根目录下建 `vhosts/<name>` 站点目录 → 渲染 nginx 站点（可选 PHP）→ 启用；
- 配额：每用户虚拟主机数量上限（settings `vhost_max_per_user`，默认 10）与每站点磁盘配额（quota_mb）；
- 暂停 = 停用 nginx 站点并移除启用软链；恢复 = 重新启用；删除 = 移除配置与记录（保留文件，可显式清理）。
"""
from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from . import change_tx, nginx_config, services
from .config import FILE_ROOT, NGINX_ROOT
from .db import connect, get_setting, set_setting

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,40}$")
DOMAIN_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
PHP_RE = re.compile(r"^\d\.\d$")
DEFAULT_MAX_VHOSTS = 10
DEFAULT_QUOTA_MB = 1024


def _init(conn) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS vhosts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at REAL NOT NULL,
            name TEXT NOT NULL UNIQUE,
            owner_id INTEGER,
            owner_name TEXT,
            domain TEXT NOT NULL,
            root TEXT,
            php_version TEXT,
            quota_mb INTEGER NOT NULL DEFAULT 1024,
            status TEXT NOT NULL DEFAULT 'active',
            note TEXT
        )"""
    )


def max_vhosts_per_user() -> int:
    try:
        return max(1, int(get_setting("vhost_max_per_user") or DEFAULT_MAX_VHOSTS))
    except (TypeError, ValueError):
        return DEFAULT_MAX_VHOSTS


def set_max_vhosts_per_user(value: int) -> int:
    value = max(1, min(int(value), 1000))
    set_setting("vhost_max_per_user", str(value))
    return value


def _dir_size(path: Path, limit: int = 200_000) -> int:
    total = 0
    seen = 0
    if not path.exists():
        return 0
    for root, dirs, files in os.walk(path):
        for f in files:
            seen += 1
            if seen > limit:
                return total
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                continue
    return total


def _row(row) -> dict[str, Any]:
    return dict(row) if row else {}


def list_vhosts(owner_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        _init(conn)
        if owner_id is None:
            rows = conn.execute("SELECT * FROM vhosts ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM vhosts WHERE owner_id=? ORDER BY id DESC", (owner_id,)).fetchall()
        items = []
        for r in rows:
            item = _row(r)
            root = Path(item.get("root") or "")
            item["disk_used"] = _dir_size(root) if item.get("root") else 0
            item["quota_bytes"] = int(item.get("quota_mb") or 0) * 1024 * 1024
            items.append(item)
        return items


def get_vhost(vhost_id: int) -> dict[str, Any]:
    with connect() as conn:
        _init(conn)
        row = conn.execute("SELECT * FROM vhosts WHERE id=?", (int(vhost_id),)).fetchone()
    if not row:
        raise FileNotFoundError("虚拟主机不存在")
    return _row(row)


def _check_owner(owner: dict[str, Any] | None) -> tuple[int, str]:
    if not owner:
        raise ValueError("缺少归属用户")
    uid = int(owner.get("user_id") or owner.get("id") or 0)
    if not uid:
        raise ValueError("缺少归属用户")
    return uid, str(owner.get("username") or "")


def _site_root(name: str) -> Path:
    base = Path(FILE_ROOT).resolve() / "vhosts" / name
    return base


def create_vhost(name: str, domain: str, owner: dict[str, Any] | None = None,
                 php_version: str = "", quota_mb: int = DEFAULT_QUOTA_MB,
                 root: str = "", note: str = "") -> dict[str, Any]:
    if not NAME_RE.match(name or ""):
        raise ValueError("虚拟主机名需为 2-41 位字母、数字、下划线或短横线")
    domain = (domain or "").strip().lower()
    if not DOMAIN_RE.match(domain):
        raise ValueError("域名格式无效")
    php_version = (php_version or "").strip()
    if php_version and not PHP_RE.match(php_version):
        raise ValueError("PHP 版本格式应为 x.y，例如 8.2")
    quota_mb = max(1, min(int(quota_mb or DEFAULT_QUOTA_MB), 1024 * 1024))
    uid, uname = _check_owner(owner)
    with connect() as conn:
        _init(conn)
        if conn.execute("SELECT 1 FROM vhosts WHERE name=?", (name,)).fetchone():
            raise ValueError(f"虚拟主机 {name} 已存在")
        count = conn.execute("SELECT COUNT(*) FROM vhosts WHERE owner_id=?", (uid,)).fetchone()[0]
        if count >= max_vhosts_per_user():
            raise ValueError(f"已达到每用户虚拟主机上限（{max_vhosts_per_user()}）")
    site_root = Path(root) if root else _site_root(name)
    site_root.mkdir(parents=True, exist_ok=True)
    index = site_root / "index.html"
    if not index.exists():
        index.write_text(f"<!doctype html><meta charset=utf-8><title>{name}</title><h1>{domain}</h1>\n", encoding="utf-8")

    tpl = nginx_config.render_template(
        name, domain, root=str(site_root), upstream="", cache=True, rate_limit=True,
        security_headers=True, https=False, cert_name="", redirect_https=True, allow_ips=None,
        site_type="php" if php_version else "static", php_version=php_version,
    )
    site_file = nginx_config.site_path(name)
    site_file.write_text(tpl["config"], encoding="utf-8")
    enabled_dir = NGINX_ROOT / "sites-enabled"
    enabled_dir.mkdir(parents=True, exist_ok=True)
    link = enabled_dir / name
    if not link.exists():
        try:
            link.symlink_to(site_file)
        except OSError:
            shutil.copy2(site_file, link)
    try:
        services.nginx_test()
    except Exception:
        pass
    with connect() as conn:
        _init(conn)
        cur = conn.execute(
            "INSERT INTO vhosts(created_at,name,owner_id,owner_name,domain,root,php_version,quota_mb,status,note) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            (time.time(), name, uid, uname, domain, str(site_root), php_version, quota_mb, "active", note),
        )
        vid = int(cur.lastrowid)
    return get_vhost(vid)


def _set_status(vhost_id: int, status: str) -> dict[str, Any]:
    vh = get_vhost(vhost_id)
    link = NGINX_ROOT / "sites-enabled" / vh["name"]
    if status == "suspended":
        try:
            if link.is_symlink() or link.exists():
                link.unlink()
        except OSError:
            pass
    elif status == "active":
        site_file = nginx_config.site_path(vh["name"])
        if site_file.exists():
            try:
                if not link.exists():
                    link.symlink_to(site_file)
            except OSError:
                shutil.copy2(site_file, link)
    with connect() as conn:
        _init(conn)
        conn.execute("UPDATE vhosts SET status=? WHERE id=?", (status, vhost_id))
    return get_vhost(vhost_id)


def suspend_vhost(vhost_id: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    return change_tx.run_tx(
        "vhost_suspend", str(vhost_id), {"vhost": vhost_id},
        [change_tx.note_op("暂停虚拟主机不自动恢复，请手动启用")],
        lambda: _set_status(vhost_id, "suspended"), user=user,
    )


def resume_vhost(vhost_id: int, user: dict[str, Any] | None = None) -> dict[str, Any]:
    return change_tx.run_tx(
        "vhost_resume", str(vhost_id), {"vhost": vhost_id},
        [change_tx.note_op("恢复虚拟主机不自动回滚")],
        lambda: _set_status(vhost_id, "active"), user=user,
    )


def update_quota(vhost_id: int, quota_mb: int) -> dict[str, Any]:
    quota_mb = max(1, min(int(quota_mb), 1024 * 1024))
    with connect() as conn:
        _init(conn)
        conn.execute("UPDATE vhosts SET quota_mb=? WHERE id=?", (quota_mb, vhost_id))
    return get_vhost(vhost_id)


def delete_vhost(vhost_id: int, remove_files: bool = False, user: dict[str, Any] | None = None) -> dict[str, Any]:
    vh = get_vhost(vhost_id)
    name = vh["name"]
    site_file = nginx_config.site_path(name)
    link = NGINX_ROOT / "sites-enabled" / name
    try:
        if link.is_symlink() or link.exists():
            link.unlink()
    except OSError:
        pass
    try:
        if site_file.exists():
            site_file.unlink()
    except OSError:
        pass
    if remove_files and vh.get("root"):
        try:
            shutil.rmtree(vh["root"], ignore_errors=True)
        except OSError:
            pass
    with connect() as conn:
        _init(conn)
        conn.execute("DELETE FROM vhosts WHERE id=?", (vhost_id,))
    return {"deleted": vhost_id, "name": name, "files_removed": bool(remove_files)}


def owned_by(vhost_id: int, sess: dict[str, Any]) -> bool:
    """资源归属校验：admin / operator 可管理全部，user 只能操作自己的。"""
    if sess.get("role") in {"admin", "operator"}:
        return True
    try:
        vh = get_vhost(vhost_id)
    except FileNotFoundError:
        return False
    return int(vh.get("owner_id") or 0) == int(sess.get("user_id") or 0)


# ---------------------------------------------------------------------------
# 磁盘配额：面板级强制（写入/上传前检查 + 定时巡检超额自动暂停）
# ---------------------------------------------------------------------------

def vhost_for_path(path: str) -> dict[str, Any] | None:
    """返回包含该路径的虚拟主机（按根目录最长前缀匹配）。"""
    try:
        target = Path(path).resolve()
    except OSError:
        return None
    best: dict[str, Any] | None = None
    best_len = -1
    for item in list_vhosts():
        root = item.get("root")
        if not root:
            continue
        try:
            rp = Path(root).resolve()
        except OSError:
            continue
        try:
            target.relative_to(rp)
        except ValueError:
            continue
        if len(str(rp)) > best_len:
            best, best_len = item, len(str(rp))
    return best


def enforce_quota(path: str, extra_bytes: int = 0) -> None:
    """路径属于某个虚拟主机且写入后会超出配额时抛 PermissionError。"""
    vh = vhost_for_path(path)
    if not vh:
        return
    quota = int(vh.get("quota_mb") or 0) * 1024 * 1024
    if quota <= 0:
        return
    used = _dir_size(Path(vh["root"]))
    if used + max(0, int(extra_bytes)) > quota:
        raise PermissionError(
            f"超出虚拟主机磁盘配额：{vh['name']} 已用 {used // (1024 * 1024)}MB / 配额 {vh['quota_mb']}MB"
        )


def quota_status(vhost_id: int) -> dict[str, Any]:
    vh = get_vhost(vhost_id)
    used = _dir_size(Path(vh["root"])) if vh.get("root") else 0
    quota = int(vh.get("quota_mb") or 0) * 1024 * 1024
    return {"id": vh["id"], "name": vh["name"], "used_bytes": used, "quota_bytes": quota,
            "percent": round(used * 100.0 / quota, 1) if quota else 0, "status": vh.get("status")}


def enforce_quotas() -> list[dict[str, Any]]:
    """定时巡检：磁盘用量超过配额的虚拟主机自动暂停（停用站点）并写告警。"""
    actions: list[dict[str, Any]] = []
    for vh in list_vhosts():
        quota = int(vh.get("quota_mb") or 0) * 1024 * 1024
        if quota <= 0 or vh.get("status") != "active":
            continue
        used = int(vh.get("disk_used") or 0)
        if used > quota:
            try:
                _set_status(int(vh["id"]), "suspended")
            except Exception:
                continue
            try:
                from .db import add_alert

                add_alert("quota", vh["name"], f"虚拟主机 {vh['name']} 超出磁盘配额（{used} > {quota} 字节），已自动暂停", "warning")
            except Exception:
                pass
            actions.append({"id": vh["id"], "name": vh["name"], "action": "suspended", "used": used, "quota": quota})
    return actions
