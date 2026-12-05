from pathlib import Path

import pytest

from pku_ddl.__main__ import config_from, parse_args


def test_options_override_environment(monkeypatch):
    monkeypatch.setenv("PKU_DDL_PORT", "9000")
    monkeypatch.setenv("PKU_DDL_HOST", "0.0.0.0")
    cfg = config_from(parse_args(["--port", "9100", "--data-dir", "/tmp/x"]))
    assert cfg.port == 9100 and cfg.host == "0.0.0.0" and cfg.data_dir == Path("/tmp/x")


def test_version_and_help_do_not_start_the_server(capsys):
    for flag in ("--version", "--help"):
        with pytest.raises(SystemExit) as e:
            parse_args([flag])
        assert e.value.code == 0
    assert "pku-ddl 0.1.0" in capsys.readouterr().out
