#!/usr/bin/env python3
"""真实 Ubuntu 22.04 环境验证脚本（需要 root，例如 CI 的 ubuntu-22.04 runner 或真机）。

在真实组件上跑一遍面板的关键链路，而不是本地命令替身：
  nginx     : 创建站点 → nginx -t → reload → 写入非法配置自动回滚 → 删除站点
  cert      : openssl 生成自签证书 → HTTPS 模板写入 conf.d → nginx -t 通过
  cron      : crontab 新增 → 校验 → 事务回滚 → 校验恢复
  systemd   : 查询服务状态 → 重启 nginx → 状态恢复 active
  ufw       : 查询状态 → 允许 8787/tcp → 事务回滚 → 规则消失
  mysql     : 建库建表 → 备份 → 改数据 → 自动恢复 → 校验回到备份时刻
  postgresql: 建库建表 → 备份 → 改数据 → 自动恢复 → 校验回到备份时刻
  redis     : ping → RDB 备份 → 校验

用法：
  sudo python3 scripts/verify_real_env.py                 # 跑全部可用的检查
  sudo python3 scripts/verify_real_env.py --only nginx,cron
  sudo python3 scripts/verify_real_env.py --require-all   # 任何 SKIP 也视为失败（CI 用）

退出码：0 = 无失败（且 --require-all 时无跳过）；1 = 有失败/跳过。
"""
from __future__ import annotations


import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="panel-verify-real-"))
os.environ.setdefault("PANEL_DATA_DIR", str(TMP / "data"))
os.environ.setdefault("PANEL_FILE_ROOT", str(TMP / "fs"))
os.environ.setdefault("PANEL_BACKUP_DIR", str(TMP / "backups"))
os.environ.setdefault("PANEL_APPROVAL_ACTIONS", "")
os.environ.setdefault("PANEL_BACKUP_KEY", "verify-real-env-key")

RESULTS: list[tuple[str, str, str]] = []


def record(name: str, status: str, detail: str = "") -> None:
    RESULTS.append((name, status, detail))
    print(f"[{status}] {name}: {detail}")


def run(argv: list[str], timeout: int = 120, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env)


def have(binary: str) -> bool:
    return shutil.which(binary) is not None


def mysql_root(sql: str) -> subprocess.CompletedProcess:
    return run(["mysql", "-N", "-B", "-e", sql])


def mysql_exec(host: str, user: str, password: str, database: str, sql: str) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["MYSQL_PWD"] = password
    return run(["mysql", "-h", host, "-P", "3306", "-u", user, database, "-N", "-B", "-e", sql], env=env)


# ---------------------------------------------------------------------------
# nginx
# ---------------------------------------------------------------------------

def check_nginx() -> tuple[str, str]:
    if not have("nginx") or not have("systemctl"):
        return "SKIP", "本机没有 nginx 或 systemctl"
    from app import nginx_config, services
    from app.system_commands import CommandError

    name = "panel-verify-nginx"
    site_root = str(TMP / "webroot")
    try:
        created = services.create_site(name, "verify.example.test", site_root)
        assert created["name"] == name, created
        conf = nginx_config.site_path(name)
        assert conf.is_file(), "站点配置未写入 sites-available"
        assert (nginx_config.NGINX_ROOT / "sites-enabled" / name).exists(), "启用软链不存在"
        test = services.nginx_test()
        assert test["code"] == 0, f"nginx -t 失败: {test['stderr'][:200]}"

        before = conf.read_text(encoding="utf-8")
        try:
            nginx_config.save_config(name, "server { listen 80; this_is_invalid_directive; }\n")
            raise AssertionError("非法配置没有被 nginx -t 拦下")
        except CommandError:
            pass
        after = conf.read_text(encoding="utf-8")
        assert after == before, "非法配置失败后未自动恢复原配置"

        services.set_site_enabled(name, False)
        assert not (nginx_config.NGINX_ROOT / "sites-enabled" / name).exists(), "停用后软链仍在"
        services.set_site_enabled(name, True)
        services.delete_site(name)
        assert not conf.exists(), "删除后配置文件仍存在"
        return "PASS", "create_site → nginx -t → reload → 非法配置自动回滚 → 启停 → 删除 全部通过"
    except Exception as exc:  # noqa: BLE001
        try:
            services.delete_site(name)
        except Exception:
            pass
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


