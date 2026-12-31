from __future__ import annotations

import calendar
import time
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import TIMEZONE as CONFIG_TIMEZONE

# Windows 没有系统时区数据库，zoneinfo 依赖第三方 `tzdata` 包；面板坚持零第三方依赖，
# 所以在 tzdata 缺失时退回下面的固定偏移表（不含夏令时），最后兜底 UTC。
FALLBACK_OFFSETS: dict[str, float] = {
    "UTC": 0, "Etc/UTC": 0, "GMT": 0, "Etc/GMT": 0,
    "Asia/Shanghai": 8, "Asia/Chongqing": 8, "Asia/Harbin": 8, "Asia/Hong_Kong": 8,
    "Asia/Taipei": 8, "Asia/Singapore": 8, "Asia/Kuala_Lumpur": 8, "Asia/Manila": 8,
    "Asia/Tokyo": 9, "Asia/Seoul": 9,
    "Asia/Bangkok": 7, "Asia/Ho_Chi_Minh": 7, "Asia/Jakarta": 7,
    "Asia/Kolkata": 5.5, "Asia/Karachi": 5, "Asia/Dubai": 4,
    "Europe/Moscow": 3, "Europe/Istanbul": 3, "Europe/Berlin": 1, "Europe/Paris": 1,
    "Europe/London": 0, "America/New_York": -5, "America/Chicago": -6,
    "America/Denver": -7, "America/Los_Angeles": -8, "Pacific/Auckland": 12,
}


def local_timezone_name() -> str:
    return CONFIG_TIMEZONE or (time.tzname[0] if time.tzname and time.tzname[0] else "UTC")


def get_timezone(name: str | None = None) -> tzinfo:
    requested = (name or "").strip() or local_timezone_name()
    try:
        return ZoneInfo(requested)
    except (ZoneInfoNotFoundError, ValueError):
        pass
    offset = FALLBACK_OFFSETS.get(requested)
    if offset is not None:
        return timezone(timedelta(hours=offset), requested)
    try:
        return ZoneInfo("UTC")
    except ZoneInfoNotFoundError:
        return timezone.utc


def _parse_field(expr: str, minimum: int, maximum: int) -> set[int]:
    values: set[int] = set()
    for raw_part in expr.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError("cron 字段不能为空")
        step = 1
        if "/" in part:
            base, step_text = part.split("/", 1)
            if not step_text.isdigit() or int(step_text) <= 0:
                raise ValueError("cron 步进必须是正整数")
            step = int(step_text)
        else:
            base = part
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            start_text, end_text = base.split("-", 1)
            start, end = int(start_text), int(end_text)
        else:
            start = end = int(base)
        if not (minimum <= start <= maximum and minimum <= end <= maximum and start <= end):
            raise ValueError(f"cron 字段超出范围: {part}")
        values.update(range(start, end + 1, step))
    return values


def parse_cron(expr: str) -> dict[str, Any]:
    fields = (expr or "").split()
    if len(fields) != 5:
        raise ValueError("标准 cron 需要 5 个字段：分 时 日 月 周")
    minute = _parse_field(fields[0], 0, 59)
    hour = _parse_field(fields[1], 0, 23)
    day = _parse_field(fields[2], 1, 31)
    month = _parse_field(fields[3], 1, 12)
    weekday_raw = _parse_field(fields[4].replace("7", "0"), 0, 6)
    # cron: 0/7=Sunday；Python datetime.weekday(): Monday=0, Sunday=6
    weekday = {(w + 6) % 7 for w in weekday_raw}
    return {
        "minute": minute,
        "hour": hour,
        "day": day,
        "month": month,
        "weekday": weekday,
        "day_restricted": fields[2].strip() != "*",
        "weekday_restricted": fields[4].strip() != "*",
    }


def next_run(expr: str, after_ts: float | None = None, timezone_name: str | None = None) -> float:
    parsed = parse_cron(expr)
    tz = get_timezone(timezone_name)
    now = datetime.fromtimestamp(time.time() if after_ts is None else after_ts, tz)
    candidate = (now + timedelta(minutes=1)).replace(second=0, microsecond=0)
    # 最多向后扫描 366 天，避免异常表达式造成死循环。
    limit = now + timedelta(days=366)
    while candidate <= limit:
        day_match = candidate.day in parsed["day"]
        weekday_match = candidate.weekday() in parsed["weekday"]
        if parsed["day_restricted"] and parsed["weekday_restricted"]:
            day_or_weekday = day_match or weekday_match
        else:
            day_or_weekday = day_match and weekday_match
        if (
            candidate.minute in parsed["minute"]
            and candidate.hour in parsed["hour"]
            and candidate.month in parsed["month"]
            and day_or_weekday
        ):
            return candidate.timestamp()
        candidate += timedelta(minutes=1)
    raise ValueError("未来 366 天内没有可执行时间，请检查 cron 表达式")


def describe(expr: str, timezone_name: str | None = None) -> str:
    parse_cron(expr)
    tz = get_timezone(timezone_name)
    # ZoneInfo 有 .key；tzdata 缺失时回退的 datetime.timezone 只有 tzname
    name = getattr(tz, "key", None) or (tz.tzname(None) if hasattr(tz, "tzname") else str(tz))
    return f"{expr}（{name}，标准 5 段 cron）"


def is_due(expr: str, next_at: float | None, now_ts: float | None = None) -> bool:
    if not next_at:
        return False
    return (now_ts or time.time()) >= float(next_at)
