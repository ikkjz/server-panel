"""真实 Web 终端：PTY + WebSocket（RFC 6455），纯标准库实现。

- POSIX：``pty.openpty()`` 起交互式 shell（bash/sh），支持窗口大小调整（TIOCSWINSZ）；
- Windows：退化为管道（无 PTY），仍可交互执行命令；
- WebSocket 帧编解码、握手、ping/pong、close 都手写，不依赖任何第三方库；
- 会话有并发上限与空闲超时，面板退出或超时会自动关闭子进程。
"""
from __future__ import annotations

import base64
import hashlib
import os
import queue
import shutil
import struct
import subprocess
import sys
import threading
import time
from typing import Any

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_SESSIONS = int(os.getenv("PANEL_TERM_MAX_SESSIONS", "5"))
IDLE_TIMEOUT = int(os.getenv("PANEL_TERM_IDLE_SECONDS", "1800"))
DEFAULT_COLS = 100
DEFAULT_ROWS = 30


# ---------------------------------------------------------------------------
# WebSocket 帧（RFC 6455）
# ---------------------------------------------------------------------------

def ws_accept(key: str) -> str:
    digest = hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def ws_encode(opcode: int, payload: bytes) -> bytes:
    """服务端 → 客户端：不加掩码。opcode: 1 文本 / 2 二进制 / 8 关闭 / 9 ping / 10 pong。"""
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack(">H", n)
    else:
        header.append(127)
        header += struct.pack(">Q", n)
    return bytes(header) + payload


