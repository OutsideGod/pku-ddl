import logging
import plistlib
import sys
from pathlib import Path

import pytest
from fakes import WINDOWS

from pku_ddl import autostart
from pku_ddl.__main__ import config_from, parse_args, setup_logging
from pku_ddl.config import Config


def cfg_for(tmp_path, port=18997):
    return Config(data_dir=tmp_path / "data", host="127.0.0.1", port=port, password="",
                  username="admin", pku3b_bin="", timezone="Asia/Shanghai", pku3b_timeout=30)


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """Record system commands instead of running them; the port is free."""
    ran = []

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def run(args, check=True):
        ran.append(args)
        return Done()

    monkeypatch.setattr(autostart, "_run", run)
    monkeypatch.setattr(autostart, "port_in_use", lambda cfg: False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    return ran


def test_command_runs_this_install_in_the_background(tmp_path):
    cmd = autostart.command(cfg_for(tmp_path))
    assert Path(cmd[0]).parent == Path(sys.executable).parent
    assert cmd[1:] == ["-m", "pku_ddl", "--background", "--host", "127.0.0.1", "--port",
                       "18997", "--data-dir", str((tmp_path / "data").resolve())]


def test_cli():
    args = parse_args(["--port", "9000", "autostart", "--data-dir", "/x"])
    assert args.command == "autostart" and not args.off
    assert config_from(args).port == 9000 and config_from(args).data_dir == Path("/x")
    assert parse_args(["autostart", "--off"]).off
    assert parse_args([]).command is None


def test_systemd_quote():
    assert autostart.systemd_quote("/usr/bin/python3") == "/usr/bin/python3"
    assert autostart.systemd_quote("/home/a b/x") == '"/home/a b/x"'
    assert autostart.systemd_quote("100%") == "100%%"


@pytest.mark.skipif(WINDOWS, reason="launchd and systemd are not on Windows")
def test_macos(monkeypatch, tmp_path, calls):
    monkeypatch.setattr(sys, "platform", "darwin")
    cfg = cfg_for(tmp_path)
    msg = autostart.enable(cfg)
    plist = tmp_path / "home" / "Library" / "LaunchAgents" / "pku-ddl.plist"
    spec = plistlib.loads(plist.read_bytes())
    assert spec["ProgramArguments"] == autostart.command(cfg) and spec["RunAtLoad"]
    assert [c[:2] for c in calls] == [["launchctl", "bootout"], ["launchctl", "bootstrap"]]
    assert "已设置开机自启" in msg and "http://127.0.0.1:18997/" in msg

    calls.clear()
    assert "已取消" in autostart.disable(cfg)
    assert [c[:2] for c in calls] == [["launchctl", "bootout"]] and not plist.exists()


@pytest.mark.skipif(WINDOWS, reason="launchd and systemd are not on Windows")
def test_linux(monkeypatch, tmp_path, calls):
    monkeypatch.setattr(sys, "platform", "linux")
    cfg = cfg_for(tmp_path)
    autostart.enable(cfg)
    unit = tmp_path / "home" / ".config" / "systemd" / "user" / "pku-ddl.service"
    text = unit.read_text()
    assert "--background" in text and "WantedBy=default.target" in text
    assert [c[2:] for c in calls] == [["stop", "pku-ddl"], ["daemon-reload"],
                                      ["enable", "pku-ddl"], ["restart", "pku-ddl"]]

    calls.clear()
    autostart.disable(cfg)
    assert [c[2:] for c in calls] == [["stop", "pku-ddl"], ["disable", "pku-ddl"],
                                      ["daemon-reload"]]
    assert not unit.exists()


@pytest.mark.skipif(WINDOWS, reason="launchd and systemd are not on Windows")
def test_port_taken_sets_up_without_starting(monkeypatch, tmp_path, calls):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(autostart, "port_in_use", lambda cfg: True)
    monkeypatch.setattr(autostart.time, "sleep", lambda s: None)
    monkeypatch.setattr(autostart.time, "monotonic", iter(range(0, 1000, 10)).__next__)
    msg = autostart.enable(cfg_for(tmp_path))
    assert ["restart", "pku-ddl"] not in [c[2:] for c in calls]
    assert "端口 18997 正被占用" in msg


@pytest.mark.skipif(not WINDOWS, reason="the registry is only on Windows")
def test_windows_registry(monkeypatch, tmp_path):
    import winreg

    monkeypatch.setattr(autostart, "NAME", "pku-ddl-test")
    started = []
    monkeypatch.setattr(autostart, "_windows_start", started.append)
    cfg = cfg_for(tmp_path)
    try:
        autostart.enable(cfg)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.WINDOWS_RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, "pku-ddl-test")
        assert "pythonw.exe" in value and "--background" in value
        assert started == [autostart.command(cfg)]
    finally:
        autostart.disable(cfg)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.WINDOWS_RUN_KEY) as key, \
            pytest.raises(FileNotFoundError):
        winreg.QueryValueEx(key, "pku-ddl-test")


def test_background_logs_to_a_file(tmp_path):
    cfg = cfg_for(tmp_path)
    root = logging.getLogger()
    saved = root.handlers[:]
    try:
        setup_logging(cfg, background=True)
        logging.getLogger("pku_ddl").info("hello from the background")
        for h in root.handlers:
            h.flush()
        assert "hello from the background" in autostart.log_path(cfg.data_dir).read_text("utf-8")
    finally:
        for h in root.handlers:
            h.close()
        root.handlers[:] = saved
