#!/usr/bin/env python3
"""版本一致性校验：VERSION 是唯一版本来源，其余位置必须与它一致。

用法：
  python scripts/verify_version.py

检查项：VERSION、app/__init__.py、app/api.py 的 server_version、前端版本标记、
README / FEATURE_MATRIX / TEST_REPORT / NEXT_TODO / CHANGELOG / selftest 标记。
"""
from __future__ import annotations


import re
import sys
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def main() -> int:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", version):
        print(f"VERSION_INVALID: {version!r}")
        return 1

    checks: list[tuple[str, str, bool]] = []

    def expect(name: str, pattern: str, flags: int = 0) -> None:
        try:
            text = read(name)
        except OSError:
            checks.append((name, pattern, False))
            return
        checks.append((name, pattern, re.search(pattern, text, flags) is not None))

    expect("app/__init__.py", rf'__version__\s*=\s*"{re.escape(version)}"')
    expect("app/api.py", rf'server_version\s*=\s*"ServerPanel/{re.escape(version)}"')
    expect("app/static/index.html", rf'side-foot">v{re.escape(version)}\s*·')
    expect("app/static/app.js", rf"面板版本：v{re.escape(version)}")
    expect("README.md", rf"^# Server Panel v{re.escape(version)}\s*$", re.M)
    expect("docs/FEATURE_MATRIX.md", rf"（v{re.escape(version)}）")
    expect("docs/TEST_REPORT.md", rf"- 版本：v{re.escape(version)}")
    expect("docs/NEXT_TODO.md", rf"server-panel-v{re.escape(version)}\.zip")
    expect("docs/CHANGELOG.md", rf"^## v{re.escape(version)}\b", re.M)
    expect("scripts/selftest.py", rf'"v{re.escape(version)}"')
    expect("Dockerfile", rf'LABEL\s+panel\.version="{re.escape(version)}"')
    # 许可证与第三方声明（v1.2）
    expect("LICENSE", r"Apache License\s*\n\s*Version 2\.0")
    expect("NOTICE", r"Apache License, Version 2\.0")

    failed = [name for name, pattern, ok in checks if not ok]
    for name, pattern, ok in checks:
        print(f"[{'OK' if ok else 'FAIL'}] {name}: {pattern}")
    if failed:
        print("VERSION_MISMATCH: " + ", ".join(failed))
        return 1
    print(f"VERSION_OK {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
