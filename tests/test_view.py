from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pku_ddl.fetcher import Assignment
from pku_ddl.view import build_board, course_color, relative_time

SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 12, 3, 20, 0, tzinfo=SH)  # Thursday evening


def a(id, deadline=None, completed=False, course="课程"):
    return Assignment(id=id, course=course, title=id, deadline=deadline,
                      deadline_raw=None, completed=completed, last_attempt=None)


def test_buckets_by_local_day():
    items = [
        a("later", NOW + timedelta(days=9)),
        a("nodate"),
        a("today", NOW.replace(hour=23, minute=59)),
        a("tomorrow", NOW + timedelta(days=1)),
        a("week", NOW + timedelta(days=3)),
        a("overdue", NOW - timedelta(hours=1)),
        a("done", NOW + timedelta(hours=1), completed=True),
    ]
    b = build_board(items, NOW, SH)
    got = {key: [i.a.id for i in its] for key, _, its in b.groups}
    assert got == {
        "overdue": ["overdue"], "today": ["today"], "tomorrow": ["tomorrow"],
        "week": ["week"], "later": ["later"], "nodate": ["nodate"],
    }
    assert [k for k, _, _ in b.groups] == ["overdue", "today", "tomorrow", "week", "later", "nodate"]
    assert [i.a.id for i in b.done] == ["done"]
    assert b.next.a.id == "today"
    assert b.pending == 5  # today, tomorrow, week, later, nodate
    assert b.overdue == 1
    assert b.within_24h == 2 and b.within_7d == 3


def test_levels():
    b = build_board([a("x", NOW + timedelta(hours=4)), a("y", NOW + timedelta(hours=10)),
                     a("z", NOW + timedelta(days=3))], NOW, SH)
    levels = {i.a.id: i.level for _, _, its in b.groups for i in its}
    assert levels == {"x": "critical", "y": "soon", "z": "normal"}


def test_course_color_is_stable():
    assert course_color("数据结构与算法 (A)") == course_color("数据结构与算法 (A)")
    assert 0 <= course_color("任意课程") < 8


def test_relative_time():
    assert relative_time(None, NOW) == "从未"
    assert relative_time((NOW - timedelta(seconds=10)).isoformat(), NOW) == "刚刚"
    assert relative_time((NOW - timedelta(minutes=5)).isoformat(), NOW) == "5 分钟前"
    assert relative_time((NOW - timedelta(hours=3)).isoformat(), NOW) == "3 小时前"
