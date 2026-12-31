from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Any

from . import mailer

_seen_lock = threading.Lock()
_seen: dict[str, float] = {}
_DEDUPE_SECONDS = 300


def webhook_configured() -> bool:
    return bool(os.getenv("PANEL_WEBHOOK_URL", "").strip())


def _sign(payload: bytes) -> str:
    secret = os.getenv("PANEL_WEBHOOK_SECRET", "").encode("utf-8")
    if not secret:
        return ""
    return "sha256=" + hmac.new(secret, payload, hashlib.sha256).hexdigest()


def send_webhook(title: str, message: str, level: str = "info", event: str = "alert",
                 retries: int = 2) -> dict[str, Any]:
    url = os.getenv("PANEL_WEBHOOK_URL", "").strip()
    if not url:
        return {"status": "skipped", "reason": "未配置 PANEL_WEBHOOK_URL；当前仅写入面板告警表"}
    payload = {
        "event": event, "title": title, "message": message, "level": level,
        "source": "server-panel", "timestamp": time.time(),
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    signature = _sign(body)
    if signature:
        headers["X-Panel-Signature"] = signature
    last_error = ""
    attempts = max(1, int(retries) + 1)
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return {
                    "status": "delivered", "code": resp.status, "attempts": attempt,
                    "response": resp.read(500).decode(errors="replace"),
                    "signed": bool(signature),
                }
        except (urllib.error.URLError, OSError) as exc:
            last_error = str(exc)[:300]
            if attempt < attempts:
                time.sleep(0.5 * attempt)
    return {"status": "failed", "attempts": attempts, "error": last_error, "signed": bool(signature)}


# ---------------------------------------------------------------------------
# v1.0: IM 通道（钉钉 / 企业微信 / 飞书 / Slack / Telegram / 通用 JSON）
# ---------------------------------------------------------------------------

IM_TYPES = ("dingtalk", "wecom", "feishu", "slack", "telegram", "generic")


def im_channels() -> list[dict[str, Any]]:
    """从 PANEL_IM_CHANNELS 读取 IM 通道配置（JSON 数组）。"""
    raw = os.getenv("PANEL_IM_CHANNELS", "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return []
    result = []
    for item in data:
        if isinstance(item, dict) and str(item.get("type", "")).strip().lower() in IM_TYPES:
            result.append({**item, "type": str(item["type"]).strip().lower()})
    return result


def _mask_url(url: str) -> str:
    if not url:
        return ""
    head, _, tail = url.partition("://")
    host = tail.split("/", 1)[0]
    return f"{head}://{host}/…" if head else "…"


def channels_summary() -> list[dict[str, Any]]:
    items = []
    for channel in im_channels():
        kind = channel.get("type")
        if kind == "telegram":
            items.append({"type": kind, "configured": bool(channel.get("token") and channel.get("chat_id")),
                          "target": f"chat_id={channel.get('chat_id', '')}"})
        else:
            items.append({"type": kind, "configured": bool(channel.get("url")),
                          "target": _mask_url(str(channel.get("url", "")))})
    return items


def _im_url(channel: dict[str, Any]) -> str:
    if channel.get("type") == "telegram":
        token = str(channel.get("token", "")).strip()
        return f"https://api.telegram.org/bot{token}/sendMessage" if token else ""
    return str(channel.get("url", "")).strip()


def _im_payload(channel: dict[str, Any], title: str, message: str, level: str, event: str) -> dict[str, Any]:
    text = f"[Server Panel][{level}] {title}\n{message}"
    kind = channel.get("type")
    if kind in {"dingtalk", "wecom"}:
        return {"msgtype": "text", "text": {"content": text}}
    if kind == "feishu":
        return {"msg_type": "text", "content": {"text": text}}
    if kind == "slack":
        return {"text": text}
    if kind == "telegram":
        return {"chat_id": channel.get("chat_id", ""), "text": text}
    return {"event": event, "title": title, "message": message, "level": level,
            "source": "server-panel", "timestamp": time.time()}


def send_im_channel(channel: dict[str, Any], title: str, message: str, level: str = "info",
                    event: str = "alert") -> dict[str, Any]:
    kind = channel.get("type", "unknown")
    url = _im_url(channel)
    if not url:
        return {"type": kind, "status": "skipped", "reason": "缺少 url/token 配置"}
    body = json.dumps(_im_payload(channel, title, message, level, event), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return {"type": kind, "status": "delivered", "code": resp.status}
    except (urllib.error.URLError, OSError) as exc:
        return {"type": kind, "status": "failed", "error": str(exc)[:200]}


def dispatch(title: str, message: str, level: str = "info", event: str = "alert",
             retries: int = 1) -> dict[str, Any]:
    """把通知分发到所有已配置通道：通用 Webhook、IM 通道、邮件。"""
    results: list[dict[str, Any]] = []
    if webhook_configured():
        results.append({"channel": "webhook", **send_webhook(title, message, level, event, retries=retries)})
    else:
        results.append({"channel": "webhook", "status": "skipped", "reason": "未配置 PANEL_WEBHOOK_URL"})
    for channel in im_channels():
        results.append({"channel": channel.get("type"), **send_im_channel(channel, title, message, level, event)})
    if mailer.configured():
        results.append({"channel": "email", **mailer.send_email(f"[Server Panel] {title}", message)})
    else:
        results.append({"channel": "email", "status": "skipped", "reason": "未配置 PANEL_SMTP_HOST / PANEL_SMTP_TO"})
    if any(r.get("status") == "delivered" for r in results):
        status = "delivered"
    elif all(r.get("status") == "skipped" for r in results):
        status = "skipped"
    else:
        status = "failed"
    return {"status": status, "results": results}


def notify_alert(source: str, target: str, message: str, level: str = "error") -> dict[str, Any]:
    title = f"Server Panel 告警：{source}/{target}"
    dedupe_key = hashlib.sha256(f"{source}|{target}|{level}|{message}".encode("utf-8")).hexdigest()
    now = time.time()
    with _seen_lock:
        expired = [k for k, ts in _seen.items() if now - ts > _DEDUPE_SECONDS]
        for k in expired:
            _seen.pop(k, None)
        if dedupe_key in _seen:
            return {"status": "deduped", "reason": f"{_DEDUPE_SECONDS} 秒内相同告警已尝试发送"}
        _seen[dedupe_key] = now
    return dispatch(title, message, level, "job_alert")
