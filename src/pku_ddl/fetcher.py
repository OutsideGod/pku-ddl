"""Run ``pku3b a ls --json`` and parse its output."""

from __future__ import annotations

import dataclasses
import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime
from zoneinfo import ZoneInfo


class FetchError(RuntimeError):
    pass


class MissingPku3b(FetchError):
    pass


@dataclass(frozen=True)
class Assignment:
    id: str
    course: str
    title: str
    deadline: datetime | None  # timezone-aware
    deadline_raw: str | None
    completed: bool
    last_attempt: str | None

    def to_json(self) -> dict:
        d = asdict(self)
        d["deadline"] = self.deadline.isoformat() if self.deadline else None
        return d

    @classmethod
    def from_json(cls, d: dict) -> Assignment:
        deadline = d.get("deadline")
        return cls(
            id=str(d["id"]),
            course=str(d.get("course") or ""),
            title=str(d.get("title") or ""),
            deadline=datetime.fromisoformat(deadline) if deadline else None,
            deadline_raw=d.get("deadline_raw"),
            completed=bool(d.get("completed")),
            last_attempt=d.get("last_attempt"),
        )


def parse_assignments(raw: str, timezone: str = "Asia/Shanghai") -> list[Assignment]:
    """Parse `pku3b a ls --json`. pku3b reads the course website's times as
    local time of the machine it runs on, which pku-ddl sets with TZ; Windows
    ignores TZ, so keep the clock time and put it in ``timezone``."""
    tz = ZoneInfo(timezone)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise FetchError(
            "pku3b 没有输出 JSON。请确认使用的 pku3b 版本支持 `a ls --json`。"
        ) from e
    if not isinstance(data, list):
        raise FetchError("pku3b 的 JSON 输出格式不符合预期")
    items = []
    for d in data:
        try:
            a = Assignment.from_json(d)
        except (AttributeError, KeyError, TypeError, ValueError):
            continue  # skip a malformed item rather than failing the whole run
        if a.deadline is not None:
            a = dataclasses.replace(a, deadline=a.deadline.replace(tzinfo=tz))
        items.append(a)
    return items


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _run_pku3b(
    pku3b_bin: str,
    args: list[str],
    timezone: str = "Asia/Shanghai",
    timeout: int = 180,
    stdin_text: str | None = None,
) -> str:
    """Run pku3b and return stdout. stdout is always a pipe (pku3b may fail
    writing to a regular file). Secrets go through stdin, never argv."""
    env = dict(os.environ, TZ=timezone, NO_COLOR="1")
    try:
        proc = subprocess.run(
            [pku3b_bin, *args],
            env=env,
            # never block on an interactive prompt
            input=stdin_text if stdin_text is not None else "",
            capture_output=True,
            text=True,
            encoding="utf-8",  # pku3b speaks UTF-8, whatever the system's code page
            errors="replace",
            timeout=timeout,
            # no console window flashing up when run in the background on Windows
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as e:
        raise MissingPku3b(f"找不到 pku3b（{pku3b_bin}）。") from e
    except subprocess.TimeoutExpired as e:
        raise FetchError(f"pku3b 运行超过 {timeout} 秒，已终止") from e
    if proc.returncode != 0:
        detail = _ANSI.sub("", proc.stderr or proc.stdout).strip().splitlines()
        tail = "\n".join(detail[-5:]) if detail else "(无输出)"
        raise FetchError(f"pku3b 退出码 {proc.returncode}：\n{tail}")
    return proc.stdout


def fetch_assignments(
    pku3b_bin: str, timezone: str, force: bool = False, timeout: int = 180
) -> list[Assignment]:
    args = ["assignment"]
    if force:
        args.append("--force")
    args += ["list", "--all", "--json"]
    return parse_assignments(_run_pku3b(pku3b_bin, args, timezone, timeout), timezone)


def get_username(pku3b_bin: str) -> str | None:
    """The student ID pku3b is configured with, or None if not initialized."""
    try:
        out = _run_pku3b(pku3b_bin, ["config", "username"], timeout=15)
    except FetchError:
        return None
    return _ANSI.sub("", out).strip() or None


def set_credentials(pku3b_bin: str, username: str, password: str) -> None:
    """Save credentials with `pku3b init --password-stdin`, then drop cached
    sessions so the next fetch really logs in with the new password."""
    _run_pku3b(
        pku3b_bin,
        ["init", "--username", username, "--password-stdin"],
        timeout=30,
        stdin_text=password + "\n",
    )
    _run_pku3b(pku3b_bin, ["cache", "clean"], timeout=30)
