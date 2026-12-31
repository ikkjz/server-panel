from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from typing import Any

from .config import DB_PATH, PASSWORD_MIN_LENGTH, SESSION_TTL_SECONDS
from .cron import next_run as cron_next_run

_lock = threading.Lock()
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{3,64}$")
USER_ROLES = ("admin", "operator", "viewer", "user")


class _ClosingConnection(sqlite3.Connection):
    """`with connect() as conn:` 退出时提交/回滚并关闭连接（Windows 上不关句柄会锁文件）。"""

    def __exit__(self, exc_type, exc, tb):
        try:
            return super().__exit__(exc_type, exc, tb)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=15, factory=_ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db() -> None:
    with _lock, connect() as conn:
        # The v0.9 users rebuild must drop/recreate a table referenced by
        # sessions and audit logs. PRAGMA foreign_keys cannot be changed
        # inside a transaction, so this runs before executescript() starts one.
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'admin',
                totp_secret TEXT,
                totp_enabled INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL,
                last_login_at REAL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                csrf_token TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                user_agent TEXT,
                totp_verified INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                user_id INTEGER,
                action TEXT NOT NULL,
                target TEXT,
                status TEXT NOT NULL,
                detail TEXT,
                ip TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );
            CREATE TABLE IF NOT EXISTS backups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                paths TEXT,
                note TEXT,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS monitor_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                cpu REAL NOT NULL DEFAULT 0,
                mem REAL NOT NULL DEFAULT 0,
                rx REAL NOT NULL DEFAULT 0,
                tx REAL NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS command_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                command TEXT NOT NULL,
                code INTEGER,
                stdout TEXT,
                stderr TEXT,
                duration_ms INTEGER,
                created_at REAL NOT NULL,
                ip TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS backup_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT 'files',
                paths TEXT,
                schedule_type TEXT NOT NULL DEFAULT 'interval',
                schedule_value INTEGER NOT NULL DEFAULT 3600,
                retention INTEGER NOT NULL DEFAULT 7,
                encrypted INTEGER NOT NULL DEFAULT 0,
                encryption_key_id TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_run_at REAL,
                next_run_at REAL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS backup_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                filename TEXT,
                status TEXT NOT NULL,
                started_at REAL NOT NULL,
                finished_at REAL,
                duration_ms INTEGER,
                message TEXT,
                sha256 TEXT,
                FOREIGN KEY(job_id) REFERENCES backup_jobs(id)
            );

            CREATE TABLE IF NOT EXISTS panel_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                command TEXT NOT NULL,
                schedule_type TEXT NOT NULL DEFAULT 'manual',
                schedule_value INTEGER NOT NULL DEFAULT 3600,
                timeout_seconds INTEGER NOT NULL DEFAULT 30,
                retries INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 0,
                last_run_at REAL,
                next_run_at REAL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS job_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                attempt INTEGER NOT NULL DEFAULT 1,
                command TEXT NOT NULL,
                code INTEGER,
                stdout TEXT,
                stderr TEXT,
                status TEXT NOT NULL,
                started_at REAL NOT NULL,
                finished_at REAL,
                duration_ms INTEGER,
                alert_sent INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(job_id) REFERENCES panel_jobs(id)
            );

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                source TEXT NOT NULL,
                target TEXT,
                level TEXT NOT NULL DEFAULT 'error',
                message TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'simulated',
                run_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS job_locks (
                lock_key TEXT PRIMARY KEY,
                owner TEXT NOT NULL,
                acquired_at REAL NOT NULL,
                heartbeat_at REAL,
                expires_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS restore_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                kind TEXT NOT NULL,
                filename TEXT,
                destination TEXT,
                status TEXT NOT NULL,
                entries INTEGER NOT NULL DEFAULT 0,
                bytes INTEGER NOT NULL DEFAULT 0,
                snapshot TEXT,
                message TEXT,
                report_json TEXT
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at REAL
            );

            CREATE TABLE IF NOT EXISTS change_tx (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                finished_at REAL,
                user_id INTEGER,
                username TEXT,
                action TEXT NOT NULL,
                target TEXT,
                status TEXT NOT NULL,
                snapshot TEXT,
                undo TEXT,
                message TEXT
            );

            CREATE TABLE IF NOT EXISTS approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                action TEXT NOT NULL,
                target TEXT,
                params TEXT,
                reason TEXT,
                requested_by INTEGER,
                requested_by_name TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                decided_by INTEGER,
                decided_by_name TEXT,
                decided_at REAL,
                decision_note TEXT,
                executed_at REAL,
                result TEXT,
                message TEXT
            );

            CREATE TABLE IF NOT EXISTS offsite_targets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                config TEXT NOT NULL DEFAULT '{}',
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS offsite_uploads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at REAL NOT NULL,
                target_id INTEGER,
                target_name TEXT,
                filename TEXT,
                status TEXT,
                size INTEGER NOT NULL DEFAULT 0,
                sha256 TEXT,
                remote_path TEXT,
                message TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
            CREATE INDEX IF NOT EXISTS idx_monitor_time ON monitor_samples(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_command_time ON command_history(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_backup_jobs_next ON backup_jobs(enabled,next_run_at);
            CREATE INDEX IF NOT EXISTS idx_panel_jobs_next ON panel_jobs(enabled,next_run_at);
            CREATE INDEX IF NOT EXISTS idx_job_runs_time ON job_runs(started_at DESC);
            CREATE INDEX IF NOT EXISTS idx_alerts_time ON alerts(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_change_tx_time ON change_tx(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_approvals_status ON approvals(status, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_offsite_uploads_time ON offsite_uploads(created_at DESC);
            """
        )
        _migrate(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in (
        ("users", (
            ("role", "TEXT NOT NULL DEFAULT 'admin'"),
            ("totp_secret", "TEXT"),
            ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("enabled", "INTEGER NOT NULL DEFAULT 1"),
        )),
        ("sessions", (
            ("totp_verified", "INTEGER NOT NULL DEFAULT 0"),
        )),
        ("job_locks", (
            ("heartbeat_at", "REAL"),
        )),
        ("backups", (
            ("sha256", "TEXT"),
            ("verified_at", "REAL"),
            ("verify_status", "TEXT"),
            ("last_checked_at", "REAL"),
            ("encrypted", "INTEGER NOT NULL DEFAULT 0"),
            ("encryption_key_id", "TEXT"),
        )),
        ("backup_jobs", (
            ("timezone", "TEXT"),
            ("retention_days", "INTEGER NOT NULL DEFAULT 0"),
            ("retention_weekly", "INTEGER NOT NULL DEFAULT 0"),
            ("retention_monthly", "INTEGER NOT NULL DEFAULT 0"),
            ("missed_policy", "TEXT NOT NULL DEFAULT 'run_once'"),
            ("max_catchup", "INTEGER NOT NULL DEFAULT 3"),
            ("encrypted", "INTEGER NOT NULL DEFAULT 0"),
            ("encryption_key_id", "TEXT"),
            ("offsite_target_id", "INTEGER"),
        )),
        ("panel_jobs", (
            ("timezone", "TEXT"),
            ("missed_policy", "TEXT NOT NULL DEFAULT 'run_once'"),
            ("max_catchup", "INTEGER NOT NULL DEFAULT 3"),
        )),
        ("backup_runs", (
            ("report_json", "TEXT"),
        )),
    ):
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for column, definition in columns:
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    # v0.8 and earlier pinned users.id to 1. Rebuild the table to allow
    # multiple users while preserving the existing admin row and login data.
    user_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
    ).fetchone()
    user_sql = re.sub(r"\s+", "", user_row[0] if user_row else "").lower()
    if "check(id=1)" in user_sql:
        conn.execute(
            """
            CREATE TABLE users_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                salt TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'admin',
                totp_secret TEXT,
                totp_enabled INTEGER NOT NULL DEFAULT 0,
                enabled INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL,
                last_login_at REAL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO users_new (
                id, username, password_hash, salt, role, totp_secret,
                totp_enabled, enabled, created_at, last_login_at
            )
            SELECT id, username, password_hash, salt,
                   COALESCE(role, 'admin'), totp_secret,
                   COALESCE(totp_enabled, 0), COALESCE(enabled, 1),
                   created_at, last_login_at
            FROM users
            """
        )
        conn.execute("DROP TABLE users")
        conn.execute("ALTER TABLE users_new RENAME TO users")


def hash_password(password: str, salt: bytes | None = None) -> tuple[str, str]:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 220_000)
    return salt.hex(), digest.hex()


def verify_password(password: str, salt_hex: str, hash_hex: str) -> bool:
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 220_000)
    return hmac.compare_digest(actual, expected)


def ensure_admin(username: str, password: str) -> bool:
    if not username or not password:
        raise ValueError("用户名和密码不能为空")
    if len(password) < 8:
        raise ValueError("密码至少 8 位")
    salt, digest = hash_password(password)
    with _lock, connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=1 OR username=? ORDER BY id LIMIT 1", (username,)).fetchone()
        if row:
            return False
        conn.execute(
            "INSERT INTO users(id, username, password_hash, salt, created_at) VALUES(1, ?, ?, ?, ?)",
            (username, digest, salt, time.time()),
        )
        return True


def authenticate(username: str, password: str) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT id, username, password_hash, salt, role, totp_enabled FROM users WHERE username=? AND enabled=1",
            (username,),
        ).fetchone()
        if not row or not verify_password(password, row["salt"], row["password_hash"]):
            return None
        conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (time.time(), row["id"]))
        return {"id": row["id"], "username": row["username"], "role": row["role"] if "role" in row.keys() else "admin",
                "totp_enabled": bool(row["totp_enabled"]) if "totp_enabled" in row.keys() else False}


def create_session(user: dict[str, Any], user_agent: str = "", totp_verified: bool = False) -> dict[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    now = time.time()
    with _lock, connect() as conn:
        conn.execute(
            "INSERT INTO sessions(token, user_id, csrf_token, created_at, expires_at, user_agent, totp_verified) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (token, user["id"], csrf, now, now + SESSION_TTL_SECONDS, user_agent[:500], 1 if totp_verified else 0),
        )
    return {"token": token, "csrf": csrf, "expires_at": now + SESSION_TTL_SECONDS}


def get_session(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    now = time.time()
    with connect() as conn:
        row = conn.execute(
            """SELECT s.token, s.csrf_token, s.expires_at, s.created_at, s.totp_verified,
               u.id AS user_id, u.username, u.role, u.totp_enabled, u.enabled
            FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.token=? AND s.expires_at > ? AND u.enabled=1""",
            (token, now),
        ).fetchone()
        return dict(row) if row else None


def delete_session(token: str | None) -> None:
    if not token:
        return
    with _lock, connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))


def _validate_username(username: str) -> str:
    if not isinstance(username, str) or not USERNAME_RE.fullmatch(username.strip()):
        raise ValueError("用户名需为 3-64 位字母、数字、下划线、点或连字符")
    return username.strip()


def _validate_password(password: str) -> str:
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise ValueError(f"密码至少 {PASSWORD_MIN_LENGTH} 位")
    return password


def _get_user(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM users WHERE id=?", (int(user_id),)).fetchone()
    if not row:
        raise ValueError("用户不存在")
    return row


def _enabled_admin_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute(
        "SELECT COUNT(*) FROM users WHERE role='admin' AND enabled=1"
    ).fetchone()[0])


def list_users() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, username, role, enabled, created_at, last_login_at
               FROM users ORDER BY id"""
        ).fetchall()
        return [dict(row) for row in rows]


def create_user(username: str, password: str, role: str = "viewer") -> int:
    username = _validate_username(username)
    password = _validate_password(password)
    if role not in USER_ROLES:
        raise ValueError("角色只能是 admin、operator 或 viewer")
    salt, digest = hash_password(password)
    now = time.time()
    try:
        with _lock, connect() as conn:
            cur = conn.execute(
                """INSERT INTO users
                   (username, password_hash, salt, role, enabled, created_at)
                   VALUES (?, ?, ?, ?, 1, ?)""",
                (username, digest, salt, role, now),
            )
            return int(cur.lastrowid)
    except sqlite3.IntegrityError as exc:
        raise ValueError("用户名已存在") from exc


def set_user_password(user_id: int, password: str, keep_token: str | None = None) -> None:
    password = _validate_password(password)
    salt, digest = hash_password(password)
    with _lock, connect() as conn:
        _get_user(conn, user_id)
        conn.execute(
            "UPDATE users SET password_hash=?, salt=? WHERE id=?",
            (digest, salt, int(user_id)),
        )
        if keep_token:
            conn.execute(
                "DELETE FROM sessions WHERE user_id=? AND token<>?",
                (int(user_id), keep_token),
            )
        else:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (int(user_id),))


def set_user_role(user_id: int, role: str) -> None:
    if role not in USER_ROLES:
        raise ValueError("角色只能是 admin、operator 或 viewer")
    with _lock, connect() as conn:
        target = _get_user(conn, user_id)
        if target["role"] == "admin" and role != "admin" and target["enabled"]:
            if _enabled_admin_count(conn) <= 1:
                raise ValueError("至少保留一个启用状态的管理员")
        conn.execute("UPDATE users SET role=? WHERE id=?", (role, int(user_id)))


def set_user_enabled(user_id: int, enabled: bool) -> None:
    with _lock, connect() as conn:
        target = _get_user(conn, user_id)
        if not enabled and target["role"] == "admin" and target["enabled"]:
            if _enabled_admin_count(conn) <= 1:
                raise ValueError("至少保留一个启用状态的管理员")
        conn.execute("UPDATE users SET enabled=? WHERE id=?", (1 if enabled else 0, int(user_id)))
        if not enabled:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (int(user_id),))


def delete_user(user_id: int) -> None:
    with _lock, connect() as conn:
        target = _get_user(conn, user_id)
        if target["role"] == "admin" and target["enabled"] and _enabled_admin_count(conn) <= 1:
            raise ValueError("至少保留一个启用状态的管理员")
        # Preserve historical audit/command records while removing the login
        # identity. The action audit for this deletion is written by the API.
        conn.execute("DELETE FROM sessions WHERE user_id=?", (int(user_id),))
        conn.execute("UPDATE audit_logs SET user_id=NULL WHERE user_id=?", (int(user_id),))
        conn.execute("UPDATE command_history SET user_id=NULL WHERE user_id=?", (int(user_id),))
        conn.execute("DELETE FROM users WHERE id=?", (int(user_id),))


def audit(user_id, action, target="", status="success", detail="", ip="") -> None:
    try:
        with _lock, connect() as conn:
            conn.execute(
                "INSERT INTO audit_logs(created_at,user_id,action,target,status,detail,ip) VALUES(?,?,?,?,?,?,?)",
                (time.time(), user_id, action, target[:255], status, detail[:2000], ip[:64]),
            )
    except sqlite3.Error:
        pass


def list_audit(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT a.*, u.username FROM audit_logs a
               LEFT JOIN users u ON u.id=a.user_id
               ORDER BY a.id DESC LIMIT ?""",
            (min(max(limit, 1), 1000),),
        ).fetchall()
        return [dict(r) for r in rows]


def add_backup_record(filename, kind, size, paths, note, encrypted: bool = False,
                      encryption_key_id: str = "") -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO backups(filename,kind,size,paths,note,created_at,encrypted,encryption_key_id)
               VALUES(?,?,?,?,?,?,?,?)""",
            (filename, kind, size, paths, note, time.time(), 1 if encrypted else 0, encryption_key_id[:64]),
        )
        return int(cur.lastrowid)


def list_backup_records() -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM backups ORDER BY id DESC").fetchall()]


def delete_backup_record(filename: str) -> None:
    with _lock, connect() as conn:
        conn.execute("DELETE FROM backups WHERE filename=?", (filename,))


def add_monitor_sample(cpu: float, mem: float, rx: float, tx: float) -> None:
    try:
        with _lock, connect() as conn:
            conn.execute(
                "INSERT INTO monitor_samples(created_at,cpu,mem,rx,tx) VALUES(?,?,?,?,?)",
                (time.time(), cpu, mem, rx, tx),
            )
    except sqlite3.Error:
        pass


def query_monitor(start: float | None = None, end: float | None = None, limit: int = 2000) -> list[dict[str, Any]]:
    clauses, params = [], []
    if start is not None:
        clauses.append("created_at >= ?")
        params.append(float(start))
    if end is not None:
        clauses.append("created_at <= ?")
        params.append(float(end))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(min(max(int(limit), 1), 10000))
    with connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM monitor_samples {where} ORDER BY created_at ASC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]


def add_command_history(user_id, command, code, stdout, stderr, duration_ms, ip) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO command_history(user_id,command,code,stdout,stderr,duration_ms,created_at,ip)
               VALUES(?,?,?,?,?,?,?,?)""",
            (user_id, command[:2000], code, (stdout or "")[:20000], (stderr or "")[:20000], int(duration_ms), time.time(), ip[:64]),
        )
        return int(cur.lastrowid)


def list_command_history(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT h.*, u.username FROM command_history h
               LEFT JOIN users u ON u.id=h.user_id
               ORDER BY h.id DESC LIMIT ?""",
            (min(max(int(limit), 1), 500),),
        ).fetchall()
        return [dict(r) for r in rows]


