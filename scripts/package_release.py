#!/usr/bin/env python3
"""确定性（可复现）发布打包：同一份源码在任意机器、任意时间打出的 zip 字节完全一致。

做法（与 KWAF 的 reproducible build 思路一致）：
  - 条目按相对路径排序写入；
  - 统一固定 mtime（1980-01-01 00:00:00，zip 能表示的最早时间）与固定权限（0644 / .sh 0755）；
  - 固定 deflate 级别 9、不写入任何构建时间/主机名/用户名；
  - 打包前剔除 __pycache__、*.pyc、data/、dist/、.git/ 等本地产物。

用法：
  python scripts/package_release.py                    # 输出到 dist/，并自检两次构建一致
  python scripts/package_release.py --out dist --reproducible
  python scripts/package_release.py --out /tmp/x --no-verify

产物：
  <out>/server-panel-v<version>.zip
  <out>/server-panel-v<version>.zip.sha256
  <out>/BUILD_INFO.txt
"""
from __future__ import annotations


import argparse
import hashlib
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
FIXED_DATE = (1980, 1, 1, 0, 0, 0)
SKIP_DIRS = {"__pycache__", "data", "dist", ".git", ".venv", "node_modules", ".pytest_cache", ".mypy_cache"}
SKIP_SUFFIX = {".pyc", ".pyo"}
SKIP_NAMES = {".DS_Store", "Thumbs.db"}


def _version() -> str:
    return (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def iter_entries(root: Path):
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.suffix in SKIP_SUFFIX or path.name in SKIP_NAMES:
            continue
        yield rel.as_posix(), path


def build_zip(src: Path, out_zip: Path, prefix: str) -> dict:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    entries = list(iter_entries(src))
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel, path in entries:
            info = zipfile.ZipInfo(f"{prefix}/{rel}", date_time=FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # 固定为 Unix，避免 Windows/Linux 打出不同的头
            mode = 0o755 if path.suffix == ".sh" else 0o644
            info.external_attr = (0o100000 | mode) << 16
            with path.open("rb") as f:
                zf.writestr(info, f.read(), compresslevel=9)
    digest = hashlib.sha256(out_zip.read_bytes()).hexdigest()
    return {"files": len(entries), "sha256": digest, "size": out_zip.stat().st_size}


def _git_commit() -> str:
    try:
        import subprocess

        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(ROOT), capture_output=True, text=True, timeout=10)
        if proc.returncode == 0:
            return proc.stdout.strip()
    except (OSError, Exception):
        pass
    return "unknown (not a git checkout)"


def build_info(version: str, stats: dict, zip_name: str) -> str:
    return "\n".join([
        f"Server Panel v{version}",
        f"Package: {zip_name}",
        f"Files: {stats['files']}",
        f"Zip size: {stats['size']} bytes",
        f"Zip SHA-256: {stats['sha256']}",
        f"Source commit: {_git_commit()}",
        f"Packaging: deterministic (sorted entries, fixed mtime {FIXED_DATE}, fixed 0644/0755, deflate level 9)",
        f"Built with: Python {sys.version.split()[0]} (zlib {zipfile.zlib.ZLIB_VERSION})",
        "Reproduce: python3 scripts/package_release.py --out dist",
        "Verify: sha256sum -c server-panel-v%s.zip.sha256" % version,
    ]) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Server Panel deterministic release packager")
    parser.add_argument("--src", default=str(ROOT))
    parser.add_argument("--out", default=str(ROOT / "dist"))
    parser.add_argument("--version", default=None)
    parser.add_argument("--reproducible", action="store_true", help="在临时目录再打一次并比对 SHA-256")
    parser.add_argument("--no-verify", action="store_true", help="跳过默认的两次构建一致性自检")
    args = parser.parse_args(argv)

    src = Path(args.src).resolve()
    out_dir = Path(args.out).resolve()
    version = args.version or _version()
    prefix = f"server-panel-{version}"
    zip_name = f"server-panel-v{version}.zip"
    out_zip = out_dir / zip_name

    stats = build_zip(src, out_zip, prefix)
    # 显式 LF：Windows 上 write_text 默认会把 \n 变成 \r\n，导致 Linux 上 sha256sum -c 读不到文件名
    (out_dir / f"{zip_name}.sha256").write_bytes(f"{stats['sha256']}  {zip_name}\n".encode("utf-8"))
    (out_dir / "BUILD_INFO.txt").write_bytes(build_info(version, stats, zip_name).encode("utf-8"))

    print(f"PACKAGED {zip_name} files={stats['files']} size={stats['size']} sha256={stats['sha256']}")

    if args.reproducible or not args.no_verify:
        tmp = Path(tempfile.mkdtemp(prefix="panel-repro-"))
        try:
            again = build_zip(src, tmp / zip_name, prefix)
            if again["sha256"] != stats["sha256"]:
                print(f"REPRODUCIBLE_FAILED first={stats['sha256']} second={again['sha256']}")
                return 1
            print("REPRODUCIBLE_OK identical sha256 on rebuild")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
