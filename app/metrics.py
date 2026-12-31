from __future__ import annotations

import os
import platform
import shutil
import time
from typing import Any

from .system_commands import read_text

_last_cpu: tuple[float, int, int] | None = None
_last_net: tuple[float, int, int] | None = None
_last_disk_io: tuple[float, dict[str, tuple[int, int]]] | None = None


def _has_proc() -> bool:
    return os.path.isdir("/proc") and os.path.isfile("/proc/stat")


def _machine() -> str:
    if hasattr(os, "uname"):
        return os.uname().machine
    return platform.machine() or "unknown"


def _hostname() -> str:
    if hasattr(os, "uname"):
        return os.uname().nodename
    return platform.node() or "unknown"


def _kernel() -> str:
    if hasattr(os, "uname"):
        return os.uname().release
    return platform.release() or "unknown"


def _sysname() -> str:
    if hasattr(os, "uname"):
        return os.uname().sysname
    return platform.system() or "unknown"


def cpu_info() -> dict[str, Any]:
    info: dict[str, str] = {}
    for line in read_text("/proc/cpuinfo").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            info.setdefault(k.strip(), v.strip())
    model = info.get("model name") or platform.processor() or "未知 CPU"
    return {"model": model, "cores": os.cpu_count() or 0, "architecture": _machine()}