def get_command_history(entry_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM command_history WHERE id=?", (int(entry_id),)).fetchone()
        return dict(row) if row else None


def update_backup_verify(filename: str, status: str, sha256: str = "") -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE backups SET verify_status=?, verified_at=?, sha256=COALESCE(NULLIF(?, ''), sha256) WHERE filename=?",
            (status, time.time(), sha256, filename),
        )


def _schedule_next_value(schedule_type: str, schedule_value: Any, timezone_name: str | None, now: float) -> tuple[Any, float | None]:
    if schedule_type == "cron":
        expr = str(schedule_value or "").strip()
        return expr, cron_next_run(expr, now, timezone_name)
    interval = max(60, int(schedule_value or 3600))
    return interval, now + interval


def upsert_backup_job(job: dict[str, Any], job_id: int | None = None) -> int:
    now = time.time()
    enabled = 1 if job.get("enabled", True) else 0
    schedule_type = job.get("schedule_type", "interval")
    schedule_value, next_run = _schedule_next_value(schedule_type, job.get("schedule_value", 3600), job.get("timezone"), now)
    if not enabled:
        next_run = None
    retention = max(1, int(job.get("retention", 7)))
    retention_days = max(0, int(job.get("retention_days", 0) or 0))
    retention_weekly = max(0, int(job.get("retention_weekly", 0) or 0))
    retention_monthly = max(0, int(job.get("retention_monthly", 0) or 0))
    missed_policy = job.get("missed_policy", "run_once")
    if missed_policy not in {"skip", "run_once", "catch_up"}:
        missed_policy = "run_once"
    max_catchup = min(max(int(job.get("max_catchup", 3) or 3), 1), 20)
    encrypted = 1 if job.get("encrypted") else 0
    encryption_key_id = str(job.get("encryption_key_id") or "")[:64]
    offsite_target_id = job.get("offsite_target_id") or None
    timezone_name = job.get("timezone") or ""
    with _lock, connect() as conn:
        if job_id:
            conn.execute(
                """UPDATE backup_jobs SET name=?,kind=?,paths=?,schedule_type=?,schedule_value=?,
                   retention=?,retention_days=?,retention_weekly=?,retention_monthly=?,
                   missed_policy=?,max_catchup=?,timezone=?,enabled=?,next_run_at=?,encrypted=?,encryption_key_id=?,
                   offsite_target_id=? WHERE id=?""",
                (job["name"], job.get("kind", "files"), job.get("paths", ""), schedule_type,
                 schedule_value, retention, retention_days, retention_weekly, retention_monthly,
                 missed_policy, max_catchup, timezone_name, enabled, next_run,
                 encrypted, encryption_key_id, offsite_target_id, job_id),
            )
            return int(job_id)
        cur = conn.execute(
            """INSERT INTO backup_jobs(name,kind,paths,schedule_type,schedule_value,retention,retention_days,
               retention_weekly,retention_monthly,missed_policy,max_catchup,timezone,enabled,created_at,next_run_at,
               encrypted,encryption_key_id,offsite_target_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job["name"], job.get("kind", "files"), job.get("paths", ""), schedule_type,
             schedule_value, retention, retention_days, retention_weekly, retention_monthly,
             missed_policy, max_catchup, timezone_name, enabled, now, next_run,
             encrypted, encryption_key_id, offsite_target_id),
        )
        return int(cur.lastrowid)


def list_backup_jobs() -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM backup_jobs ORDER BY id DESC").fetchall()]


def set_backup_job_enabled(job_id: int, enabled: bool) -> None:
    now = time.time()
    with _lock, connect() as conn:
        row = conn.execute("SELECT schedule_type,schedule_value,timezone FROM backup_jobs WHERE id=?", (job_id,)).fetchone()
        nxt = None
        if enabled and row:
            _, nxt = _schedule_next_value(row[0], row[1], row[2], now)
        conn.execute("UPDATE backup_jobs SET enabled=?, next_run_at=? WHERE id=?", (1 if enabled else 0, nxt, job_id))


def delete_backup_job(job_id: int) -> None:
    with _lock, connect() as conn:
        conn.execute("DELETE FROM backup_jobs WHERE id=?", (job_id,))


def add_backup_run(job_id, filename, status, started_at, finished_at, duration_ms, message, sha256, report: dict | None = None) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO backup_runs(job_id,filename,status,started_at,finished_at,duration_ms,message,sha256,report_json)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (job_id, filename, status, started_at, finished_at, duration_ms, message[:2000], sha256,
             json.dumps(report or {}, ensure_ascii=False)[:20000]),
        )
        conn.execute("UPDATE backup_jobs SET last_run_at=? WHERE id=?", (finished_at, job_id))
        return int(cur.lastrowid)


def list_backup_runs(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.*, j.name AS job_name FROM backup_runs r
               LEFT JOIN backup_jobs j ON j.id=r.job_id ORDER BY r.id DESC LIMIT ?""",
            (min(max(limit, 1), 500),),
        ).fetchall()
        return [dict(r) for r in rows]


