"""pku3b stand-ins for the tests: small scripts that run fake_pku3b.py."""

import os
import sys
from pathlib import Path

FAKE = Path(__file__).with_name("fake_pku3b.py")
WINDOWS = os.name == "nt"


def script(**env: str) -> str:
    """A script that runs fake_pku3b.py with ``env`` set: a batch file on
    Windows, a shell script elsewhere."""
    if WINDOWS:
        sets = "".join(f'set "{k}={v}"\r\n' for k, v in env.items())
        return f'@echo off\r\n{sets}"{sys.executable}" "{FAKE}" %*\r\n'
    sets = "".join(f"export {k}='{v}'\n" for k, v in env.items())
    return f'#!/bin/sh\n{sets}exec "{sys.executable}" "{FAKE}" "$@"\n'


def place(path: Path, text: str) -> Path:
    """Write the executable ``text`` at ``path`` (``path.cmd`` on Windows,
    which runs batch files only by extension). Returns where it went."""
    if WINDOWS:
        path = path.with_name(path.name + ".cmd")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, newline="")
    path.chmod(0o755)
    return path
