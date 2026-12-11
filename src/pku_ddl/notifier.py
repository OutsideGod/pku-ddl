"""Decide which reminders are due and deliver them through push channels."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from .fetcher import Assignment

WEEKDAYS = "一二三四五六日"


@dataclass(frozen=True)
class Reminder:
    assignment: Assignment
    threshold_minutes: int
    remaining: timedelta
    # Every (id, deadline, threshold) key this reminder covers. When several
    # thresholds are crossed at once only one message is sent.
    keys: tuple[tuple[str, str, int], ...]


@dataclass(frozen=True)
class Notice:
    """A channel-neutral notification."""
    title: str
    body: str
    urgent: bool = False  # under one hour left
    click: str = ""
    test: bool = False


def parse_thresholds(text: str) -> list[int]:
    """Parse "24, 5, 1.5" (hours) into sorted, de-duplicated minutes."""
    minutes = set()
    for part in text.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        value = float(part)
        if value <= 0:
            raise ValueError("提醒阈值必须大于 0")
        minutes.add(round(value * 60))
    if not minutes:
        raise ValueError("至少需要一个提醒阈值")
    return sorted(minutes)


def due_reminders(
    assignments: list[Assignment],
    thresholds_minutes: list[int],
    sent: set[tuple[str, str, int]],
    now: datetime,
) -> list[Reminder]:
    """Return reminders to send now.

    A reminder is due once an unfinished assignment's remaining time drops to
    or below a threshold. Each threshold fires once per (assignment, deadline),
    so an extended deadline is reminded about again.
    """
    out = []
    for a in assignments:
        if a.completed or a.deadline is None:
            continue
        remaining = a.deadline - now
        if remaining <= timedelta(0):
            continue
        crossed = [t for t in thresholds_minutes if remaining <= timedelta(minutes=t)]
        if not crossed:
            continue
        dl = a.deadline.isoformat()
        keys = tuple((a.id, dl, t) for t in crossed)
        if all(k in sent for k in keys):
            continue
        out.append(Reminder(a, min(crossed), remaining, keys))
    out.sort(key=lambda r: r.remaining)
    return out


def next_reminder_at(
    assignments: list[Assignment],
    thresholds_minutes: list[int],
    sent: set[tuple[str, str, int]],
    now: datetime,
) -> datetime | None:
    """When the next reminder after ``now`` becomes due, if any. Reminders
    already due (say, after a failed push) are not counted: those are retried
    at the usual check interval."""
    times = []
    for a in assignments:
        if a.completed or a.deadline is None:
            continue
        dl = a.deadline.isoformat()
        for t in thresholds_minutes:
            at = a.deadline - timedelta(minutes=t)
            if at > now and (a.id, dl, t) not in sent:
                times.append(at)
    return min(times, default=None)


def fmt_remaining(delta: timedelta) -> str:
    total = max(int(delta.total_seconds()), 0) // 60
    days, rest = divmod(total, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days}天{hours}小时"
    if hours:
        return f"{hours}小时{minutes}分"
    return f"{minutes}分钟"


def fmt_deadline(dt: datetime, tz: tzinfo) -> str:
    local = dt.astimezone(tz)
    return f"{local:%m-%d} 周{WEEKDAYS[local.weekday()]} {local:%H:%M}"


UNCHECKED_NOTE = "教学网登录失败，没能确认是否已提交，请检查 PKU DDL 的账号设置"


def build_notice(r: Reminder, tz: tzinfo, public_url: str = "",
                 unchecked: bool = False) -> Notice:
    a = r.assignment
    body = f"{a.course}\n截止 {fmt_deadline(a.deadline, tz)}"
    if unchecked:
        body += f"\n{UNCHECKED_NOTE}"
    return Notice(
        title=f"DDL 还剩 {fmt_remaining(r.remaining)} · {a.title}",
        body=body,
        urgent=r.remaining <= timedelta(hours=1),
        click=public_url,
    )


def test_notice(public_url: str = "") -> Notice:
    return Notice(
        title="PKU DDL 测试推送",
        body="收到这条消息说明推送配置正确。",
        click=public_url,
        test=True,
    )


class PushError(RuntimeError):
    pass