def upsert_panel_job(job: dict[str, Any], job_id: int | None = None) -> int:
    now = time.time()
    enabled = 1 if job.get("enabled", False) else 0
    schedule_type = job.get("schedule_type", "manual")
    schedule_value, next_run = _schedule_next_value(
        schedule_type, job.get("schedule_value", 3600), job.get("timezone"), now,
    )
    if not enabled:
        next_run = None
    timezone_name = job.get("timezone") or ""
    missed_policy = job.get("missed_policy", "run_once")
    if missed_policy not in {"skip", "run_once", "catch_up"}:
        missed_policy = "run_once"
    max_catchup = min(max(int(job.get("max_catchup", 3) or 3), 1), 20)
    with _lock, connect() as conn:
        if job_id:
            conn.execute(
                """UPDATE panel_jobs SET name=?,command=?,schedule_type=?,schedule_value=?,timezone=?,
                   timeout_seconds=?,retries=?,enabled=?,next_run_at=?,missed_policy=?,max_catchup=? WHERE id=?""",
                (job["name"], job["command"], schedule_type, schedule_value, timezone_name,
                 max(1, int(job.get("timeout_seconds", 30))), max(0, int(job.get("retries", 0))), enabled, next_run,
                 missed_policy, max_catchup, job_id),
            )
            return int(job_id)
        cur = conn.execute(
            """INSERT INTO panel_jobs(name,command,schedule_type,schedule_value,timezone,timeout_seconds,
               retries,enabled,created_at,next_run_at,missed_policy,max_catchup)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job["name"], job["command"], schedule_type, schedule_value, timezone_name,
             max(1, int(job.get("timeout_seconds", 30))), max(0, int(job.get("retries", 0))), enabled, now, next_run,
             missed_policy, max_catchup),
        )
        return int(cur.lastrowid)


def list_panel_jobs() -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM panel_jobs ORDER BY id DESC").fetchall()]


def get_panel_job(job_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM panel_jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None


def delete_panel_job(job_id: int) -> None:
    with _lock, connect() as conn:
        conn.execute("DELETE FROM panel_jobs WHERE id=?", (job_id,))


def add_job_run(job_id, attempt, command, code, stdout, stderr, status, started_at, finished_at, duration_ms, alert_sent=0) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO job_runs(job_id,attempt,command,code,stdout,stderr,status,started_at,finished_at,duration_ms,alert_sent)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (job_id, attempt, command[:2000], code, (stdout or "")[:20000], (stderr or "")[:20000], status,
             started_at, finished_at, duration_ms, alert_sent),
        )
        conn.execute("UPDATE panel_jobs SET last_run_at=? WHERE id=?", (finished_at, job_id))
        return int(cur.lastrowid)


def list_job_runs(limit: int = 100, job_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if job_id:
            rows = conn.execute(
                """SELECT r.*, j.name AS job_name FROM job_runs r LEFT JOIN panel_jobs j ON j.id=r.job_id
                   WHERE r.job_id=? ORDER BY r.id DESC LIMIT ?""",
                (int(job_id), min(max(limit, 1), 500)),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT r.*, j.name AS job_name FROM job_runs r LEFT JOIN panel_jobs j ON j.id=r.job_id
                   ORDER BY r.id DESC LIMIT ?""",
                (min(max(limit, 1), 500),),
            ).fetchall()
        return [dict(r) for r in rows]


def get_job_run(run_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM job_runs WHERE id=?", (int(run_id),)).fetchone()
        return dict(row) if row else None


def add_alert(source: str, target: str, message: str, level: str = "error", run_id: int | None = None) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            "INSERT INTO alerts(created_at,source,target,level,message,status,run_id) VALUES(?,?,?,?,?,'simulated',?)",
            (time.time(), source, target[:255], level, message[:2000], run_id),
        )
        return int(cur.lastrowid)


def list_alerts(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 500),)).fetchall()
        return [dict(r) for r in rows]


def acquire_job_lock(lock_key: str, owner: str, ttl_seconds: int = 3600) -> bool:
    now = time.time()
    with _lock, connect() as conn:
        conn.execute("DELETE FROM job_locks WHERE expires_at < ?", (now,))
        cur = conn.execute(
            "INSERT OR IGNORE INTO job_locks(lock_key,owner,acquired_at,heartbeat_at,expires_at) VALUES(?,?,?,?,?)",
            (lock_key, owner, now, now, now + max(30, int(ttl_seconds))),
        )
        return cur.rowcount == 1


def release_job_lock(lock_key: str, owner: str) -> None:
    with _lock, connect() as conn:
        conn.execute("DELETE FROM job_locks WHERE lock_key=? AND owner=?", (lock_key, owner))