def ws_decode(buffer: bytearray) -> tuple[int, bytes] | None:
    """从缓冲区尝试解析一帧；数据不完整返回 None；成功则返回 (opcode, payload) 并移除已解析字节。"""
    if len(buffer) < 2:
        return None
    b0, b1 = buffer[0], buffer[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    idx = 2
    if length == 126:
        if len(buffer) < 4:
            return None
        length = struct.unpack(">H", bytes(buffer[2:4]))[0]
        idx = 4
    elif length == 127:
        if len(buffer) < 10:
            return None
        length = struct.unpack(">Q", bytes(buffer[2:10]))[0]
        idx = 10
    if length > 4 * 1024 * 1024:
        raise ValueError("WebSocket 帧过大")
    mask = b""
    if masked:
        if len(buffer) < idx + 4:
            return None
        mask = bytes(buffer[idx:idx + 4])
        idx += 4
    if len(buffer) < idx + length:
        return None
    payload = bytes(buffer[idx:idx + length])
    if masked:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    del buffer[:idx + length]
    return opcode, payload


# ---------------------------------------------------------------------------
# PTY 会话
# ---------------------------------------------------------------------------

def _default_shell() -> list[str]:
    env_shell = os.getenv("PANEL_TERM_SHELL", "").strip()
    if env_shell:
        return [env_shell]
    if os.name == "posix":
        return [shutil.which("bash") or "/bin/sh"]
    return [os.environ.get("COMSPEC") or "cmd.exe"]


class TerminalSession:
    def __init__(self, session_id: str, shell: list[str] | None = None, cols: int = DEFAULT_COLS,
                 rows: int = DEFAULT_ROWS, cwd: str | None = None):
        self.session_id = session_id
        self.cols = cols
        self.rows = rows
        self.created_at = time.time()
        self.last_activity = time.time()
        self._buf: queue.Queue[bytes] = queue.Queue()
        self._closed = False
        self._posix = os.name == "posix"
        cmd = shell or _default_shell()
        env = os.environ.copy()
        env.setdefault("TERM", "xterm-256color")
        env["COLUMNS"] = str(cols)
        env["LINES"] = str(rows)
        if self._posix:
            import fcntl
            import pty
            import termios

            self._fcntl = fcntl
            self._termios = termios
            master, slave = pty.openpty()
            self._set_winsize(master, cols, rows)
            self.proc = subprocess.Popen(
                cmd, stdin=slave, stdout=slave, stderr=slave, close_fds=True,
                preexec_fn=os.setsid, env=env, cwd=cwd or os.path.expanduser("~"),
            )
            os.close(slave)
            self.master_fd: int | None = master
        else:
            self.master_fd = None
            flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            self.proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=env, cwd=cwd or os.path.expanduser("~"), creationflags=flags, bufsize=0,
            )
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _set_winsize(self, fd: int, cols: int, rows: int) -> None:
        if not self._posix:
            return
        import struct as _struct
        try:
            self._fcntl.ioctl(fd, self._termios.TIOCSWINSZ, _struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                if self._posix:
                    import select

                    r, _, _ = select.select([self.master_fd], [], [], 0.2)
                    if not r:
                        continue
                    try:
                        data = os.read(self.master_fd, 65536)
                    except OSError:
                        break
                else:
                    data = self.proc.stdout.read(4096) if self.proc.stdout else b""
                if not data:
                    break
                self._buf.put(data)
        finally:
            self._buf.put(b"")  # 结束哨兵

    def write(self, data: bytes) -> None:
        self.last_activity = time.time()
        if self._closed:
            return
        try:
            if self._posix and self.master_fd is not None:
                os.write(self.master_fd, data)
            elif self.proc.stdin:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def read(self, timeout: float = 0.2) -> bytes:
        try:
            data = self._buf.get(timeout=timeout)
        except queue.Empty:
            return b""
        if data:
            self.last_activity = time.time()
        return data

    def resize(self, cols: int, rows: int) -> None:
        self.cols = max(20, min(int(cols or DEFAULT_COLS), 400))
        self.rows = max(5, min(int(rows or DEFAULT_ROWS), 200))
        if self._posix and self.master_fd is not None:
            self._set_winsize(self.master_fd, self.cols, self.rows)

    def alive(self) -> bool:
        return (not self._closed) and self.proc.poll() is None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass
        if self._posix and self.master_fd is not None:
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None


# ---------------------------------------------------------------------------
# 会话管理
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_sessions: dict[str, TerminalSession] = {}


def active_count() -> int:
    with _lock:
        for sid in [k for k, v in _sessions.items() if not v.alive()]:
            _sessions.pop(sid, None)
        return len(_sessions)


def create_session(session_id: str, cols: int = DEFAULT_COLS, rows: int = DEFAULT_ROWS,
                   shell: list[str] | None = None) -> TerminalSession:
    with _lock:
        for sid in [k for k, v in _sessions.items() if not v.alive()]:
            _sessions.pop(sid, None)
        if len(_sessions) >= MAX_SESSIONS:
            raise RuntimeError(f"终端会话已达上限（{MAX_SESSIONS}），请先关闭其它会话")
    session = TerminalSession(session_id, shell=shell, cols=cols, rows=rows)
    with _lock:
        _sessions[session_id] = session
    return session


def get_session(session_id: str) -> TerminalSession | None:
    with _lock:
        return _sessions.get(session_id)


def close_session(session_id: str) -> None:
    with _lock:
        session = _sessions.pop(session_id, None)
    if session:
        session.close()


def close_all() -> None:
    with _lock:
        sessions = list(_sessions.values())
        _sessions.clear()
    for s in sessions:
        s.close()


def cleanup_idle(timeout: int = IDLE_TIMEOUT) -> int:
    now = time.time()
    with _lock:
        expired = [sid for sid, s in _sessions.items() if not s.alive() or now - s.last_activity > timeout]
        for sid in expired:
            s = _sessions.pop(sid, None)
            if s:
                s.close()
    return len(expired)


def list_sessions() -> list[dict[str, Any]]:
    with _lock:
        return [{"id": sid, "cols": s.cols, "rows": s.rows, "alive": s.alive(),
                 "created_at": s.created_at, "last_activity": s.last_activity}
                for sid, s in _sessions.items()]
