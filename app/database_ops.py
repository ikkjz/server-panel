from __future__ import annotations

import gzip
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from . import change_tx
from .backups import add_backup_record, backup_file_path
from .config import BACKUP_DIR
from .system_commands import CommandError, resolve_argv, run_command

DB_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
HOST_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,253}$")
USER_RE = re.compile(r"^[A-Za-z0-9_@.-]{1,64}$")


def _which(name: str) -> bool:
    return shutil.which(name) is not None


def _ping(command: list[str], timeout: int = 8) -> dict[str, Any]:
    try:
        result = run_command(command, timeout=timeout)
        raw = (result["stdout"] + result["stderr"]).strip()
        return {"available": True, "code": result["code"], "raw": raw[-2000:], "healthy": result["code"] == 0}
    except CommandError as exc:
        return {"available": True, "code": exc.code, "raw": (exc.stderr or str(exc))[-2000:], "healthy": False}


def database_status() -> dict[str, Any]:
    return {
        "mysql": {
            "installed": _which("mysqladmin"),
            "backup_tool": _which("mysqldump"),
            "status": _ping(["mysqladmin", "ping"]) if _which("mysqladmin") else None,
        },
        "postgresql": {
            "installed": _which("pg_isready"),
            "backup_tool": _which("pg_dump"),
            "status": _ping(["pg_isready"]) if _which("pg_isready") else None,
        },
        "redis": {
            "installed": _which("redis-cli"),
            "backup_tool": _which("redis-cli"),
            "status": _ping(["redis-cli", "ping"]) if _which("redis-cli") else None,
        },
        "note": "未填写凭据时只做本机客户端/连通性探测；不保存数据库密码。真实备份需数据库服务端允许面板进程访问。",
    }


def _dedupe_backup_filename(filename: str) -> str:
    """同一秒内重复备份时追加毫秒后缀，避免 backups.filename 唯一约束冲突。"""
    p = Path(filename)
    suffixes = "".join(p.suffixes)
    stem = filename[: len(filename) - len(suffixes)] if suffixes else filename
    return f"{stem}-{int(time.time() * 1000) % 1_000_000}{suffixes}"


def _validate_connection(database: str, host: str, port: int, user: str) -> None:
    if not DB_NAME_RE.match(database or ""):
        raise ValueError("数据库名只能包含字母、数字、下划线、点和短横线")
    if host and not HOST_RE.match(host):
        raise ValueError("主机名格式无效")
    if not (1 <= int(port or 0) <= 65535):
        raise ValueError("端口范围无效")
    if user and not USER_RE.match(user):
        raise ValueError("用户名格式无效")


