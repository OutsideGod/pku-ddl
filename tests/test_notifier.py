from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from pku_ddl.channels import split_bark_url
from pku_ddl.fetcher import Assignment
from pku_ddl.notifier import (
    build_notice,
    due_reminders,
    fmt_deadline,
    fmt_remaining,
    next_reminder_at,
    parse_thresholds,
)

SH = ZoneInfo("Asia/Shanghai")

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone(timedelta(hours=8)))


def a(id, hours, completed=False):
    return Assignment(
        id=id, course="课程", title="作业" + id,
        deadline=NOW + timedelta(hours=hours) if hours is not None else None,
        deadline_raw=None, completed=completed, last_attempt=None,
    )


def test_parse_thresholds():
    assert parse_thresholds("24, 5，1.5") == [90, 300, 1440]
    assert parse_thresholds("5,5") == [300]
    for bad in ["", " , ", "0", "-1", "abc"]:
        with pytest.raises(ValueError):
            parse_thresholds(bad)


def test_only_unfinished_future_within_threshold():
    items = [a("in", 4), a("out", 6), a("done", 1, completed=True),
             a("past", -1), a("none", None)]
    got = due_reminders(items, [300], set(), NOW)
    assert [r.assignment.id for r in got] == ["in"]


def test_each_threshold_fires_once():
    items = [a("x", 4)]
    first = due_reminders(items, [60, 300], set(), NOW)
    assert len(first) == 1 and first[0].threshold_minutes == 300
    sent = set(first[0].keys)
    assert due_reminders(items, [60, 300], sent, NOW) == []
    # Later the 1h threshold is crossed: one more reminder.
    later = NOW + timedelta(hours=3, minutes=30)
    again = due_reminders(items, [60, 300], sent, later)
    assert len(again) == 1 and again[0].threshold_minutes == 60


def test_crossing_several_thresholds_sends_one_message():
    got = due_reminders([a("x", 0.5)], [60, 300, 1440], set(), NOW)
    assert len(got) == 1
    assert got[0].threshold_minutes == 60
    assert len(got[0].keys) == 3


def test_extended_deadline_reminds_again():
    first = due_reminders([a("x", 4)], [300], set(), NOW)
    sent = set(first[0].keys)
    extended = a("x", 4.5)
    assert len(due_reminders([extended], [300], sent, NOW)) == 1


def test_notice_text_and_urgency():
    r = due_reminders([a("x", 0.5)], [300], set(), NOW)[0]
    n = build_notice(r, SH, "https://example.test/")
    assert n.urgent and "30分钟" in n.title and "作业x" in n.title
    assert n.click == "https://example.test/"
    assert "周四" in n.body  # 2026-12-03 is a Thursday
    r = due_reminders([a("y", 4)], [300], set(), NOW)[0]
    assert not build_notice(r, SH).urgent


def test_fmt_deadline_uses_local_zone():
    utc = datetime(2026, 12, 6, 15, 59, tzinfo=UTC)
    assert fmt_deadline(utc, SH) == "12-06 周日 23:59"


def test_split_bark_url():
    assert split_bark_url("https://api.day.app/AbC123/") == ("https://api.day.app", "AbC123")
    assert split_bark_url("https://api.day.app/AbC123/标题/内容") == ("https://api.day.app", "AbC123")
    assert split_bark_url("http://bark.lan:8080") == ("http://bark.lan:8080", "")
    with pytest.raises(ValueError):
        split_bark_url("api.day.app/key")


def test_fmt_remaining():
    assert fmt_remaining(timedelta(days=2, hours=3)) == "2天3小时"
    assert fmt_remaining(timedelta(hours=4, minutes=5)) == "4小时5分"
    assert fmt_remaining(timedelta(minutes=7)) == "7分钟"
    assert fmt_remaining(timedelta(minutes=-7)) == "0分钟"


def test_next_reminder_at():
    items = [a("soon", 6), a("later", 30), a("done", 2, completed=True), a("none", None)]
    assert next_reminder_at(items, [300], set(), NOW) == NOW + timedelta(hours=1)
    # Already due (here: the "soon" 6h one, after a failed push) is not "next".
    assert next_reminder_at(items, [360 + 1, 60], set(), NOW) == NOW + timedelta(hours=5)
    sent = {("soon", items[0].deadline.isoformat(), 300)}
    assert next_reminder_at(items, [300], sent, NOW) == NOW + timedelta(hours=25)
    assert next_reminder_at([a("past", -1)], [300], set(), NOW) is None
