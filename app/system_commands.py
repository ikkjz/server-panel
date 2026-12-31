from __future__ import annotations

import os
import shutil
import subprocess


class CommandError(RuntimeError):
    def __init__(self, message: str, code: int = 1, stdout: str = "", stderr: str = ""):
        super().__init__(message)
        self.code = code
        self.stdout = stdout
        self.stderr = stderr


def resolve_argv(argv: list[str]) -> list[str]:
    """用 shutil.which 解析可执行文件，兼容 Windows 的 .cmd/.bat 测试替身。"""
    if not argv:
        return argv
    exe = argv[0]
    if not os.path.isabs(exe) and not os.path.dirname(exe):
        found = shutil.which(exe)
        if found:
            exe = found
    return [exe, *argv[1:]]


def read_text(path: str, limit: int = 200000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def run_command(argv: list[str], timeout: int = 30, input_text: str | None = None,
                env: dict[str, str] | None = None) -> dict:
    try:
        p = subprocess.run(resolve_argv(argv), input=input_text, capture_output=True, text=True,
                           timeout=timeout, errors="replace", env=env)
    except FileNotFoundError as exc:
        raise CommandError(f"命令不存在: {exc.filename}", 127) from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"命令超时（{timeout}s）", 124, exc.stdout or "", exc.stderr or "") from exc
    return {"code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def run_shell(command: str, timeout: int = 30) -> dict:
    if os.name == "nt":
        return run_command(["cmd.exe", "/c", command], timeout=timeout)
    return run_command(["/bin/bash", "-c", command], timeout=timeout)
