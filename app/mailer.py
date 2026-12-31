"""邮件通知通道：基于标准库 smtplib 的 SMTP 发送。

环境变量：
  PANEL_SMTP_HOST / PANEL_SMTP_PORT（默认 587）
  PANEL_SMTP_SECURITY: starttls（默认）| ssl | none
  PANEL_SMTP_USER / PANEL_SMTP_PASSWORD
  PANEL_SMTP_FROM（默认取 USER 或 server-panel@HOST）
  PANEL_SMTP_TO（逗号分隔收件人）
"""
from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from typing import Any


def config() -> dict[str, Any] | None:
    host = os.getenv("PANEL_SMTP_HOST", "").strip()
    to_raw = os.getenv("PANEL_SMTP_TO", "").strip()
    if not host or not to_raw:
        return None
    user = os.getenv("PANEL_SMTP_USER", "").strip()
    security = os.getenv("PANEL_SMTP_SECURITY", "starttls").strip().lower()
    if security not in {"starttls", "ssl", "none"}:
        security = "starttls"
    try:
        port = int(os.getenv("PANEL_SMTP_PORT", "587") or 587)
    except ValueError:
        port = 587
    return {
        "host": host, "port": port, "security": security,
        "user": user, "password": os.getenv("PANEL_SMTP_PASSWORD", ""),
        "from": os.getenv("PANEL_SMTP_FROM", "").strip() or user or f"server-panel@{host}",
        "to": [x.strip() for x in to_raw.split(",") if x.strip()],
    }


def configured() -> bool:
    return config() is not None


def status_summary() -> dict[str, Any]:
    cfg = config()
    if not cfg:
        return {"configured": False, "note": "未配置 PANEL_SMTP_HOST / PANEL_SMTP_TO"}
    return {
        "configured": True, "host": cfg["host"], "port": cfg["port"],
        "security": cfg["security"], "from": cfg["from"], "to_count": len(cfg["to"]),
        "auth": bool(cfg["user"]),
    }


def send_email(subject: str, body: str, to: list[str] | None = None, timeout: int = 10) -> dict[str, Any]:
    cfg = config()
    if not cfg:
        return {"status": "skipped", "reason": "未配置 PANEL_SMTP_HOST / PANEL_SMTP_TO"}
    recipients = to or cfg["to"]
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = cfg["from"]
    message["To"] = ", ".join(recipients)
    message.set_content(body)
    try:
        if cfg["security"] == "ssl":
            server: smtplib.SMTP = smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=timeout)
        else:
            server = smtplib.SMTP(cfg["host"], cfg["port"], timeout=timeout)
        with server:
            if cfg["security"] == "starttls":
                server.ehlo()
                server.starttls()
                server.ehlo()
            if cfg["user"]:
                server.login(cfg["user"], cfg["password"])
            server.send_message(message)
        return {"status": "delivered", "to": recipients}
    except Exception as exc:  # 邮件失败不能影响主流程
        return {"status": "failed", "error": str(exc)[:300]}