def add_restore_report(kind: str, filename: str, destination: str, status: str,
                       entries: int = 0, bytes_count: int = 0, snapshot: str = "",
                       message: str = "", report: dict | None = None) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO restore_reports(created_at,kind,filename,destination,status,entries,bytes,snapshot,message,report_json)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (time.time(), kind, filename, destination, status, int(entries), int(bytes_count),
             snapshot, message[:2000], json.dumps(report or {}, ensure_ascii=False)[:20000]),
        )
        return int(cur.lastrowid)


def list_restore_reports(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM restore_reports ORDER BY id DESC LIMIT ?",
            (min(max(limit, 1), 200),),
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            try:
                item["report"] = json.loads(item.pop("report_json") or "{}")
            except json.JSONDecodeError:
                item["report"] = {}
            items.append(item)
        return items


def mark_backup_encrypted(filename: str, key_id: str) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE backups SET encrypted=1, encryption_key_id=? WHERE filename=?",
            (key_id[:64], filename),
        )


def update_backup_file(filename: str, new_filename: str, size: int, key_id: str) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE backups SET filename=?, size=?, encrypted=1, encryption_key_id=? WHERE filename=?",
            (new_filename, size, key_id[:64], filename),
        )


def mark_backup_checked(filename: str, status: str, sha256: str) -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE backups SET verify_status=?, verified_at=?, last_checked_at=?, sha256=? WHERE filename=?",
            (status, time.time(), time.time(), sha256, filename),
        )


def heartbeat_job_lock(lock_key: str, owner: str, ttl_seconds: int = 3600) -> bool:
    now = time.time()
    with _lock, connect() as conn:
        cur = conn.execute(
            """UPDATE job_locks SET heartbeat_at=?, expires_at=?
               WHERE lock_key=? AND owner=?""",
            (now, now + max(30, int(ttl_seconds)), lock_key, owner),
        )
        return cur.rowcount == 1


def recover_stale_job_locks(heartbeat_timeout_seconds: int = 300) -> list[str]:
    now = time.time()
    cutoff = now - max(30, int(heartbeat_timeout_seconds))
    with _lock, connect() as conn:
        rows = conn.execute(
            """SELECT lock_key FROM job_locks
               WHERE expires_at < ? OR COALESCE(heartbeat_at, acquired_at) < ?""",
            (now, cutoff),
        ).fetchall()
        keys = [r["lock_key"] for r in rows]
        conn.execute(
            """DELETE FROM job_locks
               WHERE expires_at < ? OR COALESCE(heartbeat_at, acquired_at) < ?""",
            (now, cutoff),
        )
        return keys


def mark_interrupted_runs() -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            "UPDATE backup_runs SET status='interrupted', message=COALESCE(message,'') || '；面板重启时任务仍处于运行状态' WHERE status='running'"
        )
        panel_cur = conn.execute(
            "UPDATE job_runs SET status='interrupted', stderr=COALESCE(stderr,'') || '；面板重启时任务仍处于运行状态' WHERE status='running'"
        )
        return cur.rowcount + panel_cur.rowcount


