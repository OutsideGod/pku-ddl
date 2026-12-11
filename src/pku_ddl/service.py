"""One fetch-and-notify cycle, plus the background loop that repeats it."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import threading
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .channels import CHANNELS
from .config import Config
from .fetcher import (
    Assignment,
    FetchError,
    MissingPku3b,
    fetch_assignments,
    get_username,
    set_credentials,
)
from .notifier import (
    PushError,
    Reminder,
    build_notice,
    due_reminders,
    next_reminder_at,
    parse_thresholds,
    test_notice,
)
from .store import Store, utcnow_iso
from .updater import Pku3b, Probe, Release, UpdateError, is_newer, probe

log = logging.getLogger("pku_ddl")


# How old a snapshot may be and still be reminded from when pku3b fails.
SNAPSHOT_MAX_AGE = timedelta(hours=24)
# How often to look for a new pku3b while fetching fails.
FAILING_UPDATE_INTERVAL = timedelta(hours=1)

class Service:
    def __init__(self, cfg: Config, store: Store):
        self.cfg = cfg
        self.store = store
        self.tz = ZoneInfo(cfg.timezone)
        self._run_lock = threading.Lock()
        self._update_lock = threading.Lock()
        self._wake: asyncio.Event | None = None
        self.pku3b = Pku3b(cfg.pku3b_bin, cfg.data_dir, cfg.pku3b_repo, cfg.github_api,
                           cfg.pku3b_upstream)
        self.pku3b.drop_outdated_copy()
        self._probe_cache: tuple[tuple, Probe] | None = None

    @property
    def pku3b_bin(self) -> str:
        return self.pku3b.binary()

    # -- snapshot ---------------------------------------------------------
    def assignments(self) -> list[Assignment]:
        raw = self.store.get_state("assignments", [])
        return [Assignment.from_json(d) for d in raw]

    def status(self) -> dict:
        return {
            "fetched_at": self.store.get_state("fetched_at"),
            "last_run_at": self.store.get_state("last_run_at"),
            "fetch_error": self.store.get_state("fetch_error"),
            "notify_error": self.store.get_state("notify_error"),
        }

    # -- one cycle --------------------------------------------------------
    def run_once(self, force: bool = False, wait: bool = False) -> bool:
        """Fetch assignments, then send due reminders. Never raises.

        If a run is already in progress, skip (background checks) or, with
        ``wait``, run after it (user actions, which should see fresh data).
        Returns whether this call ran."""
        timeout = 2 * self.cfg.pku3b_timeout + 60 if wait else 0
        if not self._run_lock.acquire(blocking=wait, timeout=timeout if wait else -1):
            log.info("a run is already in progress, skipping")
            return False
        try:
            self._run_once(force)
        except Exception as e:  # never let the background loop die
            log.exception("run failed")
            self.store.set_state("fetch_error", f"运行时出现意外错误（{type(e).__name__}），详见服务日志")
        finally:
            self._run_lock.release()
        return True

    def _run_once(self, force: bool) -> None:
        self.store.set_state("last_run_at", utcnow_iso())
        items = self._fetch(force)
        unchecked = items is None
        if items is not None and not force and self._any_due(items):
            # pku3b's cache may be up to an hour old: check the work has not
            # been submitted in the meantime before reminding about it.
            fresh = self._fetch(force=True)
            if fresh is None:
                unchecked = True
            else:
                items = fresh
        if items is None:
            items = self._recent_snapshot()
        if items is not None:
            # When the check failed (e.g. the password no longer works), remind
            # from what is known: a reminder about finished work is better
            # than a silently missed deadline.
            self.notify(items, unchecked=unchecked)

    def _recent_snapshot(self) -> list[Assignment] | None:
        """The stored snapshot, if it is recent enough to remind from."""
        fetched = self.store.get_state("fetched_at")
        if not fetched:
            return None
        if datetime.now(UTC) - datetime.fromisoformat(fetched) > SNAPSHOT_MAX_AGE:
            return None
        return self.assignments()

    def _fetch(self, force: bool) -> list[Assignment] | None:
        """Fetch and store a new snapshot. On failure keep the old one and
        return None."""
        try:
            items = fetch_assignments(
                self.pku3b_bin,
                self.cfg.timezone,
                force=force,
                timeout=self.cfg.pku3b_timeout,
            )
        except FetchError as e:
            msg = str(e)
            if isinstance(e, MissingPku3b):
                msg += ("可以在“设置 → pku3b 与更新”里下载。" if self.pku3b.managed
                        else "请检查环境变量 PKU3B_BIN。")
            log.warning("fetch failed: %s", msg)
            self.store.set_state("fetch_error", msg)
            return None
        self.store.set_state("assignments", [a.to_json() for a in items])
        self.store.set_state("fetched_at", utcnow_iso())
        self.store.set_state("fetch_error", None)
        log.info("fetched %d assignments%s", len(items), " (bypassing cache)" if force else "")
        return items

    def _due(self, items: list[Assignment]) -> dict[str, list[Reminder]]:
        """Reminders each enabled channel has yet to send. Each channel keeps
        its own record, so a failing channel is retried next cycle without
        repeating messages on the working ones. Raises ValueError on bad
        thresholds."""
        s = self.store.settings()
        thresholds = parse_thresholds(s["thresholds_hours"])
        now = datetime.now(UTC)
        due = {}
        for name, ch in CHANNELS.items():
            if ch.ready(s):
                reminders = due_reminders(items, thresholds, self.store.sent_keys(name), now)
                if reminders:
                    due[name] = reminders
        return due

    def _any_due(self, items: list[Assignment]) -> bool:
        try:
            return bool(self._due(items))
        except ValueError:
            return False  # reported by notify()

    def next_reminder_at(self) -> datetime | None:
        """When the next reminder on an enabled channel becomes due."""
        s = self.store.settings()
        try:
            thresholds = parse_thresholds(s["thresholds_hours"])
        except ValueError:
            return None
        items, now = self.assignments(), datetime.now(UTC)
        times = [at for name, ch in CHANNELS.items() if ch.ready(s)
                 if (at := next_reminder_at(items, thresholds, self.store.sent_keys(name), now))]
        return min(times, default=None)

    def seconds_to_next_run(self) -> float:
        """The check interval, cut short to wake up right when the next
        reminder is due, so reminders go out on time."""
        try:
            seconds = max(1, int(self.store.get_setting("interval_minutes"))) * 60
        except ValueError:
            seconds = 15 * 60
        at = self.next_reminder_at()
        if at is not None:
            seconds = min(seconds, max(1.0, (at - datetime.now(UTC)).total_seconds() + 1))
        return seconds

    def notify(self, items: list[Assignment], unchecked: bool = False) -> None:
        s = self.store.settings()
        try:
            due = self._due(items)
        except ValueError as e:
            self.store.set_state("notify_error", f"提醒阈值无效：{e}")
            return
        errors = []
        for name, reminders in due.items():
            ch = CHANNELS[name]
            for r in reminders:
                try:
                    ch.deliver(s, build_notice(r, self.tz, s["public_url"], unchecked))
                except PushError as e:
                    log.warning("%s push failed: %s", name, e)
                    errors.append(f"{ch.name}：{e}")
                    break
                self.store.mark_sent(name, list(r.keys))
                log.info("reminded via %s: %s", name, r.assignment.id)
        self.store.set_state("notify_error", "；".join(errors) or None)

    def username(self) -> str | None:
        return get_username(self.pku3b_bin)

    def update_account(self, username: str, password: str) -> str | None:
        """Save new credentials into pku3b and try them right away.

        Returns None on success, else an error message. The password is only
        handed to pku3b over stdin; it is never stored or logged here.
        """
        try:
            set_credentials(self.pku3b_bin, username, password)
        except FetchError as e:
            return f"保存账号失败：{e}"
        log.info("pku3b account updated")
        self.run_once(force=True, wait=True)
        err = self.store.get_state("fetch_error")
        return f"账号已保存，但登录或抓取失败：\n{err}" if err else None

    def send_test(self, channel: str) -> None:
        if channel not in CHANNELS:
            raise PushError("未知的推送渠道")
        s = self.store.settings()
        CHANNELS[channel].deliver(s, test_notice(s["public_url"]))

    # -- pku3b updates ----------------------------------------------------
    def probe(self) -> Probe:
        """Version and capabilities of the pku3b in use (cached per file)."""
        binary = self.pku3b_bin
        try:
            st = os.stat(shutil.which(binary) or binary)
            key = (binary, st.st_mtime_ns, st.st_size)
        except OSError:
            key = (binary, None, None)
        if self._probe_cache is None or self._probe_cache[0] != key:
            self._probe_cache = (key, probe(binary))
        return self._probe_cache[1]

    def update_info(self) -> dict:
        info = self.store.get_state("update") or {}
        current = self.probe()
        return {
            **info,
            "probe": current,
            "managed": self.pku3b.managed,
            "binary": self.pku3b_bin,
            "repo": self.pku3b.repo,
            "upstream": self.pku3b.upstream,
            "official_ahead": is_newer(info.get("official"), info.get("latest")),
            "available": is_newer(info.get("latest"), current.version),
        }

    def check_update(self) -> Release:
        """Look up the latest pku3b release and remember it. Raises UpdateError."""
        info = {**(self.store.get_state("update") or {}), "attempted_at": utcnow_iso()}
        try:
            release = self.pku3b.latest()
        except UpdateError as e:
            self.store.set_state("update", {**info, "error": f"检查更新失败：{e}"})
            raise
        official = None
        if self.pku3b.upstream:
            try:
                official = self.pku3b.latest(self.pku3b.upstream).version
            except UpdateError as e:
                log.info("official pku3b version unavailable: %s", e)
        info.update(checked_at=info["attempted_at"], latest=release.version, page=release.page,
                    published_at=release.published_at, official=official, error=None)
        self.store.set_state("update", info)
        return release

    def install_update(self, release: Release | None = None) -> str:
        """Install the latest pku3b if it is newer (or nothing usable is
        installed), then fetch once with it. Returns the installed version.
        Raises UpdateError."""
        if not self._update_lock.acquire(blocking=False):
            raise UpdateError("正在更新，请稍候")
        try:
            release = release or self.check_update()
            current = self.probe()
            if current.ok and not is_newer(release.version, current.version):
                raise UpdateError(f"已经是最新版本 {current.version}")
            try:
                installed = self.pku3b.install(release)
            except UpdateError as e:
                self.store.set_state("update", {**self.store.get_state("update"),
                                                "error": f"更新没有完成：{e}"})
                raise
            log.info("pku3b updated to %s", installed.version)
            self.store.set_state("update", {**self.store.get_state("update"), "error": None,
                                            "installed": installed.version,
                                            "installed_at": utcnow_iso()})
        finally:
            self._update_lock.release()
        self.run_once(wait=True)  # make sure the new version works
        return installed.version

    def auto_update(self) -> None:
        """Every few hours (as set on the settings page), look for a new pku3b
        and install it when pku-ddl manages pku3b. While fetching fails, look
        every hour: a change at PKU may need a newer pku3b."""
        try:
            hours = int(self.store.get_setting("pku3b_update_hours"))
        except ValueError:
            hours = 12
        if hours <= 0:
            return
        wait = timedelta(hours=hours)
        if self.store.get_state("fetch_error"):
            wait = min(wait, FAILING_UPDATE_INTERVAL)
        last = (self.store.get_state("update") or {}).get("attempted_at")
        if last and datetime.now(UTC) - datetime.fromisoformat(last) < wait:
            return
        try:
            release = self.check_update()
            if self.pku3b.managed and is_newer(release.version, self.probe().version):
                self.install_update(release)
        except UpdateError as e:
            log.warning("pku3b update: %s", e)
        except Exception:
            log.exception("pku3b update failed")

    # -- background loop --------------------------------------------------
    def wake(self) -> None:
        """Make the loop re-read its interval right away (after settings change)."""
        if self._wake is not None:
            self._wake.set()

    async def loop(self) -> None:
        self._wake = asyncio.Event()
        while True:
            await asyncio.to_thread(self.run_once)
            await asyncio.to_thread(self.auto_update)
            seconds = self.seconds_to_next_run()
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=seconds)
