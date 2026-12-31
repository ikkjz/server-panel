#!/usr/bin/env python3
"""生成 / 校验 SHA256SUMS（与 `sha256sum -c` 兼容的文本格式）。

用法：
  python scripts/checksums.py generate                 # 对当前项目生成 SHA256SUMS
  python scripts/checksums.py generate --zip ../server-panel-v1.2.0.zip   # 额外记录发布包校验和
  python scripts/checksums.py verify                   # 校验当前项目
  python scripts/checksums.py verify --sums ../SHA256SUMS --root ..
"""
from __future__ import annotations


import argparse
import hashlib
import sys
from pathlib import Path

# Windows 控制台默认 cp1252，直接 print 中文会 UnicodeEncodeError；统一把输出流切成 UTF-8。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

ROOT = Path(__file__).resolve().parent.parent
EXCLUDE_DIRS = {"__pycache__", "data", "dist", ".git", ".github_out", ".pytest_cache", "node_modules"}
EXCLUDE_SUFFIX = {".pyc", ".pyo"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_files(root: Path, exclude_dirs: tuple[str, ...] = tuple(EXCLUDE_DIRS),
                skip_names: tuple[str, ...] = ()):
    excluded = set(exclude_dirs)
    skip = set(skip_names)
    # 显式按 POSIX 路径字符串排序：Windows 的 PurePath 比较会忽略大小写（Dockerfile 会排到 d* 后面），
    # 与 Linux 结果不一致，SHA256SUMS 就无法跨平台复现。
    for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in excluded for part in rel.parts):
            continue
        if path.suffix in EXCLUDE_SUFFIX:
            continue
        if len(rel.parts) == 1 and rel.name in skip:
            continue
        yield rel.as_posix(), path


def generate(root: Path, out: Path, exclude_dirs: tuple[str, ...] = tuple(EXCLUDE_DIRS),
             extra: list[Path] | None = None) -> list[tuple[str, str]]:
    root = Path(root).resolve()
    out = Path(out).resolve()
    # 不把自己（SHA256SUMS）写进清单，否则写完就自相矛盾、verify 必报 MISMATCH
    skip_names = (out.name,) if out.parent == root else ()
    entries: list[tuple[str, str]] = []
    for rel, path in _iter_files(root, exclude_dirs, skip_names):
        entries.append((sha256_file(path), rel))
    for item in extra or []:
        item = Path(item).resolve()
        if not item.is_file():
            raise FileNotFoundError(f"额外校验文件不存在: {item}")
        entries.append((sha256_file(item), item.name))
    out = Path(out)
    # 显式 LF，保证 Linux 上 `sha256sum -c SHA256SUMS` 能直接使用（Windows write_text 会写成 CRLF）
    out.write_bytes("".join(f"{digest}  {name}\n" for digest, name in entries).encode("utf-8"))
    return entries


def parse(sums: Path) -> list[tuple[str, str]]:
    result = []
    for line in Path(sums).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        result.append((parts[0].lower(), parts[1].lstrip("*").strip()))
    return result


def verify(root: Path, sums: Path) -> tuple[int, int, list[str]]:
    root = Path(root).resolve()
    problems: list[str] = []
    total = bad = 0
    for digest, name in parse(sums):
        total += 1
        target = root / name
        if not target.is_file():
            bad += 1
            problems.append(f"MISSING {name}")
            continue
        actual = sha256_file(target)
        if actual != digest:
            bad += 1
            problems.append(f"MISMATCH {name}")
    return total, bad, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Server Panel SHA256SUMS helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    gen = sub.add_parser("generate")
    gen.add_argument("--root", default=str(ROOT))
    gen.add_argument("--out", default=str(ROOT / "SHA256SUMS"))
    gen.add_argument("--zip", action="append", default=[], help="额外记录发布包（可多次）")

    ver = sub.add_parser("verify")
    ver.add_argument("--root", default=str(ROOT))
    ver.add_argument("--sums", default=str(ROOT / "SHA256SUMS"))

    args = parser.parse_args(argv)
    if args.cmd == "generate":
        entries = generate(Path(args.root), Path(args.out), extra=[Path(z) for z in args.zip])
        print(f"CHECKSUMS_WRITTEN {len(entries)} -> {args.out}")
        return 0
    total, bad, problems = verify(Path(args.root), Path(args.sums))
    if bad:
        for line in problems:
            print(line)
        print(f"CHECKSUMS_FAILED {bad}/{total}")
        return 1
    print(f"CHECKSUMS_OK {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
