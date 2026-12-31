from __future__ import annotations

import base64
import hashlib
import hmac
import struct
import time
from typing import Any

from .db import get_user_security, set_totp_enabled, set_totp_secret

ROLES = {
    "admin": {"read", "write", "execute", "backup", "security", "manage_users"},
    "operator": {"read", "write", "execute", "backup"},
    "viewer": {"read"},
    # 虚拟主机用户：只能看/管理自己的虚拟主机（资源归属在 hosts.owned_by 里校验）
    "user": {"read", "vhost"},
}

WRITE_ACTIONS = {
    "file_write", "file_delete", "file_archive", "file_extract", "file_move", "file_copy",
    "file_chmod", "site_save", "site_rollback", "site_delete", "firewall_change",
    "cron_change", "backup_create", "backup_restore", "backup_delete", "job_save",
    "job_run", "service_action", "database_backup", "security_change",
    "vhost_create", "vhost_update", "vhost_delete", "acme_issue", "docker_action",
    "store_install", "update_apply", "node_manage",
}


def role_permissions(role: str) -> set[str]:
    return ROLES.get(role or "admin", ROLES["admin"])


def can(sess: dict[str, Any], permission: str) -> bool:
    return permission in role_permissions(sess.get("role", "admin"))


def require_permission(sess: dict[str, Any], permission: str) -> None:
    if not can(sess, permission):
        raise PermissionError("当前角色无权执行该操作")


def require_admin(sess: dict[str, Any]) -> None:
    if sess.get("role") != "admin":
        raise PermissionError("仅管理员可执行该操作")


def _b32(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=")


def new_totp_secret() -> str:
    import secrets
    return _b32(secrets.token_bytes(20))


def _totp_code(secret: str, for_time: float | None = None) -> str:
    raw = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    counter = int((time.time() if for_time is None else for_time) // 30)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(raw, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    code = (code or "").strip().replace(" ", "")
    if len(code) != 6 or not code.isdigit() or not secret:
        return False
    now = time.time()
    return any(hmac.compare_digest(_totp_code(secret, now + delta * 30), code)
               for delta in range(-window, window + 1))


def otpauth_uri(secret: str, username: str, issuer: str = "ServerPanel") -> str:
    label = f"{issuer}:{username}"
    return f"otpauth://totp/{label}?secret={secret}&issuer={issuer}"


def setup_totp(user_id: int = 1) -> dict[str, Any]:
    secret = new_totp_secret()
    set_totp_secret(user_id, secret)
    user = get_user_security(user_id)
    return {"secret": secret, "otpauth_url": otpauth_uri(secret, user.get("username", "admin")),
            "status": "pending", "note": "请使用验证器扫描并调用启用接口确认；未确认前不会强制登录。"}


def enable_totp(user_id: int, code: str) -> dict[str, Any]:
    user = get_user_security(user_id)
    if not verify_totp(user.get("totp_secret", ""), code):
        raise ValueError("动态码无效或密钥尚未生成")
    set_totp_enabled(user_id, True)
    return {"enabled": True, "status": "enabled"}


def disable_totp(user_id: int, code: str) -> dict[str, Any]:
    user = get_user_security(user_id)
    if user.get("totp_enabled") and not verify_totp(user.get("totp_secret", ""), code):
        raise ValueError("关闭 2FA 需要有效的动态码")
    set_totp_enabled(user_id, False)
    set_totp_secret(user_id, None)
    return {"enabled": False, "status": "disabled"}
