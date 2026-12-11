"""Find out which pku3b is in use and keep it up to date from GitHub releases.

Unless ``PKU3B_BIN`` names a binary, pku-ddl manages its own copy of pku3b in
``<data dir>/bin``. A release is installed only after the new binary has been
run and shown to support everything pku-ddl needs, so an update can never
break fetching; the previous binary is kept next to it as ``*.old``.
"""

from __future__ import annotations

import io
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

# (arguments, text the output must contain, what it is for)
REQUIRED_FEATURES = (
    (["assignment", "list", "--help"], "--json", "a ls --json"),
    (["init", "--help"], "--password-stdin", "init --password-stdin"),
)
MAX_DOWNLOAD = 64 * 1024 * 1024
# Choices for how often to look for updates, in hours; 0 turns it off.
UPDATE_INTERVALS = ((0, "关闭"), (6, "每 6 小时"), (12, "每 12 小时"), (24, "每天"), (72, "每 3 天"), (168, "每周"))


class UpdateError(RuntimeError):
    pass


class NotFound(UpdateError):
    pass


@dataclass(frozen=True)
class Probe:
    """What running a pku3b binary told us."""
    version: str | None
    missing: tuple[str, ...] = ()
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.version is not None and not self.missing and not self.error


@dataclass(frozen=True)
class Release:
    version: str
    page: str
    published_at: str
    asset_url: str | None  # build for this platform, if there is one


def parse_version(text: str | None) -> tuple[int, ...] | None:
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in m.groups()) if m else None


def is_newer(candidate: str | None, current: str | None) -> bool:
    new, old = parse_version(candidate), parse_version(current)
    return new is not None and (old is None or new > old)


def platform_target() -> tuple[str, str] | None:
    """The release target and archive type built for this machine."""
    system, machine = platform.system(), platform.machine().lower()
    if system == "Linux" and machine in ("x86_64", "amd64"):
        return "x86_64-unknown-linux-gnu", ".tar.gz"
    if system == "Darwin" and machine in ("arm64", "aarch64"):
        return "aarch64-apple-darwin", ".tar.gz"
    if system == "Windows" and machine in ("amd64", "x86_64"):
        return "x86_64-pc-windows-msvc", ".zip"
    return None


def _run(binary: str, args: list[str]) -> str:
    proc = subprocess.run(
        [binary, *args], input="", capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=dict(os.environ, NO_COLOR="1"),
    )
    if proc.returncode != 0:
        raise OSError((proc.stderr or proc.stdout).strip()[-300:] or f"exit {proc.returncode}")
    return proc.stdout


def probe(binary: str) -> Probe:
    try:
        version = parse_version(_run(binary, ["--version"]))
    except FileNotFoundError:
        return Probe(None, error="找不到 pku3b")
    except (OSError, subprocess.SubprocessError) as e:
        return Probe(None, error=f"无法运行 pku3b：{e}")
    if version is None:
        return Probe(None, error="无法识别 pku3b 的版本号")
    missing = []
    for args, needle, feature in REQUIRED_FEATURES:
        try:
            if needle not in _run(binary, args):
                missing.append(feature)
        except (OSError, subprocess.SubprocessError):
            missing.append(feature)
    return Probe(".".join(map(str, version)), tuple(missing))