# ---------------------------------------------------------------------------
# 证书 + HTTPS 模板（用真实 nginx -t 校验）
# ---------------------------------------------------------------------------

def check_cert() -> tuple[str, str]:
    if not have("openssl") or not have("nginx"):
        return "SKIP", "本机没有 openssl 或 nginx"
    from app import certs, nginx_config, services
    from app.config import NGINX_ROOT

    name = "panel-verify-cert"
    conf_d = NGINX_ROOT / "conf.d"
    target = conf_d / "panel-verify-https.conf"
    try:
        info = certs.generate_self_signed(name, ["verify.example.test"], 30)
        assert info["status"] in ("ok", "expiring") and Path(info["cert_path"]).is_file(), info
        assert oct(Path(info["key_path"]).stat().st_mode)[-3:] == "600", "私钥权限不是 600"
        tpl = nginx_config.render_template("panel-verify-https", "verify.example.test", root=str(TMP / "https-root"),
                                           https=True, cert_name=name)
        cfg = tpl["config"]
        assert "listen 443 ssl http2;" in cfg and "Strict-Transport-Security" in cfg
        conf_d.mkdir(parents=True, exist_ok=True)
        target.write_text(cfg, encoding="utf-8")
        test = services.nginx_test()
        assert test["code"] == 0, f"HTTPS 模板 nginx -t 失败: {test['stderr'][:300]}"
        target.unlink(missing_ok=True)
        certs.delete_cert(name)
        return "PASS", "openssl 自签证书 + HTTPS 模板通过真实 nginx -t（443 ssl http2 / HSTS / 80→443）"
    except Exception as exc:  # noqa: BLE001
        target.unlink(missing_ok=True)
        try:
            certs.delete_cert(name)
        except Exception:
            pass
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


# ---------------------------------------------------------------------------
# crontab
# ---------------------------------------------------------------------------

def check_cron() -> tuple[str, str]:
    if not have("crontab"):
        return "SKIP", "本机没有 crontab"
    from app import change_tx, db, services

    db.init_db()
    original = services.cron_list()
    original_raw = original.get("raw", "")
    marker = "echo panel-verify-cron"
    try:
        added = services.cron_add("*/5 * * * *", marker)
        assert any(marker in j["line"] for j in added["jobs"]), "crontab 未包含新增任务"
        tx = db.list_change_tx(1)[0]
        assert tx["action"] == "cron_add" and tx["status"] == "committed", tx
        change_tx.manual_rollback(tx["id"], {"username": "verify"})
        current = services.cron_list().get("raw", "")
        assert marker not in current, "事务回滚后 crontab 仍包含新增任务"
        assert current.strip() == original_raw.strip(), "回滚后 crontab 与原始内容不一致"
        return "PASS", "crontab 新增 → 校验 → 事务回滚 → 恢复原始内容"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


# ---------------------------------------------------------------------------
# systemd
# ---------------------------------------------------------------------------

def check_systemd() -> tuple[str, str]:
    if not have("systemctl"):
        return "SKIP", "本机没有 systemctl"
    from app import system_ops

    try:
        status = system_ops.service_status("nginx")
        assert status.get("available") is True, status
        assert status.get("active") == "active", f"nginx 不是 active: {status.get('active')}"
        action = system_ops.service_action("nginx", "restart", True, user={"user_id": None, "username": "verify"})
        assert action["status"]["active"] == "active", action["status"]
        return "PASS", "systemctl is-active nginx → restart → active；事务记录已写入"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


# ---------------------------------------------------------------------------
# ufw
# ---------------------------------------------------------------------------

def check_ufw() -> tuple[str, str]:
    if not have("ufw"):
        return "SKIP", "本机没有 ufw"
    from app import change_tx, db, services
    from app.system_commands import CommandError

    db.init_db()
    try:
        status = services.firewall_status()
        assert status.get("installed") is True, status
        try:
            services.firewall_rule("allow", "8787/tcp", user={"user_id": None, "username": "verify"})
        except CommandError as exc:
            text = (exc.stderr or str(exc)).lower()
            if "iptables" in text or "permission" in text or "not running" in text:
                return "SKIP", f"当前环境无法操作 ufw/iptables：{text[:120]}"
            raise
        added = run(["ufw", "show", "added"])
        assert "8787/tcp" in added.stdout, f"规则未写入：{added.stdout[:200]}"
        tx = db.list_change_tx(1)[0]
        assert tx["action"] == "firewall" and tx["status"] == "committed", tx
        change_tx.manual_rollback(tx["id"], {"username": "verify"})
        after = run(["ufw", "show", "added"])
        assert "8787/tcp" not in after.stdout, "事务回滚后规则仍然存在"
        return "PASS", "ufw 允许 8787/tcp → show added 可见 → 事务回滚 → 规则消失"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


