from __future__ import annotations

import csv
import hmac
import io
import json
import mimetypes
import os
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import acme, backup_crypto, backup_ops, backups, certs, change_tx, command_policy, database_ops, docker_ops, files, hosts, ip_acl, mailer, nginx_config, nodes, notifications, offsite, security, services, store, system_ops, updater, webterm
from . import __version__ as PANEL_VERSION
from . import approvals as approvals_mod
from .config import BACKUP_DIR, DATA_DIR, ENABLE_COMMAND_EXEC, HOST, PORT, STATIC_DIR
from .db import (
    add_backup_record, add_command_history, audit, authenticate,
    create_session, create_user, delete_backup_job, delete_panel_job,
    delete_session, delete_user, ensure_admin, get_command_history,
    get_job_run, get_session, get_user_security, list_alerts, list_audit,
    list_backup_jobs, list_backup_records, list_backup_runs,
    list_change_tx, list_command_history, list_job_runs, list_offsite_uploads,
    list_panel_jobs, list_restore_reports, list_users, query_monitor,
    set_backup_job_enabled, set_user_enabled, set_user_password, set_user_role,
    set_session_totp_verified, update_backup_file, upsert_backup_job, upsert_panel_job,
)
from .scheduler import scheduler
from .monitor import Monitor
from .system_commands import CommandError, run_shell


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _float(value: str | None) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except ValueError as exc:
        raise ApiError("时间范围参数必须是 Unix 时间戳") from exc


