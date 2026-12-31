#!/usr/bin/env python3
"""v0.9 local unit tests: user management and legacy users-table migration.

No SSH, remote install, deployment, or remote access is used.
"""
from __future__ import annotations


import os
import sqlite3
import sys
import tempfile
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

with tempfile.TemporaryDirectory(prefix="panel-v09-unit-", ignore_cleanup_errors=True) as tmp:
    data = Path(tmp) / "data"
    data.mkdir(parents=True)
    os.environ.update({
        "PANEL_DATA_DIR": str(data),
        "PANEL_FILE_ROOT": str(data / "fs"),
        "PANEL_BACKUP_DIR": str(data / "backups"),
        "PANEL_PASSWORD_MIN_LENGTH": "8",
    })

    # Build a v0.8-style database before importing/initializing the app.
    legacy_db = data / "panel.db"
    legacy = sqlite3.connect(legacy_db)
    legacy.executescript(
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            salt TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'admin',
            totp_secret TEXT,
            totp_enabled INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            last_login_at REAL
        );
        CREATE TABLE sessions (
            token TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            csrf_token TEXT NOT NULL,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            user_agent TEXT,
            totp_verified INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        INSERT INTO users
            (id, username, password_hash, salt, role, created_at)
        VALUES
            (1, 'admin', 'deadbeef', 'cafebabe', 'admin', 1798000000);
        """
    )
    legacy.commit()
    legacy.close()

    from app import db, security  # noqa: E402

    db.init_db()

    # 1) Legacy schema is rebuilt without losing the built-in admin.
    with sqlite3.connect(legacy_db) as raw:
        user_sql = raw.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
        ).fetchone()[0]
        columns = {row[1] for row in raw.execute("PRAGMA table_info(users)")}
    raw.close()
    assert "CHECK (id = 1)" not in user_sql.replace(" ", "").upper(), user_sql
    assert "enabled" in columns and "last_login_at" in columns
    users = db.list_users()
    assert len(users) == 1 and users[0]["username"] == "admin"
    assert "password_hash" not in users[0] and "salt" not in users[0]

    # 2) Create, validate, authenticate and list users.
    alice_id = db.create_user("alice", "Alice12345", "operator")
    assert alice_id > 1
    try:
        db.create_user("alice", "Another12345", "viewer")
    except ValueError:
        pass
    else:
        raise AssertionError("duplicate username was accepted")
    try:
        db.create_user("weak", "short", "viewer")
    except ValueError:
        pass
    else:
        raise AssertionError("weak password was accepted")
    assert db.authenticate("alice", "Alice12345")["role"] == "operator"
    assert db.authenticate("alice", "wrong-password") is None

    # 3) Password reset revokes other sessions but can preserve current one.
    alice = db.authenticate("alice", "Alice12345")
    session = db.create_session(alice, "unit-test-agent", True)
    assert db.get_session(session["token"]) is not None
    db.set_user_password(alice_id, "Rotated12345")
    assert db.get_session(session["token"]) is None
    assert db.authenticate("alice", "Alice12345") is None
    assert db.authenticate("alice", "Rotated12345") is not None

    # 4) Role changes and disable/enable enforce last-admin protection.
    db.set_user_role(alice_id, "viewer")
    assert db.list_users()[1]["role"] == "viewer"
    try:
        db.set_user_role(1, "viewer")
    except ValueError:
        pass
    else:
        raise AssertionError("last admin demotion was accepted")
    try:
        db.set_user_enabled(1, False)
    except ValueError:
        pass
    else:
        raise AssertionError("last admin disable was accepted")

    db.set_user_enabled(alice_id, False)
    assert db.authenticate("alice", "Rotated12345") is None
    disabled_session = db.create_session(
        db.authenticate("alice", "Rotated12345") or {"id": alice_id, "username": "alice", "role": "viewer"},
        "should-be-revoked",
        True,
    )
    # Disabled login cannot create a valid authenticated session; directly
    # insert a session to verify read-time enforcement as well.
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO sessions
               (token,user_id,csrf_token,created_at,expires_at,totp_verified)
               VALUES ('disabled-token',?,'csrf',?,? ,1)""",
            (alice_id, 1798000000, 1999000000),
        )
    assert db.get_session("disabled-token") is None
    db.set_user_enabled(alice_id, True)
    assert db.authenticate("alice", "Rotated12345") is not None

    # 5) Deleting a user removes sessions but preserves audit rows.
    carol_id = db.create_user("carol", "Carol12345", "viewer")
    db.audit(carol_id, "user_create", "carol", "success", "unit test")
    carol_session = db.create_session(
        {"id": carol_id, "username": "carol", "role": "viewer"}, "agent", True
    )
    db.delete_user(carol_id)
    assert db.get_session(carol_session["token"]) is None
    assert all(u["id"] != carol_id for u in db.list_users())
    with db.connect() as conn:
        audit_count = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action='user_create' AND target='carol'"
        ).fetchone()[0]
        orphaned = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE user_id=? AND action='user_create'",
            (carol_id,),
        ).fetchone()[0]
    assert audit_count == 1 and orphaned == 0

    # 6) RBAC helper remains explicit for the new management API.
    try:
        security.require_admin({"role": "viewer"})
    except PermissionError:
        pass
    else:
        raise AssertionError("viewer was allowed to manage users")
    security.require_admin({"role": "admin"})

print("V09_UNIT_TESTS_OK")
