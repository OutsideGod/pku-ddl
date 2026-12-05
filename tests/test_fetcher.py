import json

from pku_ddl.fetcher import parse_assignments


def item(deadline):
    return {"id": "a1", "course": "数学分析 (II)", "title": "作业", "deadline": deadline,
            "deadline_raw": "2026年12月5日 下午11:59", "completed": False,
            "last_attempt": None}


def test_deadlines_are_beijing_time_whatever_the_machine_zone():
    # pku3b reads the website's "23:59" in the machine's zone; on Windows that
    # may not be Beijing time even with TZ set.
    for local in ("+08:00", "-05:00", "+00:00"):
        [a] = parse_assignments(json.dumps([item(f"2026-12-05T23:59:00{local}")]))
        assert a.deadline.isoformat() == "2026-12-05T23:59:00+08:00"


def test_missing_and_malformed_items():
    raw = json.dumps([item(None), {"title": "no id"}, item("not a time"), "junk"])
    [a] = parse_assignments(raw)
    assert a.deadline is None and a.course == "数学分析 (II)"