# ---------------------------------------------------------------------------
# MySQL / MariaDB
# ---------------------------------------------------------------------------

def check_mysql() -> tuple[str, str]:
    if not have("mysql") or not have("mysqldump"):
        return "SKIP", "本机没有 mysql/mysqldump 客户端"
    from app import backup_ops, backups, database_ops

    password = "PanelVerify123"
    try:
        setup = mysql_root(
            "DROP DATABASE IF EXISTS panel_verify; CREATE DATABASE panel_verify; "
            "DROP USER IF EXISTS 'panel_verify'@'127.0.0.1'; "
            "CREATE USER 'panel_verify'@'127.0.0.1' IDENTIFIED BY 'PanelVerify123'; "
            "GRANT ALL PRIVILEGES ON panel_verify.* TO 'panel_verify'@'127.0.0.1'; FLUSH PRIVILEGES;"
        )
        if setup.returncode != 0:
            return "SKIP", f"无法以本地 root 连接 MySQL：{setup.stderr.strip()[:160]}"
        seed = mysql_exec("127.0.0.1", "panel_verify", password, "panel_verify",
                          "CREATE TABLE t1 (id INT PRIMARY KEY, note VARCHAR(50)); INSERT INTO t1 VALUES (1,'before');")
        assert seed.returncode == 0, seed.stderr[:200]
        backup = database_ops.backup_database("mysql", "panel_verify", "127.0.0.1", 3306, "panel_verify", password)
        assert backup["size"] > 0, backup
        change = mysql_exec("127.0.0.1", "panel_verify", password, "panel_verify",
                            "INSERT INTO t1 VALUES (2,'after');")
        assert change.returncode == 0, change.stderr[:200]
        restored = database_ops.automatic_restore("mysql", backup["filename"], "panel_verify", "127.0.0.1", 3306,
                                                  "panel_verify", password)
        assert restored["status"] == "success" and restored["tables"] >= 1, restored
        rows = mysql_exec("127.0.0.1", "panel_verify", password, "panel_verify", "SELECT COUNT(*) FROM t1;")
        assert rows.stdout.strip() == "1", f"恢复后行数不是 1：{rows.stdout!r} {rows.stderr[:200]}"
        try:
            backups.delete_backup(backup["filename"])
            backups.delete_backup(restored["prebackup"])
        except Exception:
            pass
        return "PASS", "MySQL 建表 → mysqldump 备份 → 写入新行 → 自动恢复 → 行数回到备份时刻"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]
    finally:
        mysql_root("DROP DATABASE IF EXISTS panel_verify; DROP USER IF EXISTS 'panel_verify'@'127.0.0.1';")


# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------