def _run_to_file(argv: list[str], target: Path, env: dict[str, str], timeout: int = 300) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as out:
        try:
            proc = subprocess.run(resolve_argv(argv), stdout=out, stderr=subprocess.PIPE, env=env, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            target.unlink(missing_ok=True)
            raise CommandError(f"数据库备份超时（{timeout}s）", 124, "", "timeout") from exc
        except OSError as exc:
            target.unlink(missing_ok=True)
            raise CommandError(str(exc), 127) from exc
    if proc.returncode != 0:
        target.unlink(missing_ok=True)
        stderr = (proc.stderr or b"").decode("utf-8", errors="replace")[-2000:]
        raise CommandError(stderr or "数据库备份命令失败", proc.returncode)


def backup_database(kind: str, database: str, host: str = "127.0.0.1", port: int = 0,
                    user: str = "", password: str = "", actor: dict[str, Any] | None = None) -> dict[str, Any]:
    """对外入口：在事务记录中执行基础备份（失败自动清理半成品文件）。"""
    return change_tx.run_tx(
        "database_backup", f"{kind}:{database}", {"host": host, "port": int(port or 0)},
        [], lambda: _backup_database_impl(kind, database, host, port, user, password), user=actor,
    )


def _backup_database_impl(kind: str, database: str, host: str = "127.0.0.1", port: int = 0,
                          user: str = "", password: str = "") -> dict[str, Any]:
    kind = (kind or "").lower()
    if kind not in {"mysql", "postgresql", "redis"}:
        raise ValueError("仅支持 mysql、postgresql、redis 基础备份")
    port = int(port or 0)
    if kind == "mysql" and port == 0:
        port = 3306
    elif kind == "postgresql" and port == 0:
        port = 5432
    elif kind == "redis" and port == 0:
        port = 6379
    _validate_connection(database, host, port, user)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    env = os.environ.copy()
    if kind == "mysql":
        if not _which("mysqldump"):
            raise CommandError("本机未安装 mysqldump", 127)
        filename = f"mysql-{database}-{stamp}.sql.gz"
        if (BACKUP_DIR / filename).exists():
            filename = _dedupe_backup_filename(filename)
        target = BACKUP_DIR / filename
        argv = ["mysqldump", "-h", host, "-P", str(port), "-u", user or "root",
                "--single-transaction", "--quick", "--routines", "--events", database]
        if password:
            env["MYSQL_PWD"] = password
        # mysqldump 输出为 SQL 文本；用 Python gzip 流式压缩，避免大文件占满内存，
        # 也不再依赖外部 gzip 命令（子进程管道在 POSIX Python 3.12 上会因 stdin 已关闭而报 flush of closed file）。
        pipe = subprocess.Popen(resolve_argv(argv), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env)
        try:
            with target.open("wb") as out, gzip.GzipFile(fileobj=out, mode="wb", compresslevel=6) as gz:
                deadline = time.monotonic() + 300
                while True:
                    chunk = pipe.stdout.read(1 << 20)
                    if not chunk:
                        break
                    gz.write(chunk)
                    if time.monotonic() > deadline:
                        raise subprocess.TimeoutExpired(argv, 300)
        except subprocess.TimeoutExpired as exc:
            pipe.kill()
            pipe.wait(timeout=10)
            target.unlink(missing_ok=True)
            raise CommandError("MySQL 备份超时（300s）", 124) from exc
        finally:
            try:
                pipe.stdout.close()
            except Exception:
                pass
        err = pipe.stderr.read() if pipe.stderr else b""
        pipe.stderr.close() if pipe.stderr else None
        code = pipe.wait(timeout=60)
        if code != 0:
            target.unlink(missing_ok=True)
            stderr = (err or b"").decode("utf-8", errors="replace")[-2000:] or "MySQL 备份失败"
            raise CommandError(stderr, code)
    elif kind == "postgresql":
        if not _which("pg_dump"):
            raise CommandError("本机未安装 pg_dump", 127)
        port = port or 5432
        filename = f"postgres-{database}-{stamp}.sql"
        if (BACKUP_DIR / filename).exists():
            filename = _dedupe_backup_filename(filename)
        target = BACKUP_DIR / filename
        argv = ["pg_dump", "-h", host, "-p", str(port), "-U", user or "postgres",
                "--format=plain", "--no-owner", database]
        if password:
            env["PGPASSWORD"] = password
        _run_to_file(argv, target, env)
    else:
        if not _which("redis-cli"):
            raise CommandError("本机未安装 redis-cli", 127)
        port = port or 6379
        filename = f"redis-{database}-{stamp}.rdb"
        if (BACKUP_DIR / filename).exists():
            filename = _dedupe_backup_filename(filename)
        target = BACKUP_DIR / filename
        argv = ["redis-cli", "-h", host, "-p", str(port), "-n", database, "--rdb", str(target)]
        if password:
            env["REDISCLI_AUTH"] = password
        _run_to_file(argv, target, env)

    size = target.stat().st_size
    if size <= 0:
        target.unlink(missing_ok=True)
        raise CommandError("备份文件为空", 1)
    add_backup_record(filename, kind, size, f"{host}:{port}/{database}",
                      "数据库基础备份；密码仅通过子进程环境变量传递，不写入面板数据库")
    return {"filename": filename, "kind": kind, "size": size, "path": str(target),
            "note": "未做加密、异地存储、增量备份或恢复演练；MySQL/PostgreSQL 恢复需另行使用对应客户端。"}


def test_connection(kind: str, host: str = "127.0.0.1", port: int = 0,
                    user: str = "", password: str = "", database: str = "") -> dict[str, Any]:
    kind = (kind or "").lower()
    if kind not in {"mysql", "postgresql", "redis"}:
        raise ValueError("仅支持 mysql、postgresql、redis 连接测试")
    port = int(port or 0)
    if kind == "mysql" and port == 0:
        port = 3306
    elif kind == "postgresql" and port == 0:
        port = 5432
    elif kind == "redis" and port == 0:
        port = 6379
    _validate_connection(database or "test", host, port, user)
    env = os.environ.copy()
    if kind == "mysql":
        if not _which("mysqladmin"):
            return {"ok": False, "available": False, "message": "本机未安装 mysqladmin"}
        if password:
            env["MYSQL_PWD"] = password
        result = run_command(["mysqladmin", "-h", host, "-P", str(port), "-u", user or "root", "ping"],
                             timeout=8, env=env)
    elif kind == "postgresql":
        if not _which("pg_isready"):
            return {"ok": False, "available": False, "message": "本机未安装 pg_isready"}
        if password:
            env["PGPASSWORD"] = password
        result = run_command(["pg_isready", "-h", host, "-p", str(port), "-U", user or "postgres"],
                             timeout=8, env=env)
    else:
        if not _which("redis-cli"):
            return {"ok": False, "available": False, "message": "本机未安装 redis-cli"}
        if password:
            env["REDISCLI_AUTH"] = password
        result = run_command(["redis-cli", "-h", host, "-p", str(port), "ping"], timeout=8, env=env)
    output = (result["stdout"] + result["stderr"]).strip()
    return {
        "ok": result["code"] == 0, "available": True, "code": result["code"],
        "message": output[-1000:] or ("连接命令退出码 " + str(result["code"])),
        "note": "仅做客户端连通性/认证探测；不保存密码，不执行数据库写操作。",
    }


def restore_plan(kind: str, filename: str, database: str = "", host: str = "127.0.0.1",
                 port: int = 0, user: str = "") -> dict[str, Any]:
    kind = (kind or "").lower()
    if kind not in {"mysql", "postgresql", "redis"}:
        raise ValueError("仅支持 mysql、postgresql、redis 恢复计划；SQLite 请使用专用恢复向导")
    path = backup_file_path(filename)
    if path.stat().st_size <= 0:
        raise ValueError("备份文件为空")
    prebackup_path = str(path) + (".before.sql.gz" if kind == "mysql" else ".before.sql" if kind == "postgresql" else ".before.rdb")
    if kind == "mysql":
        port = port or 3306
        db = database or "TARGET_DATABASE"
        command = (
            f"MYSQL_PWD='$MYSQL_PASSWORD' mysql -h {host} -P {port} -u {user or 'root'} "
            f"'{db}' < '{path}'"
        )
        prebackup = (
            f"MYSQL_PWD='$MYSQL_PASSWORD' mysqldump -h {host} -P {port} -u {user or 'root'} "
            f"--single-transaction --quick --routines --events '{db}' | gzip -6 > '{prebackup_path}'"
        )
        verify = (
            f"MYSQL_PWD='$MYSQL_PASSWORD' mysql -h {host} -P {port} -u {user or 'root'} '{db}' -e "
            f"\"SELECT COUNT(*) AS tables FROM information_schema.tables WHERE table_schema='{db}'; "
            f"SELECT table_name, table_rows FROM information_schema.tables WHERE table_schema='{db}' ORDER BY table_name;\""
        )
        rollback = (
            f"# 仅在恢复后校验失败且需要回滚时执行；先确认 {prebackup_path} 存在且非空。\n"
            f"gunzip -c '{prebackup_path}' | MYSQL_PWD='$MYSQL_PASSWORD' mysql -h {host} -P {port} -u {user or 'root'} '{db}'"
        )
        steps = [
            "确认目标数据库和备份版本兼容，先在测试库恢复演练。",
            f"执行恢复前备份：{prebackup}",
            "停止可能写入的应用或确保无重要新数据，执行下方恢复命令。",
            "执行恢复后表/行数校验，并抽查关键业务表和登录写入。",
            f"若校验失败，使用恢复前备份回滚：{rollback}",
        ]
    elif kind == "postgresql":
        port = port or 5432
        db = database or "TARGET_DATABASE"
        command = (
            f"PGPASSWORD='$PG_PASSWORD' psql -h {host} -p {port} -U {user or 'postgres'} "
            f"-d '{db}' -f '{path}'"
        )
        prebackup = (
            f"PGPASSWORD='$PG_PASSWORD' pg_dump -h {host} -p {port} -U {user or 'postgres'} "
            f"--format=plain --no-owner '{db}' > '{prebackup_path}'"
        )
        verify = (
            f"PGPASSWORD='$PG_PASSWORD' psql -h {host} -p {port} -U {user or 'postgres'} -d '{db}' -c "
            f"\"SELECT count(*) AS tables FROM information_schema.tables WHERE table_schema='public';\""
        )
        rollback = (
            f"# 仅在恢复后校验失败且需要回滚时执行；先确认 {prebackup_path} 存在且非空。\n"
            f"PGPASSWORD='$PG_PASSWORD' psql -h {host} -p {port} -U {user or 'postgres'} -d '{db}' -f '{prebackup_path}'"
        )
        steps = [
            "确认 PostgreSQL 版本、扩展和目标库兼容。",
            f"使用 pg_dump 备份当前目标库：{prebackup}",
            "停止应用写入或进入维护窗口，执行恢复命令。",
            "执行表数量、关键表行数和业务冒烟校验。",
            f"若校验失败，使用恢复前备份回滚：{rollback}",
        ]
    else:
        command = (
            f"# 1) 停止 Redis；2) 备份当前 dump.rdb 到 {prebackup_path}；3) 复制 {path} 到 Redis data 目录并改名 dump.rdb；"
            "4) 校验文件权限后启动 Redis。"
        )
        prebackup = f"cp \"$REDIS_DATA_DIR/dump.rdb\" '{prebackup_path}'"
        verify = "redis-cli -h {host} -p {port} dbsize && redis-cli -h {host} -p {port} info persistence"
        rollback = (
            f"# 停止 Redis 后，将恢复前文件复制回数据目录：\n"
            f"cp '{prebackup_path}' \"$REDIS_DATA_DIR/dump.rdb\" && chown redis:redis \"$REDIS_DATA_DIR/dump.rdb\""
        )
        steps = [
            "Redis RDB 恢复会覆盖当前数据集，必须先备份当前 dump.rdb。",
            f"执行恢复前文件备份：{prebackup}",
            "停止 Redis，复制备份文件到配置的 dir/dbfilename。",
            "修正属主和权限后启动 Redis，检查 INFO persistence 与关键键数量。",
            f"若恢复后关键键数量或业务校验失败，停止 Redis 并回滚：{rollback}",
        ]
    return {
        "kind": kind, "filename": filename, "path": str(path), "size": path.stat().st_size,
        "database": database, "command_preview": command, "prebackup_command": prebackup,
        "verify_command": verify, "rollback_command": rollback,
        "prebackup_filename": Path(prebackup_path).name,
        "steps": steps,
        "executed": False,
        "validation_executed": False,
        "warning": "面板当前只生成恢复计划和命令模板，不会在线执行数据库覆盖、备份或校验；真实恢复需人工确认并在维护窗口操作。",
    }


# ---------------------------------------------------------------------------
# v1.0: 在线自动恢复执行器（MySQL / PostgreSQL）
# ---------------------------------------------------------------------------

RESTORE_TIMEOUT = 600


def _decompress_to_temp(path: Path) -> Path:
    fd, name = tempfile.mkstemp(prefix="panel-db-restore-", suffix=".sql")
    os.close(fd)
    target = Path(name)
    with gzip.open(path, "rb") as src, target.open("wb") as dst:
        shutil.copyfileobj(src, dst, length=1024 * 1024)
    return target


def _reset_target(kind: str, host: str, port: int, user: str, database: str,
                  env: dict[str, str]) -> tuple[int, str]:
    """恢复前清空目标库，使“导入 dump”可以重复执行（否则表已存在会失败）。

    MySQL  : DROP DATABASE + CREATE DATABASE（普通 dump 不带 DROP TABLE IF EXISTS）。
    PG     : DROP OWNED BY CURRENT_USER CASCADE —— 只删当前角色名下的对象，不碰 schema 本身；
             PG 14 里 public schema 属于 postgres，普通库主无权 DROP SCHEMA（PG 15 才改成 pg_database_owner）。
    """
    if kind == "mysql":
        sql = (f"DROP DATABASE IF EXISTS `{database}`; "
               f"CREATE DATABASE `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_general_ci;")
        argv = ["mysql", "-h", host, "-P", str(port), "-u", user or "root", "-e", sql]
    else:
        argv = ["psql", "-h", host, "-p", str(port), "-U", user or "postgres", "-d", database,
                "-v", "ON_ERROR_STOP=1", "-c", "DROP OWNED BY CURRENT_USER CASCADE;"]
    try:
        proc = subprocess.run(resolve_argv(argv), capture_output=True, text=True, env=env, timeout=120)
    except subprocess.TimeoutExpired as exc:
        raise CommandError("清空目标库超时（120s）", 124) from exc
    except OSError as exc:
        raise CommandError(str(exc), 127) from exc
    return proc.returncode, (proc.stderr or proc.stdout or "")[-1000:]


def _restore_from_file(kind: str, source: Path, host: str, port: int, user: str,
                       database: str, env: dict[str, str]) -> tuple[int, str]:
    """把一个 .sql/.sql.gz 文件导入目标库，返回 (退出码, stderr 尾部)。"""
    tmp: Path | None = None
    try:
        src = source
        if source.name.endswith(".gz"):
            tmp = _decompress_to_temp(source)
            src = tmp
        reset_code, reset_err = _reset_target(kind, host, port, user, database, env)
        if reset_code != 0:
            return reset_code, f"清空目标库失败：{reset_err}"
        if kind == "mysql":
            argv = ["mysql", "-h", host, "-P", str(port), "-u", user or "root", database]
            with src.open("rb") as stdin:
                proc = subprocess.run(resolve_argv(argv), stdin=stdin, capture_output=True, env=env, timeout=RESTORE_TIMEOUT)
            err = (proc.stderr or b"").decode("utf-8", errors="replace")[-2000:]
            return proc.returncode, err
        argv = ["psql", "-h", host, "-p", str(port), "-U", user or "postgres", "-d", database,
                "-v", "ON_ERROR_STOP=1", "-f", str(src)]
        proc = subprocess.run(resolve_argv(argv), capture_output=True, text=True, env=env, timeout=RESTORE_TIMEOUT)
        return proc.returncode, (proc.stderr or "")[-2000:]
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"数据库恢复超时（{RESTORE_TIMEOUT}s）", 124) from exc
    except OSError as exc:
        raise CommandError(str(exc), 127) from exc
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _verify_argv(kind: str, host: str, port: int, user: str, database: str) -> list[str]:
    if kind == "mysql":
        return ["mysql", "-h", host, "-P", str(port), "-u", user or "root", "-N", "-B", "-e",
                f"SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='{database}'"]
    return ["psql", "-h", host, "-p", str(port), "-U", user or "postgres", "-d", database, "-tAc",
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public'"]


def automatic_restore(kind: str, filename: str, database: str, host: str = "127.0.0.1",
                      port: int = 0, user: str = "", password: str = "",
                      actor: dict[str, Any] | None = None) -> dict[str, Any]:
    """在线自动恢复 MySQL/PostgreSQL：先备份当前库 → 导入 → 校验 → 失败自动回滚。"""
    from .db import add_restore_report

    kind = (kind or "").lower()
    if kind not in {"mysql", "postgresql", "redis"}:
        raise ValueError("仅支持 mysql、postgresql、redis")
    if kind == "redis":
        raise ValueError("Redis RDB 需要停机替换数据文件，面板不自动覆盖在线数据集；请使用恢复计划按步骤人工恢复")
    port = int(port or 0) or (3306 if kind == "mysql" else 5432)
    if not database:
        raise ValueError("请填写目标数据库名")
    _validate_connection(database, host, port, user)
    source = backup_file_path(filename)
    if source.stat().st_size <= 0:
        raise ValueError("备份文件为空")
    client = "mysql" if kind == "mysql" else "psql"
    if not _which(client):
        raise CommandError(f"本机未安装 {client} 客户端，无法自动恢复", 127)
    env = os.environ.copy()
    if kind == "mysql" and password:
        env["MYSQL_PWD"] = password
    if kind == "postgresql" and password:
        env["PGPASSWORD"] = password
    destination = f"{kind}://{host}:{port}/{database}"

    def do() -> dict[str, Any]:
        pre = _backup_database_impl(kind, database, host, port, user, password)
        pre_path = backup_file_path(pre["filename"])
        try:
            code, err = _restore_from_file(kind, source, host, port, user, database, env)
            if code != 0:
                raise CommandError(err.strip() or f"恢复命令退出码 {code}", code)
            verify = run_command(_verify_argv(kind, host, port, user, database), timeout=60, env=env)
            if verify["code"] != 0:
                raise CommandError(verify["stderr"].strip() or "恢复后校验命令失败", verify["code"])
            lines = [x for x in verify["stdout"].strip().splitlines() if x.strip()]
            tables = int(lines[-1]) if lines and lines[-1].strip().lstrip("-").isdigit() else -1
            if tables <= 0:
                raise CommandError(f"恢复后目标库表数量为 {tables}，校验未通过", 1)
        except Exception as exc:
            rollback_code, rollback_err = _restore_from_file(kind, pre_path, host, port, user, database, env)
            rolled_back = rollback_code == 0
            report = {
                "kind": kind, "filename": filename, "database": database, "destination": destination,
                "prebackup": pre["filename"], "rolled_back": rolled_back, "error": str(exc)[:500],
                "rollback_error": rollback_err[:500],
            }
            add_restore_report(
                "database", filename, destination, "rolled_back" if rolled_back else "failed",
                0, source.stat().st_size, pre["filename"],
                "自动恢复失败，已回滚到恢复前备份" if rolled_back else "自动恢复失败且回滚失败，需人工介入", report,
            )
            if rolled_back:
                raise CommandError(f"自动恢复失败，已回滚到恢复前备份：{exc}", 1)
            raise CommandError(f"自动恢复失败且回滚失败，需人工介入：{exc}；回滚错误：{rollback_err[:200]}", 1)
        report = {
            "kind": kind, "filename": filename, "database": database, "destination": destination,
            "prebackup": pre["filename"], "tables": tables, "verify": verify["stdout"][-500:],
        }
        add_restore_report(
            "database", filename, destination, "success", tables, source.stat().st_size,
            pre["filename"], "在线自动恢复完成，已通过恢复后校验", report,
        )
        return {"status": "success", "kind": kind, "filename": filename, "database": database,
                "prebackup": pre["filename"], "tables": tables, "verify": verify["stdout"][-500:],
                "note": "恢复前已自动备份当前库；若后续发现业务异常，可用恢复前备份再次执行自动恢复。"}

    return change_tx.run_tx("database_restore", f"{kind}:{database}", {"filename": filename, "host": host, "port": port},
                            [], do, user=actor)
