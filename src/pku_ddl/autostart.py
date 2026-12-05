"""Run pku-ddl in the background whenever the user logs in.

macOS: a LaunchAgent. Linux: a systemd user service. Windows: an entry under
HKCU\\...\\CurrentVersion\\Run, started with pythonw so that no window shows.
The background copy logs to ``pku-ddl.log`` in the data directory.
"""

from __future__ import annotations

import contextlib
import os
import plistlib
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import Config, local_address, page_url

NAME = "pku-ddl"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WINDOWS_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


class AutostartError(Exception):
    pass


def log_path(data_dir: Path) -> Path:
    return data_dir / "pku-ddl.log"


def pid_path(data_dir: Path) -> Path:
    return data_dir / "pku-ddl.pid"


def command(cfg: Config) -> list[str]:
    """How the background copy is started: this Python, this install."""
    python = Path(sys.executable)
    if os.name == "nt" and python.with_name("pythonw.exe").exists():
        python = python.with_name("pythonw.exe")
    return [str(python), "-m", "pku_ddl", "--background",
            "--host", cfg.host, "--port", str(cfg.port),
            "--data-dir", str(Path(cfg.data_dir).resolve())]


def port_in_use(cfg: Config) -> bool:
    try:
        socket.create_connection((local_address(cfg.host), cfg.port), timeout=1).close()
    except OSError:
        return False
    return True


def _run(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, creationflags=NO_WINDOW)
    except FileNotFoundError as e:
        raise AutostartError(f"找不到 {args[0]}") from e
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[-300:]
        raise AutostartError(f"运行 {' '.join(args[:3])} 失败：{detail}")
    return proc


# -- macOS: LaunchAgent -------------------------------------------------------
def _plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{NAME}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _mac_install(cmd: list[str]) -> str:
    path = _plist()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump({
            "Label": NAME,
            "ProgramArguments": cmd,
            "RunAtLoad": True,
            "KeepAlive": {"Crashed": True},
            "ProcessType": "Background",
        }, f)
    return str(path)


def _mac_start() -> None:
    _run(["launchctl", "bootstrap", _domain(), str(_plist())])


def _mac_stop(cfg: Config) -> None:
    _run(["launchctl", "bootout", f"{_domain()}/{NAME}"], check=False)


def _mac_uninstall() -> None:
    _plist().unlink(missing_ok=True)


# -- Linux: systemd user service ----------------------------------------------
def _unit() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "systemd" / "user" / f"{NAME}.service"


def systemd_quote(arg: str) -> str:
    arg = arg.replace("%", "%%").replace("$", "$$")
    if arg and not any(c in arg for c in ' \t"\'\\;'):
        return arg
    return '"' + arg.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _systemctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return _run(["systemctl", "--user", *args], check=check)


def _linux_install(cmd: list[str]) -> str:
    path = _unit()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "[Unit]\n"
        "Description=pku-ddl: PKU course deadline reminders\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        f"ExecStart={' '.join(systemd_quote(a) for a in cmd)}\n"
        "Restart=on-abnormal\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    _systemctl("daemon-reload")
    _systemctl("enable", NAME)
    return str(path)


def _linux_start() -> None:
    _systemctl("restart", NAME)


def _linux_stop(cfg: Config) -> None:
    _systemctl("stop", NAME, check=False)


def _linux_uninstall() -> None:
    _systemctl("disable", NAME, check=False)
    _unit().unlink(missing_ok=True)
    _systemctl("daemon-reload", check=False)


# -- Windows: Run registry entry ----------------------------------------------
def _windows_install(cmd: list[str]) -> str:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY) as key:
        winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
    return f"HKEY_CURRENT_USER\\{WINDOWS_RUN_KEY}\\{NAME}"


def _windows_start(cmd: list[str]) -> None:
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW
    subprocess.Popen(cmd, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _windows_stop(cfg: Config) -> None:
    """Stop the background copy, found by the process ID it wrote down."""
    path = pid_path(Path(cfg.data_dir))
    try:
        pid = int(path.read_text())
    except (OSError, ValueError):
        return
    # Only if that process ID still belongs to a Python, not a reused number.
    found = _run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], check=False)
    if "python" in found.stdout.lower():
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    path.unlink(missing_ok=True)


def _windows_uninstall() -> None:
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0,
                        winreg.KEY_SET_VALUE) as key, contextlib.suppress(FileNotFoundError):
        winreg.DeleteValue(key, NAME)


# -- entry points ---------------------------------------------------------------
def _system() -> str:
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32":
        return "windows"
    if sys.platform.startswith("linux"):
        return "linux"
    raise AutostartError(f"暂不支持在 {sys.platform} 上设置开机自启")


def _stop(system: str, cfg: Config) -> None:
    {"mac": _mac_stop, "linux": _linux_stop, "windows": _windows_stop}[system](cfg)
    # give it a moment to let go of the port
    until = time.monotonic() + 5
    while port_in_use(cfg) and time.monotonic() < until:
        time.sleep(0.2)


def enable(cfg: Config) -> str:
    """Set up starting at login, and start now unless the port is taken.
    Returns a message for the user. Raises AutostartError."""
    system = _system()
    cmd = command(cfg)
    _stop(system, cfg)  # an earlier background copy, possibly with other options
    where = {"mac": _mac_install, "linux": _linux_install, "windows": _windows_install}[system](cmd)
    busy = port_in_use(cfg)
    if not busy:
        if system == "mac":
            _mac_start()
        elif system == "linux":
            _linux_start()
        else:
            _windows_start(cmd)
    lines = [
        "已设置开机自启：登录后 pku-ddl 会在后台运行。",
        f"页面：{page_url(cfg.host, cfg.port)}",
        f"日志：{log_path(Path(cfg.data_dir).resolve())}",
        f"配置：{where}",
    ]
    if busy:
        lines.append(f"端口 {cfg.port} 正被占用（可能是在终端里运行着的 pku-ddl），所以现在没有启动。"
                     "关掉它之后再运行一次这条命令，或者等下次登录时自动启动。")
    if system == "linux":
        lines.append("要在开机后不登录也运行，可以执行：sudo loginctl enable-linger $USER")
    lines.append("取消：pku-ddl autostart --off")
    return "\n".join(lines)


def disable(cfg: Config) -> str:
    """Stop the background copy and stop starting it at login."""
    system = _system()
    _stop(system, cfg)
    {"mac": _mac_uninstall, "linux": _linux_uninstall, "windows": _windows_uninstall}[system]()
    return "已取消开机自启，后台运行的 pku-ddl 已停止。"