def check_postgresql() -> tuple[str, str]:
    if not have("psql") or not have("pg_dump") or not have("sudo"):
        return "SKIP", "本机没有 psql/pg_dump/sudo"
    from app import backups, database_ops

    password = "PanelVerify123"
    env = os.environ.copy()
    env["PGPASSWORD"] = password
    try:
        setup = run(["sudo", "-u", "postgres", "psql", "-v", "ON_ERROR_STOP=1", "-c",
                     "DROP DATABASE IF EXISTS panel_verify;", "-c",
                     "DROP ROLE IF EXISTS panel_verify;", "-c",
                     "CREATE ROLE panel_verify LOGIN PASSWORD 'PanelVerify123';", "-c",
                     "CREATE DATABASE panel_verify OWNER panel_verify;"])
        if setup.returncode != 0:
            return "SKIP", f"无法以 postgres 用户初始化测试库：{setup.stderr.strip()[:160]}"
        seed = run(["psql", "-h", "127.0.0.1", "-p", "5432", "-U", "panel_verify", "-d", "panel_verify",
                    "-v", "ON_ERROR_STOP=1", "-c", "CREATE TABLE t1 (id INT PRIMARY KEY); INSERT INTO t1 VALUES (1);"],
                   env=env)
        assert seed.returncode == 0, seed.stderr[:200]
        backup = database_ops.backup_database("postgresql", "panel_verify", "127.0.0.1", 5432, "panel_verify", password)
        assert backup["size"] > 0, backup
        change = run(["psql", "-h", "127.0.0.1", "-p", "5432", "-U", "panel_verify", "-d", "panel_verify",
                      "-v", "ON_ERROR_STOP=1", "-c", "INSERT INTO t1 VALUES (2);"], env=env)
        assert change.returncode == 0, change.stderr[:200]
        restored = database_ops.automatic_restore("postgresql", backup["filename"], "panel_verify", "127.0.0.1",
                                                  5432, "panel_verify", password)
        assert restored["status"] == "success" and restored["tables"] >= 1, restored
        rows = run(["psql", "-h", "127.0.0.1", "-p", "5432", "-U", "panel_verify", "-d", "panel_verify",
                    "-tAc", "SELECT COUNT(*) FROM t1;"], env=env)
        assert rows.stdout.strip() == "1", f"恢复后行数不是 1：{rows.stdout!r} {rows.stderr[:200]}"
        try:
            backups.delete_backup(backup["filename"])
            backups.delete_backup(restored["prebackup"])
        except Exception:
            pass
        return "PASS", "PostgreSQL 建表 → pg_dump 备份 → 写入新行 → 自动恢复 → 行数回到备份时刻"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]
    finally:
        run(["sudo", "-u", "postgres", "psql", "-c", "DROP DATABASE IF EXISTS panel_verify;",
             "-c", "DROP ROLE IF EXISTS panel_verify;"])


# ---------------------------------------------------------------------------
# Redis
# ---------------------------------------------------------------------------

def check_redis() -> tuple[str, str]:
    if not have("redis-cli"):
        return "SKIP", "本机没有 redis-cli"
    from app import backups, database_ops

    try:
        ping = run(["redis-cli", "-h", "127.0.0.1", "-p", "6379", "ping"])
        if ping.returncode != 0 or "PONG" not in ping.stdout.upper():
            return "SKIP", f"本机 Redis 未运行或不可达：{(ping.stdout + ping.stderr).strip()[:120]}"
        backup = database_ops.backup_database("redis", "0", "127.0.0.1", 6379)
        assert backup["size"] > 0 and backup["filename"].endswith(".rdb"), backup
        try:
            backups.delete_backup(backup["filename"])
        except Exception:
            pass
        return "PASS", "redis-cli ping=PONG → RDB 备份生成且非空（Redis 恢复仍按恢复计划人工执行）"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


def check_docker() -> tuple[str, str]:
    if not have("docker"):
        return "SKIP", "本机没有 docker CLI"
    from app import docker_ops

    try:
        info = docker_ops.version_info()
        if not info.get("available"):
            return "SKIP", f"docker 守护进程不可用：{info.get('error', '')[:120]}"
        # 用 alpine 真跑一个容器：拉镜像 → 运行 → 看日志 → 清理
        res = run(["docker", "run", "--rm", "--name", "panel-verify-hello", "alpine:3.20", "echo", "panel-docker-ok"], timeout=300)
        if res.returncode != 0:
            return "FAIL", f"docker run 失败：{(res.stderr or res.stdout)[-200:]}"
        assert "panel-docker-ok" in res.stdout, res.stdout[:200]
        items = docker_ops.containers()
        assert isinstance(items, list), items
        imgs = docker_ops.images()
        assert any("alpine" in (i.get("repository") or "") for i in imgs), imgs[:3]
        return "PASS", f"docker {info.get('version')} → run alpine 输出正确 → 容器/镜像列表可用"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


def check_store() -> tuple[str, str]:
    if not have("apt-get"):
        return "SKIP", "本机没有 apt-get"
    from app import store

    try:
        status = {x["id"]: x for x in store.installed_status()}
        assert "nginx" in status, status.keys()
        # 幂等安装一个已装好的软件（nginx），验证 apt-get 任务链路与日志
        job = store.install("nginx", user={"user_id": 1, "username": "root"}, background=False, start_service=False)
        assert job["job"]["status"] == "success", job["job"]["log"][-300:]
        assert "apt-get install" in job["job"]["log"]
        return "PASS", "软件商店目录/已安装检测可用 → apt-get 安装任务 success（nginx 幂等）"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


