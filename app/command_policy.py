from __future__ import annotations

import os
import re
import shlex


class CommandDenied(PermissionError):
    pass


# 即使开启 sudo 白名单，以下破坏性模式仍默认拒绝。
DENY_PATTERNS = [
    r"\brm\s+-[a-z]*r[a-z]*f?\s+(/|~|\*|\.|$)",
    r"\brm\s+-[a-z]*f[a-z]*r?\s+(/|~|\*|\.|$)",
    r"\bmkfs(\.\w+)?\b",
    r"\bdd\b.*\bof=/dev/",
    r":\(\)\s*\{.*\|\s*&",
    r"\b(iptables|ip6tables|nft)\b.*\s(-F|--flush|flush)\b",
    r"\bufw\s+reset\b",
    r"\b(shutdown|reboot|halt|poweroff)\b",
    r"\b(passwd|useradd|usermod|userdel|visudo)\b",
    r"\b(curl|wget)\b.*\|\s*(bash|sh|zsh)\b",
]

SUDO_WHITELIST = {
    x.strip().split("/")[-1]
    for x in os.getenv("PANEL_SUDO_WHITELIST", "").split(",")
    if x.strip()
}
ALLOW_SUDO = os.getenv("PANEL_ALLOW_SUDO", "0") == "1"


def _sudo_binaries(command: str) -> list[str]:
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    binaries: list[str] = []
    for i, token in enumerate(tokens):
        if token != "sudo":
            continue
        for nxt in tokens[i + 1:]:
            if nxt.startswith("-"):
                if nxt in {"-i", "-s", "--login", "--shell"}:
                    binaries.append("__shell__")
                continue
            binaries.append(nxt.split("/")[-1])
            break
    return binaries


def validate(command: str) -> None:
    command = (command or "").strip()
    if not command:
        raise ValueError("命令不能为空")
    for pattern in DENY_PATTERNS:
        if re.search(pattern, command, flags=re.IGNORECASE):
            raise CommandDenied("高危命令被默认策略拒绝；如需放行请修改服务端策略并另行评估")
    binaries = _sudo_binaries(command)
    if binaries:
        if not ALLOW_SUDO:
            raise CommandDenied("默认拒绝 sudo；设置 PANEL_ALLOW_SUDO=1 和 PANEL_SUDO_WHITELIST 后仅允许白名单命令")
        for binary in binaries:
            if binary == "__shell__" or binary not in SUDO_WHITELIST:
                raise CommandDenied(f"sudo 命令不在白名单中: {binary}")