def get_user_security(user_id: int = 1) -> dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            "SELECT id,username,role,totp_secret,totp_enabled FROM users WHERE id=?",
            (user_id,),
        ).fetchone()
        return dict(row) if row else {}


def set_totp_secret(user_id: int, secret: str | None) -> None:
    with _lock, connect() as conn:
        conn.execute("UPDATE users SET totp_secret=? WHERE id=?", (secret, user_id))


def set_totp_enabled(user_id: int, enabled: bool) -> None:
    with _lock, connect() as conn:
        conn.execute("UPDATE users SET totp_enabled=? WHERE id=?", (1 if enabled else 0, user_id))


def set_session_totp_verified(token: str, verified: bool = True) -> None:
    with _lock, connect() as conn:
        conn.execute("UPDATE sessions SET totp_verified=? WHERE token=?", (1 if verified else 0, token))


# ---------------------------------------------------------------------------
# v1.0: settings / change transactions / approvals / offsite targets
# ---------------------------------------------------------------------------


def get_setting(key: str, default: str | None = None) -> str | None:
    try:
        with connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default
    except sqlite3.Error:
        return default


def set_setting(key: str, value: str | None) -> None:
    with _lock, connect() as conn:
        conn.execute(
            """INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
            (key, value, time.time()),
        )


def add_change_tx(action: str, target: str, user: dict[str, Any] | None,
                  snapshot: dict[str, Any], undo: list[dict[str, Any]]) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO change_tx(created_at,user_id,username,action,target,status,snapshot,undo,message)
               VALUES(?,?,?,?,?,'running',?,?,'')""",
            (time.time(), (user or {}).get("user_id") or (user or {}).get("id"),
             str((user or {}).get("username", ""))[:64], action[:64], str(target or "")[:255],
             json.dumps(snapshot or {}, ensure_ascii=False, default=str)[:20000],
             json.dumps(undo or [], ensure_ascii=False, default=str)[:40000]),
        )
        return int(cur.lastrowid)


def finish_change_tx(tx_id: int, status: str, message: str = "") -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE change_tx SET status=?, finished_at=?, message=? WHERE id=?",
            (status, time.time(), str(message or "")[:2000], int(tx_id)),
        )