def _cpu_times() -> tuple[int, int]:
    lines = read_text("/proc/stat").splitlines()
    if not lines or not lines[0].startswith("cpu"):
        return 0, 0
    parts = lines[0].split()
    values = [int(x) for x in parts[1:]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return idle, sum(values)


def cpu_usage() -> float:
    global _last_cpu
    now = time.monotonic()
    idle, total = _cpu_times()
    if not _has_proc() or total <= 0:
        return 0.0
    if not _last_cpu:
        _last_cpu = (now, idle, total)
        return 0.0
    old_t, old_idle, old_total = _last_cpu
    _last_cpu = (now, idle, total)
    total_delta = max(total - old_total, 1)
    idle_delta = max(idle - old_idle, 0)
    return round(max(0.0, min(100.0, (1 - idle_delta / total_delta) * 100)), 1)


def _windows_memory() -> dict[str, Any]:
    try:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            total = int(stat.ullTotalPhys)
            available = int(stat.ullAvailPhys)
            used = max(total - available, 0)
            return {"total": total, "used": used, "available": available,
                    "percent": round(used / total * 100, 1) if total else 0}
    except Exception:  # pragma: no cover - 非 Windows 或 ctypes 不可用
        pass
    return {"total": 0, "used": 0, "available": 0, "percent": 0}


def memory_info() -> dict[str, Any]:
    values: dict[str, int] = {}
    for line in read_text("/proc/meminfo").splitlines():
        if ":" in line:
            key, raw = line.split(":", 1)
            num = "".join(ch for ch in raw if ch.isdigit())
            if num:
                values[key] = int(num) * 1024
    total = values.get("MemTotal", 0)
    if not total:
        return _windows_memory()
    available = values.get("MemAvailable", values.get("MemFree", 0))
    used = max(total - available, 0)
    return {"total": total, "used": used, "available": available, "percent": round(used / total * 100, 1) if total else 0}


def _disk_io_counters() -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    try:
        lines = read_text("/proc/diskstats").splitlines()
    except OSError:
        return result
    for line in lines:
        fields = line.split()
        if len(fields) < 10:
            continue
        name = fields[2]
        try:
            read_sectors = int(fields[5])
            write_sectors = int(fields[9])
        except ValueError:
            continue
        result[name] = (read_sectors * 512, write_sectors * 512)
    return result


def _disk_io_rates() -> dict[str, dict[str, float]]:
    global _last_disk_io
    now = time.monotonic()
    current = _disk_io_counters()
    if not _last_disk_io:
        _last_disk_io = (now, current)
        return {}
    old_t, old = _last_disk_io
    elapsed = max(now - old_t, 0.001)
    _last_disk_io = (now, current)
    rates: dict[str, dict[str, float]] = {}
    for name, (read_bytes, write_bytes) in current.items():
        old_read, old_write = old.get(name, (read_bytes, write_bytes))
        rates[name] = {
            "read_speed": max((read_bytes - old_read) / elapsed, 0),
            "write_speed": max((write_bytes - old_write) / elapsed, 0),
        }
    return rates


def _windows_disks() -> list[dict[str, Any]]:
    disks = []
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        mount = f"{letter}:\\"
        if not os.path.isdir(mount):
            continue
        try:
            usage = shutil.disk_usage(mount)
        except OSError:
            continue
        if not usage.total:
            continue
        disks.append({
            "device": mount, "mount": mount, "fstype": "windows",
            "total": usage.total, "used": usage.used, "free": usage.free,
            "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0,
            "inode_total": 0, "inode_used": 0, "inode_free": 0, "inode_percent": 0,
            "read_speed": 0.0, "write_speed": 0.0,
        })
    return disks


def disk_info() -> list[dict[str, Any]]:
    if not read_text("/proc/mounts").strip():
        return _windows_disks()
    disks, seen = [], set()
    io_rates = _disk_io_rates()
    for line in read_text("/proc/mounts").splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        device, mount, fstype = fields[0], fields[1], fields[2]
        if not device.startswith("/") or fstype in {"tmpfs", "devtmpfs", "overlay", "squashfs", "proc", "sysfs", "cgroup2"}:
            continue
        if mount in seen:
            continue
        seen.add(mount)
        try:
            usage = shutil.disk_usage(mount)
            stat = os.statvfs(mount)
        except OSError:
            continue
        inode_total = stat.f_files
        inode_free = stat.f_ffree
        inode_used = max(inode_total - inode_free, 0)
        base = os.path.basename(device)
        io = io_rates.get(base, {"read_speed": 0.0, "write_speed": 0.0})
        disks.append({
            "device": device, "mount": mount, "fstype": fstype,
            "total": usage.total, "used": usage.used, "free": usage.free,
            "percent": round(usage.used / usage.total * 100, 1) if usage.total else 0,
            "inode_total": inode_total, "inode_used": inode_used, "inode_free": inode_free,
            "inode_percent": round(inode_used / inode_total * 100, 1) if inode_total else 0,
            "read_speed": io["read_speed"], "write_speed": io["write_speed"],
        })
    return disks


def _net_counters() -> tuple[int, int]:
    rx = tx = 0
    for line in read_text("/proc/net/dev").splitlines()[2:]:
        if ":" not in line:
            continue
        name, data = line.split(":", 1)
        fields = data.split()
        if len(fields) >= 9 and name.strip() != "lo":
            rx += int(fields[0])
            tx += int(fields[8])
    return rx, tx


def network_usage() -> dict[str, float]:
    global _last_net
    now = time.monotonic()
    rx, tx = _net_counters()
    if not _last_net:
        _last_net = (now, rx, tx)
        return {"rx_speed": 0.0, "tx_speed": 0.0}
    old_t, old_rx, old_tx = _last_net
    _last_net = (now, rx, tx)
    elapsed = max(now - old_t, 0.001)
    return {"rx_speed": max((rx - old_rx) / elapsed, 0), "tx_speed": max((tx - old_tx) / elapsed, 0)}


def uptime() -> dict[str, Any]:
    parts = read_text("/proc/uptime").split()
    seconds = float(parts[0]) if parts else 0
    loadavg = list(os.getloadavg()) if hasattr(os, "getloadavg") else [0.0, 0.0, 0.0]
    return {"seconds": seconds, "loadavg": loadavg}


def overview() -> dict[str, Any]:
    osrel = read_text("/etc/os-release")
    pretty = ""
    for line in osrel.splitlines():
        if line.startswith("PRETTY_NAME="):
            pretty = line.split("=", 1)[1].strip('"')
    return {
        "hostname": _hostname(),
        "kernel": _kernel(),
        "os": pretty or _sysname(),
        "cpu": {**cpu_info(), "usage": cpu_usage()},
        "memory": memory_info(),
        "disks": disk_info(),
        "network": network_usage(),
        "uptime": uptime(),
        "time": time.time(),
    }
