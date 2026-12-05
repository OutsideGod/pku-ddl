"""Shape assignments into what the pages show: time buckets, stats, colours."""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo

from .fetcher import Assignment
from .notifier import fmt_deadline, fmt_remaining

COURSE_COLORS = 8

# (key, heading) in display order.
BUCKETS = [
    ("overdue", "已截止未提交"),
    ("today", "今天"),
    ("tomorrow", "明天"),
    ("week", "7 天内"),
    ("later", "以后"),
    ("nodate", "没有截止时间"),
]


@dataclass
class Item:
    a: Assignment
    color: int
    deadline_label: str
    deadline_iso: str = ""
    remaining: str = ""
    level: str = "normal"  # critical | soon | normal | overdue | none


@dataclass
class Board:
    groups: list[tuple[str, str, list[Item]]] = field(default_factory=list)
    done: list[Item] = field(default_factory=list)
    pending: int = 0
    within_24h: int = 0
    within_7d: int = 0
    overdue: int = 0
    next: Item | None = None


def course_color(course: str) -> int:
    """A stable colour slot per course name."""
    return zlib.crc32(course.encode()) % COURSE_COLORS


def build_board(assignments: list[Assignment], now: datetime, tz: tzinfo) -> Board:
    board = Board()
    buckets: dict[str, list[Item]] = {k: [] for k, _ in BUCKETS}
    today = now.astimezone(tz).date()

    for a in sorted(assignments, key=_sort_key):
        item = Item(
            a=a,
            color=course_color(a.course),
            deadline_label=fmt_deadline(a.deadline, tz) if a.deadline
            else (a.deadline_raw or "无截止时间"),
            deadline_iso=a.deadline.isoformat() if a.deadline else "",
        )
        if a.completed:
            board.done.append(item)
            continue
        if a.deadline is None:
            item.level = "none"
            buckets["nodate"].append(item)
            board.pending += 1
            continue
        remaining = a.deadline - now
        if remaining <= timedelta(0):
            item.level = "overdue"
            buckets["overdue"].append(item)
            board.overdue += 1
            continue

        board.pending += 1
        item.remaining = fmt_remaining(remaining)
        item.level = (
            "critical" if remaining <= timedelta(hours=5)
            else "soon" if remaining <= timedelta(hours=24)
            else "normal"
        )
        if remaining <= timedelta(hours=24):
            board.within_24h += 1
        if remaining <= timedelta(days=7):
            board.within_7d += 1
        if board.next is None:
            board.next = item

        day = a.deadline.astimezone(tz).date()
        if day == today:
            buckets["today"].append(item)
        elif day == today + timedelta(days=1):
            buckets["tomorrow"].append(item)
        elif remaining <= timedelta(days=7):
            buckets["week"].append(item)
        else:
            buckets["later"].append(item)

    board.groups = [(k, title, buckets[k]) for k, title in BUCKETS if buckets[k]]
    # Most recently due first among finished work.
    board.done.reverse()
    return board


def _sort_key(a: Assignment):
    # Deadlines first, in order; items without one go last.
    return (a.deadline is None, a.deadline.timestamp() if a.deadline else 0.0)


def relative_time(iso: str | None, now: datetime) -> str:
    if not iso:
        return "从未"
    seconds = (now - datetime.fromisoformat(iso)).total_seconds()
    if seconds < 60:
        return "刚刚"
    if seconds < 3600:
        return f"{int(seconds // 60)} 分钟前"
    if seconds < 86400:
        return f"{int(seconds // 3600)} 小时前"
    return f"{int(seconds // 86400)} 天前"