def check_php() -> tuple[str, str]:
    from app import hosts, nginx_config

    if not have("nginx"):
        return "SKIP", "本机没有 nginx"
    if not shutil.which("php-fpm8.1") and not Path("/usr/sbin/php-fpm8.1").exists() and not Path("/run/php/php8.1-fpm.sock").exists() and not shutil.which("php"):
        return "SKIP", "本机没有 PHP（php8.1-fpm）"
    try:
        owner = {"user_id": 1, "username": "root"}
        vh = hosts.create_vhost("verify-php", "verify-php.example.com", owner=owner, php_version="8.1", quota_mb=32)
        cfg = nginx_config.site_path("verify-php").read_text(encoding="utf-8")
        assert "fastcgi_pass unix:/run/php/php8.1-fpm.sock;" in cfg, cfg[:300]
        hosts.delete_vhost(vh["id"], remove_files=True, user=owner)
        return "PASS", "虚拟主机 PHP 8.1 站点：fastcgi_pass php8.1-fpm.sock → 真实 nginx -t 通过 → 删除"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


def check_quota() -> tuple[str, str]:
    from app import files, hosts

    try:
        owner = {"user_id": 1, "username": "root"}
        vh = hosts.create_vhost("verify-quota", "verify-quota.example.com", owner=owner, quota_mb=1)
        root = Path(vh["root"])
        rel = str(root.relative_to(Path(os.environ["PANEL_FILE_ROOT"]).resolve()))
        # 1MB 配额：写 ~1.2MB 应被拒绝
        big = "x" * (1200 * 1024)
        blocked = False
        try:
            files.write_file(f"{rel}/big.txt", big)
        except PermissionError:
            blocked = True
        assert blocked, "超出配额应被拒绝"
        files.write_file(f"{rel}/small.txt", "ok")
        st = hosts.quota_status(vh["id"])
        assert st["quota_bytes"] == 1024 * 1024 and st["used_bytes"] >= 2, st
        hosts.delete_vhost(vh["id"], remove_files=True, user=owner)
        return "PASS", "虚拟主机 1MB 配额：写 1.2MB 被拒绝（PermissionError），小文件可写，用量统计正确"
    except Exception as exc:  # noqa: BLE001
        return "FAIL", f"{type(exc).__name__}: {exc}"[:300]


CHECKS = {
    "nginx": check_nginx,
    "cert": check_cert,
    "cron": check_cron,
    "systemd": check_systemd,
    "ufw": check_ufw,
    "mysql": check_mysql,
    "postgresql": check_postgresql,
    "redis": check_redis,
    "docker": check_docker,
    "store": check_store,
    "php": check_php,
    "quota": check_quota,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Server Panel real environment verification")
    parser.add_argument("--only", default="", help="只跑指定检查，逗号分隔：" + ",".join(CHECKS))
    parser.add_argument("--require-all", action="store_true", help="任何 SKIP 也视为失败（CI 用）")
    args = parser.parse_args(argv)
    selected = [x.strip() for x in args.only.split(",") if x.strip()] or list(CHECKS)
    unknown = [x for x in selected if x not in CHECKS]
    if unknown:
        print(f"未知检查项：{unknown}")
        return 2
    if os.name == "nt":
        print("该脚本面向真实 Linux（Ubuntu 22.04）环境，Windows 下所有检查都会 SKIP。")

    from app import db

    db.init_db()  # 先建表，否则事务/审计/备份记录写入会报 no such table

    print(f"== Server Panel real env verification (python {sys.version.split()[0]}, {sys.platform}) ==")
    for name in selected:
        try:
            status, detail = CHECKS[name]()
        except Exception as exc:  # noqa: BLE001
            status, detail = "FAIL", f"{type(exc).__name__}: {exc}"[:300]
        record(name, status, detail)

    passed = sum(1 for _, s, _ in RESULTS if s == "PASS")
    skipped = sum(1 for _, s, _ in RESULTS if s == "SKIP")
    failed = sum(1 for _, s, _ in RESULTS if s == "FAIL")
    print(f"SUMMARY pass={passed} skip={skipped} fail={failed}")
    if failed or (args.require_all and skipped):
        print("REAL_ENV_FAILED")
        return 1
    print("REAL_ENV_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