class Pku3b:
    """The pku3b binary pku-ddl runs, and its updates."""

    def __init__(self, explicit_bin: str, data_dir: Path, repo: str, api: str,
                 upstream: str = ""):
        self.explicit = explicit_bin
        exe = "pku3b.exe" if os.name == "nt" else "pku3b"
        self.managed_path = data_dir / "bin" / exe
        # Releases are installed from `repo`; `upstream` is the official
        # pku3b, whose version is shown for reference.
        self.repo = repo
        self.upstream = upstream if upstream and upstream != repo else ""
        self.api = api.rstrip("/")

    @property
    def managed(self) -> bool:
        """Whether pku-ddl may install updates (PKU3B_BIN is not set)."""
        return not self.explicit

    def binary(self) -> str:
        if self.explicit:
            return self.explicit
        if self.managed_path.exists():
            return str(self.managed_path)
        return shutil.which("pku3b") or "pku3b"

    def drop_outdated_copy(self) -> None:
        """Stop using a downloaded pku3b once the system one (e.g. the one in
        an upgraded Docker image) is at least as new and works."""
        system = shutil.which("pku3b")
        if self.explicit or not system or not self.managed_path.exists():
            return
        mine, theirs = probe(str(self.managed_path)), probe(system)
        if theirs.ok and (not mine.ok or not is_newer(mine.version, theirs.version)):
            os.replace(self.managed_path,
                       self.managed_path.with_name(self.managed_path.name + ".old"))

    # -- releases -----------------------------------------------------------
    def _get(self, url: str, accept: str) -> bytes:
        req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "pku-ddl"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = resp.read(MAX_DOWNLOAD + 1)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise NotFound("GitHub 上没有这个地址") from e
            if e.code in (403, 429):
                raise UpdateError("GitHub 暂时拒绝了请求（可能是查询太频繁），请过一会儿再试") from e
            raise UpdateError(f"GitHub 返回 HTTP {e.code}") from e
        except (urllib.error.URLError, OSError) as e:
            reason = getattr(e, "reason", None) or e
            raise UpdateError(f"连不上 GitHub：{reason}") from e
        if len(data) > MAX_DOWNLOAD:
            raise UpdateError("下载的文件过大，已放弃")
        return data

    def latest(self, repo: str | None = None) -> Release:
        repo = repo or self.repo
        try:
            raw = self._get(f"{self.api}/repos/{repo}/releases/latest",
                            "application/vnd.github+json")
        except NotFound:
            raise UpdateError(f"GitHub 上的 {repo} 还没有发布任何版本") from None
        try:
            data = json.loads(raw)
            tag = str(data["tag_name"])
            assets = {a["name"]: a["browser_download_url"] for a in data.get("assets", [])}
        except (ValueError, KeyError, TypeError) as e:
            raise UpdateError("GitHub 返回的版本信息无法解析") from e
        target = platform_target()
        asset = None
        if target:
            suffix = f"-{target[0]}{target[1]}"
            asset = next((url for name, url in assets.items()
                          if name.startswith("pku3b-") and name.endswith(suffix)), None)
        return Release(version=tag.lstrip("v"), page=str(data.get("html_url") or ""),
                       published_at=str(data.get("published_at") or ""), asset_url=asset)

    # -- install --------------------------------------------------------------
    def install(self, release: Release) -> Probe:
        """Download, verify and switch to ``release``. Raises UpdateError."""
        if not self.managed:
            raise UpdateError("pku3b 由环境变量 PKU3B_BIN 指定，pku-ddl 不会替换它")
        if not release.asset_url:
            raise UpdateError(
                f"pku3b {release.version} 没有适合本机（{platform.system()} "
                f"{platform.machine()}）的预编译版本，请自行编译后用 PKU3B_BIN 指定")
        payload = _extract(self._get(release.asset_url, "application/octet-stream"),
                           self.managed_path.name)
        folder = self.managed_path.parent
        folder.mkdir(parents=True, exist_ok=True)
        staged = folder / (self.managed_path.name + ".new")
        staged.write_bytes(payload)
        staged.chmod(0o755)
        result = probe(str(staged))
        if not result.ok:
            staged.unlink(missing_ok=True)
            reason = result.error or "不支持 " + "、".join(result.missing)
            raise UpdateError(f"pku3b {release.version} 未通过检查（{reason}），已保留当前版本")
        if self.managed_path.exists():
            # Renaming (not overwriting) also works while the old one is running on Windows.
            os.replace(self.managed_path, folder / (self.managed_path.name + ".old"))
        os.replace(staged, self.managed_path)
        return result


def _extract(archive: bytes, name: str) -> bytes:
    """The file called ``name`` from a release archive, wherever it sits.
    Only its bytes are read; nothing else in the archive is written to disk."""
    try:
        if archive[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(archive)) as z:
                for info in z.infolist():
                    if not info.is_dir() and info.filename.rsplit("/", 1)[-1] == name:
                        return z.read(info)
        else:
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as t:
                for member in t.getmembers():
                    if member.isfile() and member.name.rsplit("/", 1)[-1] == name:
                        f = t.extractfile(member)
                        if f:
                            return f.read()
    except (tarfile.TarError, zipfile.BadZipFile, OSError, EOFError) as e:
        raise UpdateError("下载的文件不是有效的压缩包") from e
    raise UpdateError(f"压缩包里没有找到 {name}")