def list_change_tx(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM change_tx ORDER BY id DESC LIMIT ?", (min(max(int(limit), 1), 500),)
        ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            for key, default in (("snapshot", {}), ("undo", [])):
                try:
                    item[key] = json.loads(item.get(key) or ("{}" if key == "snapshot" else "[]"))
                except (TypeError, json.JSONDecodeError):
                    item[key] = default
            items.append(item)
        return items


def get_change_tx(tx_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM change_tx WHERE id=?", (int(tx_id),)).fetchone()
        if not row:
            return None
        item = dict(row)
        try:
            item["snapshot"] = json.loads(item.get("snapshot") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["snapshot"] = {}
        try:
            item["undo"] = json.loads(item.get("undo") or "[]")
        except (TypeError, json.JSONDecodeError):
            item["undo"] = []
        return item


def create_approval(action: str, target: str, params: dict[str, Any], reason: str,
                    user: dict[str, Any]) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO approvals(created_at,action,target,params,reason,requested_by,requested_by_name,status)
               VALUES(?,?,?,?,?,?,?,'pending')""",
            (time.time(), action[:64], str(target or "")[:255],
             json.dumps(params or {}, ensure_ascii=False, default=str)[:20000], str(reason or "")[:500],
             user.get("user_id") or user.get("id"), str(user.get("username", ""))[:64]),
        )
        return int(cur.lastrowid)


def _approval_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    try:
        item["params"] = json.loads(item.get("params") or "{}")
    except (TypeError, json.JSONDecodeError):
        item["params"] = {}
    try:
        item["result"] = json.loads(item.get("result") or "null")
    except (TypeError, json.JSONDecodeError):
        item["result"] = None
    return item


def list_approvals(limit: int = 100, status: str | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if status:
            rows = conn.execute(
                "SELECT * FROM approvals WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, min(max(int(limit), 1), 500)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (min(max(int(limit), 1), 500),)
            ).fetchall()
        return [_approval_row(r) for r in rows]


def get_approval(approval_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id=?", (int(approval_id),)).fetchone()
        return _approval_row(row) if row else None


def decide_approval(approval_id: int, status: str, decided_by: int, decided_by_name: str,
                    note: str = "") -> bool:
    """仅当审批仍为 pending 时生效，返回是否更新成功（避免重复审批）。"""
    with _lock, connect() as conn:
        cur = conn.execute(
            """UPDATE approvals SET status=?, decided_by=?, decided_by_name=?, decided_at=?, decision_note=?
               WHERE id=? AND status='pending'""",
            (status, decided_by, decided_by_name[:64], time.time(), str(note or "")[:500], int(approval_id)),
        )
        return cur.rowcount == 1


def finish_approval(approval_id: int, status: str, result: Any = None, message: str = "") -> None:
    with _lock, connect() as conn:
        conn.execute(
            "UPDATE approvals SET status=?, executed_at=?, result=?, message=? WHERE id=?",
            (status, time.time(), json.dumps(result, ensure_ascii=False, default=str)[:20000],
             str(message or "")[:2000], int(approval_id)),
        )


def save_offsite_target(name: str, target_type: str, config: dict[str, Any],
                        enabled: bool = True, target_id: int | None = None) -> int:
    with _lock, connect() as conn:
        if target_id:
            conn.execute(
                "UPDATE offsite_targets SET name=?, type=?, config=?, enabled=? WHERE id=?",
                (name[:64], target_type[:16], json.dumps(config, ensure_ascii=False)[:8000],
                 1 if enabled else 0, int(target_id)),
            )
            return int(target_id)
        cur = conn.execute(
            "INSERT INTO offsite_targets(name,type,config,enabled,created_at) VALUES(?,?,?,?,?)",
            (name[:64], target_type[:16], json.dumps(config, ensure_ascii=False)[:8000],
             1 if enabled else 0, time.time()),
        )
        return int(cur.lastrowid)


def _offsite_row(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    try:
        item["config"] = json.loads(item.get("config") or "{}")
    except (TypeError, json.JSONDecodeError):
        item["config"] = {}
    return item


def list_offsite_targets() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM offsite_targets ORDER BY id").fetchall()
        return [_offsite_row(r) for r in rows]


def get_offsite_target(target_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM offsite_targets WHERE id=?", (int(target_id),)).fetchone()
        return _offsite_row(row) if row else None


def delete_offsite_target(target_id: int) -> None:
    with _lock, connect() as conn:
        conn.execute("DELETE FROM offsite_targets WHERE id=?", (int(target_id),))


def add_offsite_upload(target_id: int | None, target_name: str, filename: str, status: str,
                       size: int, sha256: str, remote_path: str, message: str) -> int:
    with _lock, connect() as conn:
        cur = conn.execute(
            """INSERT INTO offsite_uploads(created_at,target_id,target_name,filename,status,size,sha256,remote_path,message)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (time.time(), target_id, target_name[:64], filename[:255], status[:32], int(size),
             sha256[:64], remote_path[:500], str(message or "")[:1000]),
        )
        return int(cur.lastrowid)


def list_offsite_uploads(limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM offsite_uploads ORDER BY id DESC LIMIT ?", (min(max(int(limit), 1), 500),)
        ).fetchall()
        return [dict(r) for r in rows]
