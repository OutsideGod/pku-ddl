"""SQLite storage: settings, the last fetched snapshot and sent reminders."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

from .config import SETTING_DEFAULTS, setting_default

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sent_v2 (
    channel TEXT NOT NULL,
    assignment_id TEXT NOT NULL,
    deadline TEXT NOT NULL,
    threshold_minutes INTEGER NOT NULL,
    sent_at TEXT NOT NULL,
    PRIMARY KEY (channel, assignment_id, deadline, threshold_minutes)
);
"""


def utcnow_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        # The database holds push tokens: keep it private to this user.
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(mode=0o600, exist_ok=True)
        if os.name == "posix":
            os.chmod(path, 0o600)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.executescript(_SCHEMA)
        self._migrate()
        self._db.commit()

    def _migrate(self) -> None:
        # Settings that no longer exist.
        self._db.execute(
            "DELETE FROM settings WHERE key IN"
            " ('bark_critical', 'bark_final_hour', 'pku3b_auto_update')")

    # -- settings ---------------------------------------------------------
    def get_setting(self, key: str) -> str:
        if key not in SETTING_DEFAULTS:
            raise KeyError(key)
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        return row[0] if row else setting_default(key)

    def settings(self) -> dict[str, str]:
        return {k: self.get_setting(k) for k in SETTING_DEFAULTS}

    def set_settings(self, values: dict[str, str]) -> None:
        unknown = set(values) - set(SETTING_DEFAULTS)
        if unknown:
            raise KeyError(", ".join(sorted(unknown)))
        with self._lock, self._db:
            self._db.executemany(
                "INSERT INTO settings (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                list(values.items()),
            )

    # -- state ------------------------------------------------------------
    def get_state(self, key: str, default=None):
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM state WHERE key = ?", (key,)
            ).fetchone()
        return json.loads(row[0]) if row else default

    def set_state(self, key: str, value) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO state (key, value) VALUES (?, ?)"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )

    # -- sent reminders ---------------------------------------------------
    def sent_keys(self, channel: str) -> set[tuple[str, str, int]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT assignment_id, deadline, threshold_minutes FROM sent_v2"
                " WHERE channel = ?",
                (channel,),
            ).fetchall()
        return {(a, d, int(t)) for a, d, t in rows}

    def mark_sent(self, channel: str, keys: list[tuple[str, str, int]]) -> None:
        now = utcnow_iso()
        with self._lock, self._db:
            self._db.executemany(
                "INSERT OR IGNORE INTO sent_v2"
                " (channel, assignment_id, deadline, threshold_minutes, sent_at)"
                " VALUES (?, ?, ?, ?, ?)",
                [(channel, a, d, t, now) for a, d, t in keys],
            )
