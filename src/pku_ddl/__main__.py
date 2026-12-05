import argparse
import atexit
import dataclasses
import logging
import os
import socket
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .config import Config, local_address, page_url

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def add_server_options(parser: argparse.ArgumentParser, default=None) -> None:
    parser.add_argument("--host", default=default,
                        help="监听地址（默认 127.0.0.1，或环境变量 PKU_DDL_HOST）")
    parser.add_argument("--port", type=int, default=default,
                        help="监听端口（默认 8080，或环境变量 PKU_DDL_PORT）")
    parser.add_argument("--data-dir", type=Path, default=default,
                        help="数据目录（默认 ~/.local/share/pku-ddl，或环境变量 PKU_DDL_DATA_DIR）")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pku-ddl",
        description="北大教学网作业截止时间提醒：启动网页和后台检查。"
                    "其余选项通过环境变量设置，见 README。",
    )
    add_server_options(parser)
    parser.add_argument("--open", action="store_true", help="启动后在浏览器中打开页面")
    parser.add_argument("--background", action="store_true",
                        help="在后台运行：日志写入数据目录里的 pku-ddl.log（开机自启时使用）")
    parser.add_argument("--version", action="version", version=f"pku-ddl {__version__}")
    commands = parser.add_subparsers(dest="command", title="命令", metavar="")
    autostart = commands.add_parser(
        "autostart", help="登录电脑后自动在后台运行（--off 取消）",
        description="设置登录电脑后自动在后台运行 pku-ddl，并立即启动。"
                    "支持 Windows、macOS 和使用 systemd 的 Linux。")
    # SUPPRESS: options given before the command are not reset here
    add_server_options(autostart, default=argparse.SUPPRESS)
    autostart.add_argument("--off", action="store_true", help="取消开机自启，并停止后台运行的 pku-ddl")
    return parser.parse_args(argv)


def config_from(args: argparse.Namespace) -> Config:
    """Environment variables, overridden by command-line options."""
    overrides = {k: getattr(args, k, None) for k in ("host", "port", "data_dir")}
    return dataclasses.replace(
        Config.from_env(), **{k: v for k, v in overrides.items() if v is not None})


def setup_logging(cfg: Config, background: bool) -> None:
    """Log to the terminal, or in the background to a file in the data
    directory (there is no terminal, and on Windows no stderr at all)."""
    if not background:
        logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
        return
    from .autostart import log_path

    cfg.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    handler = RotatingFileHandler(log_path(cfg.data_dir), maxBytes=1_000_000, backupCount=2,
                                  encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, handlers=[handler], force=True)


def write_pid(cfg: Config) -> None:
    """Note this process's ID, so `pku-ddl autostart --off` can stop it on
    Windows."""
    from .autostart import pid_path

    path = pid_path(cfg.data_dir)
    path.write_text(str(os.getpid()))
    atexit.register(path.unlink, missing_ok=True)


def open_when_ready(host: str, port: int) -> None:
    """Open the page in a browser as soon as the server accepts connections."""
    def run() -> None:
        until = time.monotonic() + 30
        while time.monotonic() < until:
            try:
                socket.create_connection((local_address(host), port), timeout=1).close()
                break
            except OSError:
                time.sleep(0.2)
        webbrowser.open(page_url(host, port))

    threading.Thread(target=run, daemon=True).start()


def run_autostart(cfg: Config, off: bool) -> None:
    from . import autostart

    try:
        print(autostart.disable(cfg) if off else autostart.enable(cfg))
    except autostart.AutostartError as e:
        sys.exit(f"失败：{e}")


def main(argv: list[str] | None = None) -> None:
    # Messages are Chinese; where the output cannot show it (a pipe on a
    # non-Chinese Windows), degrade instead of crashing.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    args = parse_args(argv)
    cfg = config_from(args)
    if args.command == "autostart":
        run_autostart(cfg, args.off)
        return

    setup_logging(cfg, args.background)
    log = logging.getLogger("pku_ddl")
    if cfg.host not in ("127.0.0.1", "localhost", "::1") and not cfg.password:
        log.warning(
            "listening on %s without PKU_DDL_PASSWORD: anyone who can reach this "
            "port can see your deadlines and change settings",
            cfg.host,
        )
    log.info("data directory: %s", cfg.data_dir)
    log.info("open %s in a browser", page_url(cfg.host, cfg.port))
    if args.background:
        write_pid(cfg)
    if args.open:
        open_when_ready(cfg.host, cfg.port)

    import uvicorn  # only needed to serve, not for --help

    from .web import create_app

    # In the background uvicorn keeps its hands off logging, so its messages
    # (such as a port already in use) reach the log file too.
    extra = {"log_config": None} if args.background else {}
    # Never log client addresses.
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, access_log=False,
                proxy_headers=False, **extra)


if __name__ == "__main__":
    main()