class Handler(BaseHTTPRequestHandler):
    server_version = "ServerPanel/1.4.0"
    monitor: Monitor | None = None
    login_attempts: dict[str, tuple[int, float]] = {}
    login_lock = threading.Lock()

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    @property
    def client_ip(self) -> str:
        return self.client_address[0] if self.client_address else "unknown"

    @property
    def effective_ip(self) -> str:
        """仅在 PANEL_TRUST_PROXY=1 时采信 X-Forwarded-For，避免伪造绕过白名单。"""
        if os.getenv("PANEL_TRUST_PROXY", "0") == "1":
            forwarded = (self.headers.get("X-Forwarded-For") or "").strip()
            if forwarded:
                return forwarded.split(",")[0].strip()
        return self.client_ip

    def ip_blocked(self) -> bool:
        # 健康检查接口（供看门狗 / Docker HEALTHCHECK 使用）不受 IP 白名单影响
        if urlparse(self.path).path == "/api/health":
            return False
        if ip_acl.is_allowed(self.effective_ip):
            return False
        self.audit(None, "ip_blocked", urlparse(self.path).path[:200], "denied", "IP 不在白名单", self.effective_ip)
        self.send_json(403, {"ok": False, "error": "当前 IP 不在白名单内，拒绝访问"})
        return True

    def gated(self, sess: dict[str, Any], action_key: str, target: str, params: dict[str, Any], reason: str, fn):
        """命中审批策略时只创建审批单（不执行），否则直接执行。"""
        if approvals_mod.is_required(action_key):
            record = approvals_mod.request(action_key, target, params, reason, sess)
            return {
                "approval_required": True, "approval_id": record.get("id"), "status": "pending",
                "message": "该操作命中审批策略，已生成审批单，等待其他管理员批准后自动执行",
            }
        return fn()

    def send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        for key, value in getattr(self, "_extra_headers", []):
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > 2_000_000:
            raise ApiError("请求体过大", 413)
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError("JSON 格式错误") from exc

    def cookies(self) -> dict[str, str]:
        result = {}
        for header in self.headers.get_all("Cookie") or []:
            for part in header.split(";"):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    result[k.strip()] = v.strip()
        return result

    def session(self) -> dict[str, Any] | None:
        return get_session(self.cookies().get("panel_session"))

    def require_session(self) -> dict[str, Any]:
        sess = self.session()
        if not sess:
            raise ApiError("未登录或会话已过期", 401)
        return sess

    def require_csrf(self) -> dict[str, Any]:
        sess = self.require_session()
        token = self.headers.get("X-CSRF-Token") or self.headers.get("X-Csrf-Token")
        if not token or not secrets.compare_digest(token, sess["csrf_token"]):
            raise ApiError("CSRF 校验失败，请刷新页面后重试", 403)
        return sess

    def set_session_cookie(self, token: str) -> None:
        secure = "; Secure" if os.getenv("PANEL_COOKIE_SECURE") == "1" else ""
        header = f"panel_session={token}; HttpOnly; SameSite=Lax; Path=/ {secure}"
        self._extra_headers = getattr(self, "_extra_headers", []) + [("Set-Cookie", header)]

    def clear_session_cookie(self) -> None:
        header = "panel_session=; Max-Age=0; Path=/"
        self._extra_headers = getattr(self, "_extra_headers", []) + [("Set-Cookie", header)]

    def query(self) -> dict[str, str]:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        return {k: v[0] for k, v in qs.items()}

    def audit(self, sess: dict[str, Any] | None, action: str, target: str = "", status: str = "success", detail: str = "") -> None:
        audit(sess["user_id"] if sess else None, action, target, status, detail, self.client_ip)

    def run_api(self, action: str, target: str, sess: dict[str, Any] | None, fn):
        try:
            data = fn()
            self.audit(sess, action, target, "success")
            self.send_json(200, {"ok": True, "data": data})
        except ApiError as exc:
            self.audit(sess, action, target, "failed", str(exc))
            self.send_json(exc.status, {"ok": False, "error": str(exc)})
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError) as exc:
            self.audit(sess, action, target, "failed", str(exc))
            self.send_json(404, {"ok": False, "error": str(exc)})
        except PermissionError as exc:
            self.audit(sess, action, target, "failed", str(exc))
            self.send_json(403, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            self.audit(sess, action, target, "failed", str(exc))
            self.send_json(400, {"ok": False, "error": str(exc)})
        except CommandError as exc:
            detail = (exc.stderr or exc.stdout or str(exc)).strip()
            self.audit(sess, action, target, "failed", detail)
            self.send_json(502, {"ok": False, "error": detail or str(exc), "code": exc.code})
        except Exception as exc:  # pragma: no cover - defensive API boundary
            self.audit(sess, action, target, "error", str(exc))
            self.send_json(500, {"ok": False, "error": f"服务器内部错误: {exc}"})

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if self.ip_blocked():
            return
        if path == "/api/terminal/ws" and "websocket" in (self.headers.get("Upgrade") or "").lower():
            return self.handle_ws_terminal()
        if path.startswith("/api/"):
            return self.handle_get(path)
        return self.serve_static(path)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if self.ip_blocked():
            return
        if path == "/api/login":
            return self.handle_login()
        if path.startswith("/api/agent/"):
            return self.handle_agent(path)
        if not path.startswith("/api/"):
            self.send_error(404)
            return
        try:
            sess = self.require_csrf()
            if path not in {"/api/auth/2fa/verify", "/api/logout"}:
                # 虚拟主机用户（role=user）只能调用 /api/vhosts/*；其它写接口仍要求 write 权限
                if not (path.startswith("/api/vhosts") and security.can(sess, "vhost")):
                    security.require_permission(sess, "write")
            return self.handle_post(path, sess)
        except ApiError as exc:
            self.send_json(exc.status, {"ok": False, "error": str(exc)})
        except PermissionError as exc:
            self.send_json(403, {"ok": False, "error": str(exc)})

    def do_PUT(self) -> None:
        path = urlparse(self.path).path
        if self.ip_blocked():
            return
        if not path.startswith("/api/"):
            self.send_error(404)
            return
        try:
            sess = self.require_csrf()
            return self.handle_put(path, sess)
        except ApiError as exc:
            self.send_json(exc.status, {"ok": False, "error": str(exc)})

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path
        if self.ip_blocked():
            return
        if not path.startswith("/api/"):
            self.send_error(404)
            return
        try:
            sess = self.require_csrf()
            return self.handle_delete(path, sess)
        except ApiError as exc:
            self.send_json(exc.status, {"ok": False, "error": str(exc)})

    def vhost_quota(self, raw_id: str, sess: dict[str, Any]) -> dict[str, Any]:
        vid = int(raw_id or 0)
        if not hosts.owned_by(vid, sess):
            raise PermissionError("无权查看该虚拟主机")
        return hosts.quota_status(vid)

    def vhost_detail(self, raw_id: str, sess: dict[str, Any]) -> dict[str, Any]:
        vid = int(raw_id or 0)
        if not hosts.owned_by(vid, sess):
            raise PermissionError("无权查看该虚拟主机")
        return hosts.get_vhost(vid)

    def handle_ws_terminal(self) -> None:
        """WebSocket 终端：/api/terminal/ws（升级握手 + PTY 双向转发）。"""
        sess = self.session()
        if not sess:
            self.send_json(401, {"ok": False, "error": "未登录"})
            return
        if sess.get("totp_enabled") and not sess.get("totp_verified"):
            self.send_json(403, {"ok": False, "error": "请先完成两步验证"})
            return
        if not security.can(sess, "execute"):
            self.send_json(403, {"ok": False, "error": "当前角色无权使用终端"})
            return
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self.send_json(400, {"ok": False, "error": "缺少 Sec-WebSocket-Key"})
            return
        sock = self.connection
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {webterm.ws_accept(key)}\r\n\r\n"
        )
        try:
            sock.sendall(handshake.encode("ascii"))
        except OSError:
            return
        self.close_connection = True
        sid = secrets.token_hex(8)
        try:
            cols = int(self.headers.get("X-Term-Cols") or webterm.DEFAULT_COLS)
            rows = int(self.headers.get("X-Term-Rows") or webterm.DEFAULT_ROWS)
            term = webterm.create_session(sid, cols=cols, rows=rows)
        except Exception as exc:
            try:
                sock.sendall(webterm.ws_encode(1, f"\r\n[无法启动终端: {exc}]\r\n".encode("utf-8")))
                sock.sendall(webterm.ws_encode(8, b""))
            except OSError:
                pass
            return
        self.audit(sess, "terminal_ws", sid, "success", "WebSocket 终端已连接")
        buf = bytearray()
        try:
            sock.settimeout(0.05)
        except OSError:
            pass
        try:
            while True:
                chunk = None
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    chunk = None
                except OSError:
                    break
                if chunk == b"":
                    break
                if chunk:
                    buf.extend(chunk)
                    while True:
                        try:
                            frame = webterm.ws_decode(buf)
                        except ValueError:
                            frame = None
                            buf.clear()
                        if frame is None:
                            break
                        opcode, payload = frame
                        if opcode == 8:
                            raise SystemExit
                        if opcode == 9:
                            sock.sendall(webterm.ws_encode(10, payload))
                            continue
                        if opcode == 10:
                            continue
                        if opcode in (1, 2):
                            text = payload.decode("utf-8", "replace")
                            if text.startswith("{"):
                                try:
                                    msg = json.loads(text)
                                except ValueError:
                                    msg = None
                                if isinstance(msg, dict) and msg.get("type") == "resize":
                                    term.resize(int(msg.get("cols") or webterm.DEFAULT_COLS),
                                                int(msg.get("rows") or webterm.DEFAULT_ROWS))
                                    continue
                                if isinstance(msg, dict) and msg.get("type") == "input":
                                    term.write(str(msg.get("data", "")).encode("utf-8"))
                                    continue
                            term.write(payload)
                data = term.read(0.02)
                if data:
                    sock.sendall(webterm.ws_encode(2, data))
                elif not term.alive():
                    break
        except SystemExit:
            pass
        except OSError:
            pass
        finally:
            webterm.close_session(sid)
            try:
                sock.sendall(webterm.ws_encode(8, b""))
            except OSError:
                pass
            self.audit(sess, "terminal_ws", sid, "success", "WebSocket 终端已断开")

    def handle_agent(self, path: str) -> None:
        """节点 agent 端点：用共享令牌（X-Node-Token）鉴权，不走登录会话 / CSRF。"""
        data = self.read_json() if int(self.headers.get("Content-Length") or 0) else {}
        token = self.headers.get("X-Node-Token") or ""
        try:
            if not nodes.agent_enabled():
                self.send_json(403, {"ok": False, "error": "节点 agent 模式未启用（PANEL_NODE_AGENT=0）"})
                return
            if not hmac.compare_digest(token, nodes.agent_token()):
                self.send_json(403, {"ok": False, "error": "节点令牌无效"})
                return
            if path == "/api/agent/ping":
                result = nodes.agent_ping()
            elif path == "/api/agent/info":
                result = nodes.agent_info()
            elif path == "/api/agent/exec":
                result = nodes.agent_exec(str(data.get("command", "")), int(data.get("timeout") or 30))
            else:
                self.send_json(404, {"ok": False, "error": "接口不存在"})
                return
            self.send_json(200, {"ok": True, "data": result})
        except CommandError as exc:
            self.send_json(502, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})

    def handle_login(self) -> None:
        with Handler.login_lock:
            count, until = Handler.login_attempts.get(self.client_ip, (0, 0))
            if until > time.time():
                self.send_json(429, {"ok": False, "error": "失败次数过多，请 15 分钟后再试"})
                return
        data = self.read_json()
        user = authenticate(str(data.get("username", "")), str(data.get("password", "")))
        if not user:
            with Handler.login_lock:
                count, until = Handler.login_attempts.get(self.client_ip, (0, 0))
                count += 1
                Handler.login_attempts[self.client_ip] = (count, time.time() + 900 if count >= 5 else 0)
            audit(None, "login", str(data.get("username", "")), "failed", "用户名或密码错误", self.client_ip)
            self.send_json(401, {"ok": False, "error": "用户名或密码错误"})
            return
        with Handler.login_lock:
            Handler.login_attempts.pop(self.client_ip, None)
        two_factor = bool(user.get("totp_enabled"))
        sess = create_session(
            user, self.headers.get("User-Agent", ""), totp_verified=not two_factor,
        )
        self.set_session_cookie(sess["token"])
        audit(user["id"], "login", user["username"], "success",
              "等待 TOTP 验证" if two_factor else "", self.client_ip)
        self.send_json(200, {"ok": True, "data": {
            "username": user["username"], "csrf": sess["csrf"],
            "two_factor_required": two_factor,
        }})

    def handle_get(self, path: str) -> None:
        if path == "/api/health":
            self.send_json(200, {"ok": True, "data": {
                "status": "alive", "version": PANEL_VERSION, "time": time.time(),
            }})
            return
        try:
            sess = self.require_session()
        except ApiError as exc:
            self.send_json(exc.status, {"ok": False, "error": str(exc)})
            return
        if sess.get("totp_enabled") and not sess.get("totp_verified"):
            allowed = {"/api/me", "/api/csrf", "/api/security/2fa/status"}
            if path not in allowed:
                self.send_json(403, {"ok": False, "error": "请先完成两步验证"})
                return
        if sess.get("role") == "user":
            # 虚拟主机用户只开放自己的虚拟主机相关只读接口
            allowed_user = {"/api/me", "/api/csrf", "/api/vhosts", "/api/vhosts/detail", "/api/security/2fa/status"}
            if path not in allowed_user:
                self.send_json(403, {"ok": False, "error": "当前角色无权访问该接口"})
                return
        q = self.query()
        if path == "/api/users":
            def list_users_route():
                security.require_admin(sess)
                return {"items": list_users()}
            return self.run_api("user_list", "", sess, list_users_route)
        routes = {
            "/api/me": lambda: {
                "id": sess["user_id"],
                "username": sess["username"],
                "role": sess.get("role", "admin"),
                "permissions": sorted(security.role_permissions(sess.get("role", "admin"))),
            },
            "/api/csrf": lambda: {"csrf": sess["csrf_token"]},
            "/api/overview": lambda: self.monitor.snapshot() if self.monitor else {},
            "/api/monitor/history": lambda: {"history": list(self.monitor.history) if self.monitor else []},
            "/api/monitor/query": lambda: {"items": query_monitor(_float(q.get("start")), _float(q.get("end")), int(q.get("limit", "2000")))},
            "/api/files": lambda: files.list_directory(q.get("path")),
            "/api/files/read": lambda: files.read_file(q.get("path", "")),
            "/api/files/trash": lambda: {"items": files.list_trash()},
            "/api/sites": lambda: services.list_sites(),
            "/api/sites/config": lambda: {"name": q.get("name", ""), "content": nginx_config.site_path(q.get("name", "")).read_text(encoding="utf-8", errors="replace") if nginx_config.site_path(q.get("name", "")).exists() else ""},
            "/api/sites/backups": lambda: {"items": nginx_config.list_backups(q.get("name", ""))},
            "/api/backup/jobs": lambda: {"items": list_backup_jobs()},
            "/api/backup/runs": lambda: {"items": list_backup_runs(int(q.get("limit", "100")))},
            "/api/backup/reports": lambda: {"items": list_restore_reports(int(q.get("limit", "50")))},
            "/api/jobs": lambda: {"items": list_panel_jobs()},
            "/api/scheduler/health": lambda: scheduler.health(),
            "/api/jobs/runs": lambda: {"items": list_job_runs(int(q.get("limit", "100")), q.get("job_id"))},
            "/api/jobs/alerts": lambda: {"items": list_alerts(int(q.get("limit", "100")))},
            "/api/system/services": lambda: system_ops.service_status(q.get("name", "nginx")),
            "/api/system/processes": lambda: system_ops.process_list(int(q.get("limit", "50"))),
            "/api/system/service/logs": lambda: system_ops.service_logs(q.get("name", "nginx"), int(q.get("lines", "200"))),
            "/api/databases/status": lambda: database_ops.database_status(),
            "/api/firewall": lambda: services.firewall_status(),
            "/api/cron": lambda: services.cron_list(),
            "/api/backups": lambda: {"items": backups.list_backups(), "dir": str(BACKUP_DIR)},
            "/api/audit": lambda: {"items": list_audit(int(q.get("limit", "200")))},
            "/api/audit/export": lambda: {"export": True},
            "/api/security/info": lambda: {
                "role": sess.get("role", "admin"),
                "permissions": sorted(security.role_permissions(sess.get("role", "admin"))),
                "totp_enabled": bool(sess.get("totp_enabled")),
                "totp_verified": bool(sess.get("totp_verified")),
                "webhook_configured": notifications.webhook_configured(),
                "webhook_signing_configured": bool(os.getenv("PANEL_WEBHOOK_SECRET", "").strip()),
                "backup_encryption_configured": backup_crypto.key_configured(),
                "backup_key_rotation": backup_crypto.rotation_status(),
                "encryption_backend": backup_crypto.backend_name(),
                "im_channels": notifications.channels_summary(),
                "email": mailer.status_summary(),
                "ip_allowlist": ip_acl.status_for(self.effective_ip),
                "approval_policy": approvals_mod.policy_summary(),
                "offsite": offsite.status_summary(),
            },
            "/api/notifications/channels": lambda: {
                "webhook_configured": notifications.webhook_configured(),
                "webhook_signing_configured": bool(os.getenv("PANEL_WEBHOOK_SECRET", "").strip()),
                "im": notifications.channels_summary(),
                "email": mailer.status_summary(),
            },
            "/api/security/ip-allowlist": lambda: ip_acl.status_for(self.effective_ip),
            "/api/certs": lambda: {"items": certs.list_certs()},
            "/api/approvals": lambda: {"items": approvals_mod.history(int(q.get("limit", "100")), q.get("status") or None)},
            "/api/approvals/policy": lambda: approvals_mod.policy_summary(),
            "/api/transactions": lambda: {"items": list_change_tx(int(q.get("limit", "100")))},
            "/api/offsite/targets": lambda: {"items": offsite.list_targets(), "status": offsite.status_summary()},
            "/api/offsite/uploads": lambda: {"items": list_offsite_uploads(int(q.get("limit", "100")))},
            "/api/security/2fa/status": lambda: {
                "enabled": bool(sess.get("totp_enabled")),
                "verified": bool(sess.get("totp_verified")),
                "role": sess.get("role", "admin"),
            },
            "/api/terminal/history": lambda: {"items": list_command_history(int(q.get("limit", "100")))},
            "/api/terminal/sessions": lambda: {"items": webterm.list_sessions(), "max": webterm.MAX_SESSIONS,
                                               "idle_timeout": webterm.IDLE_TIMEOUT},
            "/api/acme/status": lambda: {
                "meta": acme.list_meta(), "due": acme.renew_due(), "pending": acme.list_pending(),
                "directory": acme.default_directory(), "staging": acme.LE_STAGING,
                "production": acme.LE_PRODUCTION, "openssl": bool(acme.openssl_bin()),
                "account_key": acme.account_key_path().exists(),
            },
            "/api/docker/info": lambda: docker_ops.version_info(),
            "/api/docker/containers": lambda: {"items": docker_ops.containers(q.get("all", "1") != "0")},
            "/api/docker/containers/logs": lambda: docker_ops.container_logs(q.get("id", ""), int(q.get("tail", "200"))),
            "/api/docker/images": lambda: {"items": docker_ops.images()},
            "/api/docker/compose": lambda: {"items": docker_ops.list_compose()},
            "/api/docker/compose/config": lambda: docker_ops.read_compose(q.get("name", "")),
            "/api/docker/compose/ps": lambda: docker_ops.compose_ps(q.get("name", "")),
            "/api/docker/compose/logs": lambda: docker_ops.compose_logs(q.get("name", ""), int(q.get("tail", "200"))),
            "/api/store/catalog": lambda: {"items": store.catalog(), "installed": store.installed_status(),
                                           "apt": store.apt_available()},
            "/api/store/jobs": lambda: {"items": store.list_jobs(int(q.get("limit", "50")))},
            "/api/store/job": lambda: store.get_job(int(q.get("id", "0"))) or {},
            "/api/vhosts": lambda: {
                "items": hosts.list_vhosts(None if sess.get("role") in {"admin", "operator"} else sess["user_id"]),
                "max_per_user": hosts.max_vhosts_per_user(),
                "can_manage_all": sess.get("role") in {"admin", "operator"},
            },
            "/api/vhosts/detail": lambda: self.vhost_detail(q.get("id", "0"), sess),
            "/api/vhosts/quota": lambda: self.vhost_quota(q.get("id", "0"), sess),
            "/api/updates/check": lambda: updater.check_update(),
            "/api/updates/history": lambda: {"items": updater.update_history(int(q.get("limit", "30")))},
            "/api/nodes": lambda: {"items": nodes.list_nodes()},
            "/api/nodes/agent": lambda: {
                "token": nodes.agent_token() if sess.get("role") == "admin" else "",
                "enabled": nodes.agent_enabled(), "port": PORT,
            },
        }
        if path == "/api/files/download":
            return self.download_file(q.get("path", ""), sess)
        if path == "/api/backups/download":
            return self.download_backup(q.get("filename", ""), sess)
        if path == "/api/monitor/export":
            return self.export_monitor(q, sess)
        if path == "/api/terminal/download":
            return self.download_command(q.get("id", ""), sess)
        if path == "/api/jobs/download":
            return self.download_job_run(q.get("id", ""), sess)
        if path == "/api/audit/export":
            return self.export_audit(q, sess)
        if path == "/api/backup/verify":
            return self.run_api("backup_verify", q.get("filename", ""), sess,
                                lambda: backup_ops.verify_backup(q.get("filename", "")))
        fn = routes.get(path)
        if not fn:
            self.send_json(404, {"ok": False, "error": "接口不存在"})
            return
        self.run_api(path, q.get("path", ""), sess, fn)

    def handle_post(self, path: str, sess: dict) -> None:
        q = self.query()
        if path == "/api/files/upload":
            return self.upload_file(q.get("path", ""), sess)
        data = self.read_json()
        if path == "/api/auth/2fa/verify":
            from .security import verify_totp
            if not sess.get("totp_enabled"):
                self.send_json(400, {"ok": False, "error": "当前账号未启用 2FA"})
                return
            if not verify_totp(get_user_security(sess["user_id"]).get("totp_secret", ""), str(data.get("code", ""))):
                self.audit(sess, "2fa_verify", sess.get("username", ""), "failed", "动态码无效")
                self.send_json(401, {"ok": False, "error": "动态码无效或已过期"})
                return
            set_session_totp_verified(sess["token"], True)
            sess["totp_verified"] = 1
            self.audit(sess, "2fa_verify", sess.get("username", ""), "success", "")
            self.send_json(200, {"ok": True, "data": {"verified": True}})
            return
        if path == "/api/security/2fa/setup":
            def setup_2fa():
                security.require_admin(sess)
                from .security import setup_totp
                return setup_totp(sess["user_id"])
            return self.run_api("2fa_setup", sess.get("username", ""), sess, setup_2fa)
        if path == "/api/security/2fa/enable":
            def enable_2fa():
                security.require_admin(sess)
                from .security import enable_totp
                return enable_totp(sess["user_id"], str(data.get("code", "")))
            return self.run_api("2fa_enable", sess.get("username", ""), sess, enable_2fa)
        if path == "/api/security/2fa/disable":
            def disable_2fa():
                security.require_admin(sess)
                from .security import disable_totp
                return disable_totp(sess["user_id"], str(data.get("code", "")))
            return self.run_api("2fa_disable", sess.get("username", ""), sess, disable_2fa)
        if path == "/api/notifications/test":
            def test_notify():
                security.require_admin(sess)
                return notifications.dispatch(
                    "Server Panel 测试通知", "这是一条本地面板发出的测试消息。", "info", "test",
                )
            return self.run_api("notification_test", "dispatch", sess, test_notify)
        if path == "/api/certs/generate":
            def cert_generate():
                domains = data.get("domains") or []
                if isinstance(domains, str):
                    domains = [x.strip() for x in domains.replace(",", " ").split() if x.strip()]
                return certs.generate_self_signed(str(data.get("name", "")), domains, int(data.get("days", 365) or 365))
            return self.run_api("cert_generate", str(data.get("name", "")), sess, cert_generate)
        if path == "/api/certs/import":
            return self.run_api("cert_import", str(data.get("name", "")), sess,
                                lambda: certs.import_cert(str(data.get("name", "")), str(data.get("cert", "")), str(data.get("key", ""))))
        if path == "/api/certs/delete":
            def cert_delete():
                security.require_admin(sess)
                return certs.delete_cert(str(data.get("name", "")))
            return self.run_api("cert_delete", str(data.get("name", "")), sess, cert_delete)
        if path == "/api/security/ip-allowlist/save":
            def save_ip_allowlist():
                security.require_admin(sess)
                entries = data.get("entries") or []
                if isinstance(entries, str):
                    entries = [x.strip() for x in entries.replace(",", "\n").splitlines() if x.strip()]
                return ip_acl.save_config(bool(data.get("enabled")), entries, self.effective_ip)
            return self.run_api("ip_allowlist_save", "allowlist", sess, save_ip_allowlist)
        if path == "/api/approvals/approve":
            def approve_route():
                security.require_admin(sess)
                return approvals_mod.approve(int(data.get("id", 0)), sess, str(data.get("note", "")))
            return self.run_api("approval_approve", str(data.get("id", "")), sess, approve_route)
        if path == "/api/approvals/reject":
            def reject_route():
                security.require_admin(sess)
                return approvals_mod.reject(int(data.get("id", 0)), sess, str(data.get("note", "")))
            return self.run_api("approval_reject", str(data.get("id", "")), sess, reject_route)
        if path == "/api/approvals/cancel":
            return self.run_api("approval_cancel", str(data.get("id", "")), sess,
                                lambda: approvals_mod.cancel(int(data.get("id", 0)), sess))
        if path == "/api/approvals/policy":
            def policy_route():
                security.require_admin(sess)
                return {"actions": approvals_mod.set_policy(data.get("actions", []))}
            return self.run_api("approval_policy", "policy", sess, policy_route)
        if path == "/api/transactions/rollback":
            def rollback_route():
                security.require_admin(sess)
                return change_tx.manual_rollback(int(data.get("id", 0)), sess)
            return self.run_api("tx_rollback", str(data.get("id", "")), sess, rollback_route)
        if path == "/api/offsite/targets/save":
            def offsite_save():
                security.require_admin(sess)
                target_id = int(data["id"]) if data.get("id") else None
                return offsite.save_target(str(data.get("name", "")), str(data.get("type", "dir")),
                                           data.get("config") or {}, bool(data.get("enabled", True)), target_id)
            return self.run_api("offsite_target_save", str(data.get("name", "")), sess, offsite_save)
        if path == "/api/offsite/targets/delete":
            def offsite_delete():
                security.require_admin(sess)
                return offsite.delete_target(int(data.get("id", 0)))
            return self.run_api("offsite_target_delete", str(data.get("id", "")), sess, offsite_delete)
        if path == "/api/offsite/targets/test":
            return self.run_api("offsite_target_test", str(data.get("id", "")), sess,
                                lambda: offsite.test_target(int(data.get("id", 0))))
        if path == "/api/offsite/upload":
            return self.run_api("offsite_upload", str(data.get("filename", "")), sess,
                                lambda: offsite.upload_backup(str(data.get("filename", "")), int(data.get("target_id", 0)),
                                                              bool(data.get("encrypt", False)), sess))
        if path == "/api/users/create":
            def create_user_route():
                security.require_admin(sess)
                user_id = create_user(
                    str(data.get("username", "")),
                    str(data.get("password", "")),
                    str(data.get("role", "viewer")),
                )
                return {"id": user_id}
            return self.run_api("user_create", str(data.get("username", "")), sess, create_user_route)
        if path == "/api/users/password":
            def password_route():
                security.require_admin(sess)
                target_id = int(data.get("id", 0))
                keep_token = sess.get("token") if target_id == sess.get("user_id") else None
                set_user_password(target_id, str(data.get("password", "")), keep_token)
                return {"ok": True}
            return self.run_api("user_password_reset", str(data.get("id", "")), sess, password_route)
        if path == "/api/users/role":
            def role_route():
                security.require_admin(sess)
                target_id = int(data.get("id", 0))
                role = str(data.get("role", ""))
                if target_id == sess.get("user_id") and role != "admin":
                    raise PermissionError("不能降低当前登录账号的管理员角色")
                set_user_role(target_id, role)
                return {"ok": True}
            return self.run_api("user_role_change", str(data.get("id", "")), sess, role_route)
        if path == "/api/users/enabled":
            def enabled_route():
                security.require_admin(sess)
                target_id = int(data.get("id", 0))
                enabled = bool(data.get("enabled"))
                if target_id == sess.get("user_id") and not enabled:
                    raise PermissionError("不能停用当前登录账号")
                set_user_enabled(target_id, enabled)
                return {"ok": True}
            return self.run_api("user_enabled_change", str(data.get("id", "")), sess, enabled_route)
        if path == "/api/users/delete":
            def delete_user_route():
                security.require_admin(sess)
                target_id = int(data.get("id", 0))
                if target_id == sess.get("user_id"):
                    raise PermissionError("不能删除当前登录账号")
                delete_user(target_id)
                return {"ok": True}
            return self.run_api("user_delete", str(data.get("id", "")), sess, delete_user_route)
        if path == "/api/logout":
            delete_session(self.cookies().get("panel_session"))
            self.clear_session_cookie()
            self.audit(sess, "logout")
            self.send_json(200, {"ok": True})
            return
        if path == "/api/files/write":
            return self.run_api("file_write", data.get("path", ""), sess, lambda: files.write_file(data["path"], data.get("content", "")))
        if path == "/api/files/mkdir":
            return self.run_api("file_mkdir", data.get("path", ""), sess, lambda: files.make_directory(data["path"]))
        if path == "/api/files/delete":
            return self.run_api("file_trash", data.get("path", ""), sess, lambda: files.delete_path(data["path"]))
        if path == "/api/files/move":
            return self.run_api("file_move", data.get("source", ""), sess, lambda: files.move_path(data["source"], data["target"]))
        if path == "/api/files/copy":
            return self.run_api("file_copy", data.get("source", ""), sess, lambda: files.copy_path(data["source"], data["target"]))
        if path == "/api/files/chmod":
            return self.run_api("file_chmod", data.get("path", ""), sess, lambda: files.chmod_path(data["path"], data["mode"]))
        if path == "/api/files/archive":
            return self.run_api("file_archive", data.get("archive_name", ""), sess, lambda: files.archive_paths(data.get("paths", []), data.get("archive_name", "archive.zip")))
        if path == "/api/files/extract":
            return self.run_api("file_extract", data.get("archive", ""), sess, lambda: files.extract_archive(data["archive"], data.get("destination", "")))
        if path == "/api/files/trash/restore":
            return self.run_api("file_restore", data.get("id", ""), sess, lambda: files.restore_trash(data["id"]))
        if path == "/api/files/trash/delete":
            return self.run_api("file_trash_purge", data.get("id", ""), sess, lambda: files.permanent_delete_trash(data["id"]))
        if path == "/api/files/upload":
            return self.upload_file(q.get("path", ""), sess)
        if path == "/api/terminal/exec":
            if not ENABLE_COMMAND_EXEC:
                self.send_json(403, {"ok": False, "error": "命令执行已禁用"})
                return
            command = str(data.get("command", ""))
            timeout = min(int(data.get("timeout", 30)), 120)

            def execute_command() -> dict[str, Any]:
                started = time.perf_counter()
                try:
                    command_policy.validate(command)
                except Exception as exc:
                    add_command_history(sess["user_id"], command, -1, "", str(exc), int((time.perf_counter() - started) * 1000), self.client_ip)
                    raise
                result = run_shell(command, timeout)
                add_command_history(
                    sess["user_id"], command, result["code"], result.get("stdout", ""),
                    result.get("stderr", ""), int((time.perf_counter() - started) * 1000), self.client_ip,
                )
                return result

            return self.run_api("terminal_exec", command[:200], sess,
                                lambda: self.gated(sess, "terminal_exec", command[:120],
                                                   {"command": command, "timeout": timeout, "ip": self.client_ip},
                                                   "命令执行", execute_command))
        if path == "/api/sites/create":
            return self.run_api("site_create", data.get("name", ""), sess, lambda: services.create_site(data["name"], data.get("domain", ""), data.get("root", ""), user=sess))
        if path == "/api/sites/enable":
            return self.run_api("site_enable", data.get("name", ""), sess, lambda: services.set_site_enabled(data["name"], True, user=sess))
        if path == "/api/sites/disable":
            return self.run_api("site_disable", data.get("name", ""), sess, lambda: services.set_site_enabled(data["name"], False, user=sess))
        if path == "/api/sites/delete":
            return self.run_api("site_delete", data.get("name", ""), sess, lambda: services.delete_site(data["name"], user=sess))
        if path == "/api/sites/reload":
            return self.run_api("site_reload", "nginx", sess,
                                lambda: self.gated(sess, "nginx_reload", "nginx", {}, "Nginx 重载",
                                                   lambda: services.nginx_reload(user=sess)))
        if path == "/api/sites/template":
            def site_template():
                allow_ips = data.get("allow_ips") or []
                if isinstance(allow_ips, str):
                    allow_ips = [x.strip() for x in allow_ips.replace(",", " ").split() if x.strip()]
                return nginx_config.render_template(
                    data.get("name", ""), data.get("domain", ""), data.get("root", ""), data.get("upstream", ""),
                    bool(data.get("cache", True)), bool(data.get("rate_limit", True)), bool(data.get("security_headers", True)),
                    bool(data.get("https", False)), str(data.get("cert_name", "")),
                    bool(data.get("redirect_https", True)), allow_ips,
                )
            return self.run_api("site_template", data.get("name", ""), sess, site_template)
        if path == "/api/sites/diff":
            def site_diff():
                name = data.get('name', '')
                current = nginx_config.site_path(name).read_text(encoding='utf-8', errors='replace') if nginx_config.site_path(name).exists() else ''
                return {'diff': nginx_config.diff_config(current, data.get('content', ''))}
            return self.run_api("site_diff", data.get("name", ""), sess, site_diff)
        if path == "/api/sites/save":
            def save_site():
                result = nginx_config.save_config(data.get("name", ""), data.get("content", ""))
                if data.get("rate_limit", True):
                    result["rate_zone"] = nginx_config.ensure_rate_limit_zone()
                return result
            return self.run_api("site_save", data.get("name", ""), sess, save_site)
        if path == "/api/sites/rollback":
            return self.run_api("site_rollback", data.get("name", ""), sess,
                                lambda: nginx_config.rollback_config(data.get("name", ""), data.get("backup", "")))
        if path == "/api/firewall/action":
            params = {"action": data.get("action", ""), "rule": data.get("rule", ""),
                      "confirm_enable": bool(data.get("confirm_enable"))}
            return self.run_api("firewall", data.get("action", ""), sess,
                                lambda: self.gated(sess, "firewall", f"{params['action']} {params['rule']}".strip(), params,
                                                   "防火墙变更",
                                                   lambda: services.firewall_rule(params["action"], params["rule"], params["confirm_enable"], user=sess)))
        if path == "/api/cron/add":
            params = {"op": "add", "schedule": data.get("schedule", ""), "command": data.get("command", "")}
            return self.run_api("cron_add", data.get("schedule", ""), sess,
                                lambda: self.gated(sess, "cron_change", params["schedule"][:120], params, "添加系统计划任务",
                                                   lambda: services.cron_add(params["schedule"], params["command"], user=sess)))
        if path == "/api/cron/delete":
            params = {"op": "delete", "index": int(data["index"])}
            return self.run_api("cron_delete", str(data.get("index", "")), sess,
                                lambda: self.gated(sess, "cron_change", f"index={params['index']}", params, "删除系统计划任务",
                                                   lambda: services.cron_delete(int(data["index"]), user=sess)))
        if path == "/api/backups/create-files":
            def create_files():
                result = backups.create_files_backup(data.get("paths", []), data.get("note", ""))
                if data.get("encrypt"):
                    if not backup_crypto.key_configured():
                        raise ValueError("未设置 PANEL_BACKUP_KEY，不能加密备份")
                    encrypted = backup_crypto.encrypt_file(BACKUP_DIR / result["filename"])
                    update_backup_file(result["filename"], encrypted["filename"], encrypted["size"], encrypted["key_id"])
                    result["filename"] = encrypted["filename"]
                    result["encrypted"] = True
                    result["encryption_key_id"] = encrypted["key_id"]
                return result
            return self.run_api("backup_files", ",".join(data.get("paths", [])), sess, create_files)
        if path == "/api/backups/create-database":
            def create_database():
                result = backups.create_database_backup()
                if data.get("encrypt"):
                    if not backup_crypto.key_configured():
                        raise ValueError("未设置 PANEL_BACKUP_KEY，不能加密备份")
                    encrypted = backup_crypto.encrypt_file(BACKUP_DIR / result["filename"])
                    update_backup_file(result["filename"], encrypted["filename"], encrypted["size"], encrypted["key_id"])
                    result["filename"] = encrypted["filename"]
                    result["encrypted"] = True
                return result
            return self.run_api("backup_database", "panel.db", sess, create_database)
            return self.run_api("backup_database", "panel.db", sess, lambda: backups.create_database_backup())
        if path == "/api/backups/delete":
            return self.run_api("backup_delete", data.get("filename", ""), sess, lambda: backups.delete_backup(data["filename"]))
        if path == "/api/backup/jobs/save":
            job = {
                "name": data.get("name", ""), "kind": data.get("kind", "files"),
                "paths": json.dumps(data.get("paths", []), ensure_ascii=False),
                "schedule_type": data.get("schedule_type", "interval"),
                "schedule_value": data.get("schedule_value", 3600),
                "retention": data.get("retention", 7),
                "retention_days": data.get("retention_days", 0),
                "retention_weekly": data.get("retention_weekly", 0),
                "retention_monthly": data.get("retention_monthly", 0),
                "missed_policy": data.get("missed_policy", "run_once"),
                "max_catchup": data.get("max_catchup", 3),
                "timezone": data.get("timezone", ""),
                "enabled": bool(data.get("enabled", True)),
                "encrypted": bool(data.get("encrypted", False)),
                "encryption_key_id": backup_crypto.key_id() if data.get("encrypted") else "",
                "offsite_target_id": data.get("offsite_target_id") or None,
            }
            def save_backup_job():
                if job["encrypted"] and not backup_crypto.key_configured():
                    raise ValueError("启用加密前必须配置 PANEL_BACKUP_KEY")
                return {"id": upsert_backup_job(job, data.get("id"))}
            return self.run_api("backup_job_save", job["name"], sess, save_backup_job)
        if path == "/api/backup/jobs/toggle":
            return self.run_api("backup_job_toggle", str(data.get("id", "")), sess,
                                lambda: (set_backup_job_enabled(int(data["id"]), bool(data.get("enabled"))), {"ok": True}))
        if path == "/api/backup/jobs/run":
            return self.run_api("backup_job_run", str(data.get("id", "")), sess,
                                lambda: scheduler.run_manual_backup_job(int(data["id"])))
        if path == "/api/backup/jobs/delete":
            return self.run_api("backup_job_delete", str(data.get("id", "")), sess,
                                lambda: delete_backup_job(int(data["id"])))
        if path == "/api/backup/inspect":
            return self.run_api("backup_inspect", "all", sess, lambda: backup_ops.inspect_backups())
        if path == "/api/backup/drill":
            return self.run_api("backup_drill", data.get("filename", ""), sess,
                                lambda: backup_ops.drill_backup(data.get("filename", "")))
        if path == "/api/backup/rotate-key":
            def rotate_key():
                security.require_admin(sess)
                filename = str(data.get("filename", ""))
                source = BACKUP_DIR / filename
                if not source.name.endswith(".enc") or not source.exists():
                    raise ValueError("只能重加密已存在的 .enc 备份文件")
                result = backup_crypto.reencrypt_file(source)
                update_backup_file(filename, result["filename"], result["size"], result["key_id"])
                return result
            return self.run_api("backup_key_rotate", data.get("filename", ""), sess, rotate_key)
        if path == "/api/backup/restore-preview":
            return self.run_api("backup_restore_preview", data.get("filename", ""), sess,
                                lambda: backup_ops.preview_restore_files(
                                    data["filename"], data.get("destination", ""),
                                    int(data.get("limit", 500)),
                                ))
        if path == "/api/backup/restore-files":
            return self.run_api("backup_restore_files", data.get("filename", ""), sess,
                                lambda: self.gated(sess, "restore_files", str(data.get("filename", "")),
                                                   {"filename": data.get("filename", ""), "destination": data.get("destination", "")},
                                                   "恢复文件备份",
                                                   lambda: backup_ops.restore_files_backup(data["filename"], data.get("destination", ""), user=sess)))
        if path == "/api/backup/restore-database":
            return self.run_api("backup_restore_database", data.get("filename", ""), sess,
                                lambda: backup_ops.prepare_database_restore(
                                    data["filename"], bool(data.get("create_current_backup", True)),
                                ))
        if path == "/api/backup/restore-database-auto":
            return self.run_api("backup_restore_database_auto", data.get("filename", ""), sess,
                                lambda: self.gated(sess, "restore_database", str(data.get("filename", "")),
                                                   {"engine": "sqlite", "filename": data.get("filename", "")},
                                                   "SQLite 在线自动恢复",
                                                   lambda: backup_ops.automatic_restore_sqlite(data["filename"], user=sess)))
        if path == "/api/jobs/save":
            job = {
                "name": data.get("name", ""), "command": data.get("command", ""),
                "schedule_type": data.get("schedule_type", "manual"),
                "schedule_value": data.get("schedule_value", 3600),
                "timezone": data.get("timezone", ""),
                "timeout_seconds": data.get("timeout_seconds", 30),
                "retries": data.get("retries", 0), "enabled": bool(data.get("enabled", False)),
                "missed_policy": data.get("missed_policy", "run_once"),
                "max_catchup": data.get("max_catchup", 3),
            }
            return self.run_api("panel_job_save", job["name"], sess,
                                lambda: {"id": upsert_panel_job(job, data.get("id"))})
        if path == "/api/jobs/run":
            return self.run_api("panel_job_run", str(data.get("id", "")), sess,
                                lambda: scheduler.run_manual_panel_job(int(data["id"])))
        if path == "/api/jobs/delete":
            return self.run_api("panel_job_delete", str(data.get("id", "")), sess,
                                lambda: delete_panel_job(int(data["id"])))
        if path == "/api/system/service/action":
            params = {"name": data.get("name", ""), "action": data.get("action", "")}
            return self.run_api("system_service_action", f"{params['name']}:{params['action']}", sess,
                                lambda: self.gated(sess, "service_action", f"{params['name']}:{params['action']}", params,
                                                   "systemd 服务操作",
                                                   lambda: system_ops.service_action(
                                                       params["name"], params["action"], bool(data.get("confirm", False)), user=sess)))
        if path == "/api/databases/backup":
            return self.run_api("database_backup", f"{data.get('kind','')}:{data.get('database','')}", sess,
                                lambda: database_ops.backup_database(
                                    data.get("kind", ""), data.get("database", ""),
                                    data.get("host", "127.0.0.1"), int(data.get("port") or 0),
                                    data.get("user", ""), data.get("password", ""), actor=sess))
        if path == "/api/databases/test":
            return self.run_api("database_test", f"{data.get('kind','')}:{data.get('host','')}", sess,
                                lambda: database_ops.test_connection(
                                    data.get("kind", ""), data.get("host", "127.0.0.1"),
                                    int(data.get("port") or 0), data.get("user", ""),
                                    data.get("password", ""), data.get("database", ""),
                                ))
        if path == "/api/databases/restore-plan":
            return self.run_api("database_restore_plan", data.get("filename", ""), sess,
                                lambda: database_ops.restore_plan(
                                    data.get("kind", ""), data.get("filename", ""),
                                    data.get("database", ""), data.get("host", "127.0.0.1"),
                                    int(data.get("port") or 0), data.get("user", ""),
                                ))
        if path == "/api/databases/restore-auto":
            def restore_auto():
                security.require_admin(sess)
                return database_ops.automatic_restore(
                    data.get("kind", ""), data.get("filename", ""), data.get("database", ""),
                    data.get("host", "127.0.0.1"), int(data.get("port") or 0),
                    data.get("user", ""), data.get("password", ""), actor=sess,
                )
            return self.run_api("database_restore_auto", f"{data.get('kind','')}:{data.get('database','')}", sess, restore_auto)
        if path == "/api/system/process/kill":
            params = {"pid": int(data.get("pid", 0)), "signal": data.get("signal", "TERM")}
            return self.run_api("system_process_kill", str(params["pid"]), sess,
                                lambda: self.gated(sess, "process_kill", f"pid={params['pid']}", params,
                                                   "终止进程",
                                                   lambda: system_ops.kill_process(
                                                       params["pid"], params["signal"], bool(data.get("confirm", False)),
                                                   )))
        if path == "/api/acme/issue":
            def acme_issue():
                domains = data.get("domains") or []
                if isinstance(domains, str):
                    domains = [x.strip() for x in domains.replace(",", " ").split() if x.strip()]
                directory = acme.LE_STAGING if data.get("staging") else (data.get("directory") or None)
                challenge = str(data.get("challenge") or "http-01")
                dns_hook = str(data.get("dns_hook") or "").strip() or (os.getenv("PANEL_ACME_DNS_HOOK") or "").strip() or None
                return acme.issue_certificate(
                    str(data.get("name", "")), domains, str(data.get("webroot", "")),
                    email=str(data.get("email", "")), directory=directory, challenge=challenge,
                    dns_hook=dns_hook,
                )
            return self.run_api("acme_issue", str(data.get("name", "")), sess, acme_issue)
        if path == "/api/acme/dns/prepare":
            def acme_dns_prepare():
                domains = data.get("domains") or []
                if isinstance(domains, str):
                    domains = [x.strip() for x in domains.replace(",", " ").split() if x.strip()]
                directory = acme.LE_STAGING if data.get("staging") else (data.get("directory") or None)
                return acme.prepare_dns01(str(data.get("name", "")), domains,
                                          email=str(data.get("email", "")), directory=directory)
            return self.run_api("acme_dns_prepare", str(data.get("name", "")), sess, acme_dns_prepare)
        if path == "/api/acme/dns/complete":
            def acme_dns_complete():
                return acme.complete_dns01(str(data.get("name", "")),
                                           wait_timeout=float(data.get("wait_timeout") or 0))
            return self.run_api("acme_dns_complete", str(data.get("name", "")), sess, acme_dns_complete)
        if path == "/api/acme/renew":
            def acme_renew():
                name = str(data.get("name", "")).strip()
                if name:
                    meta = acme.load_meta(name) or {}
                    if not meta:
                        raise ValueError("该证书不是 ACME 证书（缺少签发元数据）")
                    res = acme.issue_certificate(name, meta.get("domains") or [], meta.get("webroot") or "",
                                                 email=meta.get("email") or "", directory=meta.get("directory") or None)
                    return {"results": [{"name": name, "status": "renewed", "days_left": res["cert"].get("days_left")}]}
                return {"results": acme.renew_all(force=bool(data.get("force")))}
            return self.run_api("acme_renew", str(data.get("name", "") or "all"), sess, acme_renew)
        if path == "/api/docker/container/action":
            return self.run_api("docker_container_action", str(data.get("id", "")), sess,
                                lambda: docker_ops.container_action(str(data.get("id", "")), str(data.get("action", "")), user=sess))
        if path == "/api/docker/image/pull":
            return self.run_api("docker_pull", str(data.get("ref", "")), sess,
                                lambda: docker_ops.pull_image(str(data.get("ref", "")), user=sess))
        if path == "/api/docker/image/remove":
            return self.run_api("docker_image_remove", str(data.get("ref", "")), sess,
                                lambda: docker_ops.remove_image(str(data.get("ref", "")), user=sess))
        if path == "/api/docker/prune":
            return self.run_api("docker_prune", "images", sess, lambda: docker_ops.prune_images(user=sess))
        if path == "/api/docker/compose/save":
            return self.run_api("compose_save", str(data.get("name", "")), sess,
                                lambda: docker_ops.save_compose(str(data.get("name", "")), str(data.get("content", ""))))
        if path == "/api/docker/compose/up":
            return self.run_api("compose_up", str(data.get("name", "")), sess,
                                lambda: docker_ops.compose_up(str(data.get("name", "")), user=sess))
        if path == "/api/docker/compose/down":
            return self.run_api("compose_down", str(data.get("name", "")), sess,
                                lambda: docker_ops.compose_down(str(data.get("name", "")), user=sess))
        if path == "/api/store/install":
            return self.run_api("store_install", str(data.get("software", "")), sess,
                                lambda: store.install(str(data.get("software", "")), data.get("version") or None, user=sess))
        if path == "/api/store/uninstall":
            return self.run_api("store_uninstall", str(data.get("software", "")), sess,
                                lambda: store.uninstall(str(data.get("software", "")), data.get("version") or None, user=sess))
        if path == "/api/vhosts/create":
            def vhost_create():
                if sess.get("role") == "user":
                    owner = {"user_id": sess["user_id"], "username": sess.get("username", "")}
                else:
                    owner = None
                    for u in list_users():
                        if data.get("owner_id") and int(u["id"]) == int(data["owner_id"]):
                            owner = {"user_id": u["id"], "username": u["username"]}
                            break
                        if data.get("owner_username") and u["username"] == data["owner_username"]:
                            owner = {"user_id": u["id"], "username": u["username"]}
                            break
                    if not owner:
                        raise ValueError("请指定归属用户（owner_id 或 owner_username）")
                return hosts.create_vhost(str(data.get("name", "")), str(data.get("domain", "")), owner=owner,
                                          php_version=str(data.get("php_version", "")),
                                          quota_mb=int(data.get("quota_mb") or 1024), note=str(data.get("note", "")))
            return self.run_api("vhost_create", str(data.get("name", "")), sess, vhost_create)
        if path in {"/api/vhosts/suspend", "/api/vhosts/resume", "/api/vhosts/delete", "/api/vhosts/quota"}:
            vid = int(data.get("id") or 0)
            if not hosts.owned_by(vid, sess):
                self.send_json(403, {"ok": False, "error": "无权操作该虚拟主机"})
                return
            if path == "/api/vhosts/suspend":
                return self.run_api("vhost_suspend", str(vid), sess, lambda: hosts.suspend_vhost(vid, user=sess))
            if path == "/api/vhosts/resume":
                return self.run_api("vhost_resume", str(vid), sess, lambda: hosts.resume_vhost(vid, user=sess))
            if path == "/api/vhosts/quota":
                return self.run_api("vhost_quota", str(vid), sess,
                                    lambda: hosts.update_quota(vid, int(data.get("quota_mb") or 1024)))
            return self.run_api("vhost_delete", str(vid), sess,
                                lambda: hosts.delete_vhost(vid, bool(data.get("remove_files")), user=sess))
        if path == "/api/updates/apply":
            def apply_update():
                security.require_admin(sess)
                release = updater.check_update()
                return updater.apply_update(release, username=str(sess.get("username", "")))
            return self.run_api("update_apply", "latest", sess, apply_update)
        if path == "/api/nodes/add":
            def node_add():
                security.require_admin(sess)
                return nodes.add_node(str(data.get("name", "")), str(data.get("host", "")),
                                      int(data.get("port") or 8787), str(data.get("mode") or "agent"),
                                      str(data.get("token", "")), str(data.get("ssh_user", "")),
                                      int(data.get("ssh_port") or 22))
            return self.run_api("node_add", str(data.get("name", "")), sess, node_add)
        if path == "/api/nodes/delete":
            def node_delete():
                security.require_admin(sess)
                return nodes.delete_node(int(data.get("id") or 0))
            return self.run_api("node_delete", str(data.get("id", "")), sess, node_delete)
        if path == "/api/nodes/test":
            def node_test():
                return nodes.ping_node(nodes.get_node(int(data.get("id") or 0)))
            return self.run_api("node_test", str(data.get("id", "")), sess, node_test)
        if path == "/api/nodes/exec":
            def node_exec():
                node = nodes.get_node(int(data.get("id") or 0))
                result = nodes.exec_node(node, str(data.get("command", "")), int(data.get("timeout") or 30))
                add_command_history(sess["user_id"], f"[{node['name']}] {data.get('command', '')}",
                                    int(result.get("code") or 0), result.get("stdout", ""),
                                    result.get("stderr", ""), 0, self.client_ip)
                return result
            return self.run_api("node_exec", str(data.get("id", "")), sess, node_exec)
        if path == "/api/nodes/batch":
            def node_batch():
                security.require_admin(sess)
                return nodes.batch_exec(str(data.get("command", "")), data.get("node_ids") or None,
                                        int(data.get("timeout") or 30))
            return self.run_api("node_batch", str(data.get("command", ""))[:120], sess, node_batch)
        if path == "/api/nodes/agent/rotate":
            def rotate_token():
                security.require_admin(sess)
                from .db import set_setting

                token = secrets.token_urlsafe(24)
                set_setting(nodes.NODE_TOKEN_SETTING, token)
                return {"token": token}
            return self.run_api("node_token_rotate", "agent", sess, rotate_token)

        self.send_json(404, {"ok": False, "error": "接口不存在"})

    def handle_put(self, path: str, sess: dict) -> None:
        if path != "/api/files/upload":
            self.send_json(404, {"ok": False, "error": "接口不存在"})
            return
        self.upload_file(self.query().get("path", ""), sess)

    def handle_delete(self, path: str, sess: dict) -> None:
        data = self.read_json() if int(self.headers.get("Content-Length") or 0) else {}
        if path == "/api/files/delete":
            return self.run_api("file_delete", data.get("path", ""), sess, lambda: files.delete_path(data["path"]))
        if path == "/api/backups/delete":
            return self.run_api("backup_delete", data.get("filename", ""), sess, lambda: backups.delete_backup(data["filename"]))
        self.send_json(404, {"ok": False, "error": "接口不存在"})

    def upload_file(self, path: str, sess: dict) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 100 * 1024 * 1024:
                raise ApiError("上传内容为空或超过 100MB", 400)
            payload = self.rfile.read(length)
            result = files.upload_file(path, payload)
            self.audit(sess, "file_upload", path, "success", f"{len(payload)} bytes")
            self.send_json(200, {"ok": True, "data": result})
        except Exception as exc:
            self.audit(sess, "file_upload", path, "failed", str(exc))
            self.send_json(400, {"ok": False, "error": str(exc)})

    def export_monitor(self, query: dict[str, list[str]], sess: dict[str, Any]) -> None:
        items = query_monitor(
            _float(query.get("start")), _float(query.get("end")),
            int(query.get("limit", "10000")),
        )
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=["id", "created_at", "cpu", "mem", "rx", "tx"])
        writer.writeheader()
        writer.writerows(items)
        data = buffer.getvalue().encode("utf-8-sig")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", "attachment; filename=monitor.csv")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        audit(sess["user_id"], "monitor_export", "csv", True, self.client_ip)

    def export_audit(self, query: dict[str, list[str]], sess: dict[str, Any]) -> None:
        items = list_audit(int(query.get("limit", "10000")))
        action = query.get("action", [""])[0]
        status = query.get("status", [""])[0]
        if action:
            items = [x for x in items if x.get("action") == action]
        if status:
            items = [x for x in items if str(x.get("status")) == status]
        buffer = io.StringIO()
        fields = ["id", "created_at", "user_id", "action", "target", "status", "detail", "ip"]
        writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(items)
        data = buffer.getvalue().encode("utf-8-sig")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", "attachment; filename=audit.csv")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        audit(sess["user_id"], "audit_export", "csv", "success", self.client_ip)

    def download_command(self, entry_id: str, sess: dict[str, Any]) -> None:
        try:
            entry = get_command_history(int(entry_id))
        except (TypeError, ValueError):
            entry = None
        if not entry:
            self.send_json(404, {"ok": False, "error": "命令记录不存在"})
            return
        text = (
            f"# {entry.get('created_at')} code={entry.get('code')} duration={entry.get('duration_ms')}ms\n"
            f"$ {entry.get('command', '')}\n\n"
            f"## stdout\n{entry.get('stdout', '')}\n\n"
            f"## stderr\n{entry.get('stderr', '')}\n"
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Disposition", f"attachment; filename=command-{entry['id']}.txt")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text)
        audit(sess["user_id"], "terminal_download", str(entry["id"]), True, self.client_ip)

    def download_job_run(self, entry_id: str, sess: dict[str, Any]) -> None:
        try:
            entry = get_job_run(int(entry_id))
        except (TypeError, ValueError):
            entry = None
        if not entry:
            self.send_json(404, {"ok": False, "error": "任务执行记录不存在"})
            return
        text = (
            f"# job={entry.get('job_id')} attempt={entry.get('attempt')} status={entry.get('status')} code={entry.get('code')}\n"
            f"$ {entry.get('command', '')}\n\n## stdout\n{entry.get('stdout', '')}\n\n## stderr\n{entry.get('stderr', '')}\n"
        ).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Content-Disposition', f'attachment; filename=job-run-{entry["id"]}.txt')
        self.send_header('Content-Length', str(len(text)))
        self.end_headers()
        self.wfile.write(text)
        audit(sess['user_id'], 'job_run_download', str(entry['id']), True, self.client_ip)

    def download_backup(self, filename: str, sess: dict) -> None:
        try:
            p = backups.backup_file_path(filename)
            data = p.read_bytes()
            self.audit(sess, "backup_download", filename)
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})

    def download_file(self, path: str, sess: dict) -> None:
        try:
            p = files.safe_resolve(path, must_exist=True)
            if p.is_dir():
                raise ValueError("不能下载目录")
            data = p.read_bytes()
            self.audit(sess, "file_download", str(p))
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as exc:
            self.send_json(400, {"ok": False, "error": str(exc)})

    def serve_static(self, path: str) -> None:
        if path == "/" or path == "/index.html":
            target = STATIC_DIR / "index.html"
        elif path.startswith("/static/"):
            rel = path[len("/static/"):]
            target = (STATIC_DIR / rel).resolve()
            try:
                target.relative_to(STATIC_DIR.resolve())
            except ValueError:
                self.send_error(403)
                return
        else:
            self.send_error(404)
            return
        if not target.is_file():
            self.send_error(404)
            return
        data = target.read_bytes()
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text/") else ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def create_server(host: str = HOST, port: int = PORT) -> ThreadingHTTPServer:
    monitor = Monitor()
    monitor.start()
    Handler.monitor = monitor
    scheduler.start()
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd
