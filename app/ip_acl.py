"""IP 白名单：面板访问控制。

- 环境变量 PANEL_IP_ALLOWLIST 提供“引导名单”（逗号分隔 IP 或 CIDR），始终生效；
- 面板内可再维护一份名单（存 settings 表），可随时启用/停用；
- 启用后，只有命中名单的客户端 IP 才能访问面板 API 与页面；
- 名单为空时不拦截（避免把自己锁在外面），保存启用时也会校验当前 IP 在名单内。
"""
from __future__ import annotations

import ipaddress
import json
import os
from typing import Any

from .db import get_setting, set_setting

KEY_ENABLED = "ip_allowlist_enabled"
KEY_ENTRIES = "ip_allowlist_entries"


def env_entries() -> list[str]:
    raw = os.getenv("PANEL_IP_ALLOWLIST", "")
    return [x.strip() for x in raw.split(",") if x.strip()]


def _valid_entry(entry: str) -> bool:
    try:
        if "/" in entry:
            ipaddress.ip_network(entry, strict=False)
        else:
            ipaddress.ip_address(entry)
        return True
    except ValueError:
        return False


def normalize(entries: list[str]) -> list[str]:
    result: list[str] = []
    for raw in entries or []:
        value = str(raw).strip()
        if not value:
            continue
        if not _valid_entry(value):
            raise ValueError(f"IP 或 CIDR 格式无效: {value}")
        if value not in result:
            result.append(value)
    return result


def _match_any(ip: str, entries: list[str]) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for entry in entries:
        try:
            if "/" in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def get_config() -> dict[str, Any]:
    try:
        entries = json.loads(get_setting(KEY_ENTRIES, "[]") or "[]")
    except json.JSONDecodeError:
        entries = []
    if not isinstance(entries, list):
        entries = []
    return {
        "enabled": get_setting(KEY_ENABLED, "0") == "1",
        "entries": entries,
        "env_entries": env_entries(),
    }


def is_allowed(ip: str) -> bool:
    cfg = get_config()
    if not cfg["enabled"]:
        return True
    all_entries = [x for x in (cfg["entries"] + cfg["env_entries"]) if _valid_entry(str(x))]
    if not all_entries:
        return True  # 空名单不拦截
    return _match_any(ip or "", all_entries)


def save_config(enabled: bool, entries: list[str], current_ip: str = "") -> dict[str, Any]:
    cleaned = normalize(entries)
    if enabled and current_ip and current_ip not in {"unknown", ""}:
        if not _match_any(current_ip, cleaned + env_entries()):
            raise ValueError(
                f"启用白名单前必须把当前 IP（{current_ip}）加入列表，或把名单留空，否则会把自己锁在外面"
            )
    set_setting(KEY_ENTRIES, json.dumps(cleaned, ensure_ascii=False))
    set_setting(KEY_ENABLED, "1" if enabled else "0")
    return get_config()


def status_for(current_ip: str) -> dict[str, Any]:
    cfg = get_config()
    return {
        **cfg,
        "current_ip": current_ip,
        "allowed": is_allowed(current_ip),
        "note": "环境变量 PANEL_IP_ALLOWLIST 提供引导名单且始终生效；面板内名单可随时启停；名单为空时不拦截。",
    }
