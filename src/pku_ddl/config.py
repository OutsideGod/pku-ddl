"""Startup configuration, read from environment variables.

These are deployment-level options that cannot be changed from the web page.
Everything a user may want to tweak at runtime lives in :mod:`pku_ddl.store`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .channels import channel_secret_keys, channel_setting_defaults


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def default_data_dir() -> Path:
    """Per-user data directory: ~/.local/share/pku-ddl, or %LOCALAPPDATA%\\pku-ddl."""
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "pku-ddl"


def local_address(host: str) -> str:
    """Where this machine reaches a server listening on ``host``."""
    return "127.0.0.1" if host in ("", "0.0.0.0", "::") else host


def page_url(host: str, port: int) -> str:
    """The web page's address, as opened on this machine."""
    host = local_address(host)
    return f"http://{f'[{host}]' if ':' in host else host}:{port}/"


DEFAULT_PKU3B_REPO = "OutsideGod/pku3b"


@dataclass(frozen=True)
class Config:
    data_dir: Path
    host: str
    port: int
    # Optional HTTP Basic password for the web page and API. Empty = no auth.
    password: str
    username: str
    # pku3b binary to use. Empty: pku-ddl manages (and updates) its own copy
    # in <data dir>/bin, falling back to pku3b on PATH.
    pku3b_bin: str
    # Time zone the course website uses. pku3b interprets deadlines in the
    # process-local time zone, so we run it with TZ set to this value.
    timezone: str
    pku3b_timeout: int
    # GitHub repository whose releases provide pku3b updates: builds of the
    # official pku3b plus what pku-ddl needs, following each official release.
    pku3b_repo: str = DEFAULT_PKU3B_REPO
    # The official pku3b, whose latest version is shown for reference.
    pku3b_upstream: str = "sshwy/pku3b"
    github_api: str = "https://api.github.com"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "pku-ddl.sqlite3"

    @classmethod
    def from_env(cls) -> Config:
        return cls(
            data_dir=Path(_env("PKU_DDL_DATA_DIR")) if _env("PKU_DDL_DATA_DIR") else default_data_dir(),
            host=_env("PKU_DDL_HOST", "127.0.0.1"),
            port=int(_env("PKU_DDL_PORT", "8080")),
            password=_env("PKU_DDL_PASSWORD"),
            username=_env("PKU_DDL_USERNAME", "admin"),
            pku3b_bin=_env("PKU3B_BIN"),
            timezone=_env("PKU_DDL_TZ", "Asia/Shanghai"),
            pku3b_timeout=int(_env("PKU3B_TIMEOUT", "180")),
            pku3b_repo=_env("PKU3B_REPO", DEFAULT_PKU3B_REPO),
            pku3b_upstream=_env("PKU3B_UPSTREAM", "sshwy/pku3b"),
            github_api=_env("PKU_DDL_GITHUB_API", "https://api.github.com"),
        )


# Runtime settings and their defaults. Each can be pre-seeded with an
# environment variable PKU_DDL_<KEY upper-cased>, which only applies until the
# value is first saved from the web page. Push channel settings are declared
# in channels.py.
GENERAL_DEFAULTS: dict[str, str] = {
    # Comma-separated reminder thresholds, in hours before the deadline.
    "thresholds_hours": "5",
    "interval_minutes": "15",
    # URL of this web page, used as the click target of notifications.
    "public_url": "",
    # Hours between automatic pku3b update checks (0: off). New versions are
    # installed automatically when pku-ddl manages pku3b.
    "pku3b_update_hours": "24",
}

SETTING_DEFAULTS: dict[str, str] = {**GENERAL_DEFAULTS, **channel_setting_defaults()}
SECRET_SETTINGS: set[str] = channel_secret_keys()


def setting_default(key: str) -> str:
    return _env(f"PKU_DDL_{key.upper()}", SETTING_DEFAULTS[key])
