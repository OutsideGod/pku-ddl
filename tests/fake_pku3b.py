#!/usr/bin/env python3
"""Stand-in for `pku3b a ls --json`, for tests and local development.

Prints assignments whose deadlines are relative to the current time.
Set FAKE_PKU3B_FAIL=1 to simulate a login failure.
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

# Like pku3b, read and write UTF-8 whatever the system's code page.
for stream in (sys.stdin, sys.stdout, sys.stderr):
    stream.reconfigure(encoding="utf-8")

args = sys.argv[1:]
# Version and help output, as checked by the updater. FAKE_PKU3B_VERSION sets
# the version; FAKE_PKU3B_NO_JSON pretends to be a pku3b without `--json`.
if args == ["--version"]:
    print(f"pku3b {os.environ.get('FAKE_PKU3B_VERSION', '0.16.2')}\nbuild_target: fake")
    sys.exit(0)
if "--help" in args:
    if args[0] in ("assignment", "a"):
        print("Usage: pku3b assignment list [OPTIONS]")
        if not os.environ.get("FAKE_PKU3B_NO_JSON"):
            print("      --json  以 JSON 格式输出")
    elif args[0] == "init":
        print("Usage: pku3b init [OPTIONS]\n      --password-stdin")
    sys.exit(0)

# FAKE_PKU3B_FORCE_FAIL=1 fails only when the cache is bypassed, as when the
# password stopped working but pku3b still has a cached list.
if os.environ.get("FAKE_PKU3B_FAIL") or (os.environ.get("FAKE_PKU3B_FORCE_FAIL")
                                          and "--force" in args):
    print("Error: 登录失败，请运行 pku3b init", file=sys.stderr)
    sys.exit(1)

# With FAKE_PKU3B_STATE set, credentials are kept in that directory and
# `a ls` requires them; password "wrong" simulates a failed login.
state = os.environ.get("FAKE_PKU3B_STATE")
if state:
    cred = os.path.join(state, "cred.json")
    if args[:1] == ["init"]:
        user = args[args.index("--username") + 1]
        pw = sys.stdin.readline().rstrip("\n")
        with open(cred, "w", encoding="utf-8") as f:
            json.dump({"username": user, "password": pw}, f)
        print("Configuration initialized.")
        sys.exit(0)
    if args == ["config", "username"]:
        if not os.path.exists(cred):
            print("Error: fail to read config", file=sys.stderr)
            sys.exit(1)
        with open(cred, encoding="utf-8") as f:
            print(json.load(f)["username"])
        sys.exit(0)
    if args[:2] == ["cache", "clean"]:
        sys.exit(0)
    if not os.path.exists(cred):
        saved = {}
    else:
        with open(cred, encoding="utf-8") as f:
            saved = json.load(f)
    if saved.get("password", "wrong") == "wrong":
        print("Error: IAAA 登录失败：用户名或密码错误", file=sys.stderr)
        sys.exit(1)

if "--json" not in sys.argv:
    print("fake pku3b only supports `a ls --json`", file=sys.stderr)
    sys.exit(2)

tz = timezone(timedelta(hours=8))
# A fixed base time keeps deadlines identical across runs within one test.
base = os.environ.get("FAKE_PKU3B_BASE")
now = (datetime.fromisoformat(base) if base else datetime.now(tz)).astimezone(tz).replace(microsecond=0)


# Ids listed in FAKE_PKU3B_SUBMITTED only show as submitted with --force, as
# if pku3b's cache predates the submission.
fresh_submitted = os.environ.get("FAKE_PKU3B_SUBMITTED", "").split(",") if "--force" in args else []


def item(id, course, title, delta, completed=False):
    dl = now + delta if delta is not None else None
    completed = completed or id in fresh_submitted
    return {
        "id": id,
        "course_id": "c-" + id,
        "course": course,
        "title": title,
        "deadline": dl.isoformat() if dl else None,
        "deadline_raw": dl.strftime("%Y年%m月%d日 %H:%M") if dl else None,
        "completed": completed,
        "last_attempt": "2026-12-01 20:00" if completed else None,
        "descriptions": [],
        "attachments": [],
    }


print(json.dumps([
    item("a1", "数学分析 (II)", "第十二周作业", timedelta(hours=3, minutes=20)),
    item("a2", "数据结构与算法", "Lab 5", timedelta(hours=20)),
    item("a3", "计算概论", "期末大作业", timedelta(days=6)),
    item("a4", "大学英语", "Essay draft", timedelta(hours=-2)),
    item("a5", "普通物理", "习题 9", timedelta(days=-1), completed=True),
    item("a6", "思想道德与法治", "读书报告", None),
], ensure_ascii=False))
