import argparse
import dataclasses
import logging
import socket
import threading
import time
import webbrowser
from pathlib import Path

from . import __version__
from .config import Config


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pku-ddl",
        description="北大教学网作业截止时间提醒：启动网页和后台检查。"
                    "其余选项通过环境变量设置，见 README。",
    )
    parser.add_argument("--host", help="监听地址（默认 127.0.0.1，或环境变量 PKU_DDL_HOST）")
    parser.add_argument("--port", type=int, help="监听端口（默认 8080，或环境变量 PKU_DDL_PORT）")
    parser.add_argument("--data-dir", type=Path,
                        help="数据目录（默认 ~/.local/share/pku-ddl，或环境变量 PKU_DDL_DATA_DIR）")
    parser.add_argument("--open", action="store_true", help="启动后在浏览器中打开页面")
    parser.add_argument("--version", action="version", version=f"pku-ddl {__version__}")
    return parser.parse_args(argv)


def config_from(args: argparse.Namespace) -> Config:
    """Environment variables, overridden by command-line options."""
    overrides = {"host": args.host, "port": args.port, "data_dir": args.data_dir}
    return dataclasses.replace(
        Config.from_env(), **{k: v for k, v in overrides.items() if v is not None})


def local_address(host: str) -> str:
    """Where this machine reaches a server listening on ``host``."""
    return "127.0.0.1" if host in ("", "0.0.0.0", "::") else host


def page_url(host: str, port: int) -> str:
    host = local_address(host)
    return f"http://{f'[{host}]' if ':' in host else host}:{port}/"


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


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    cfg = config_from(args)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    log = logging.getLogger("pku_ddl")
    if cfg.host not in ("127.0.0.1", "localhost", "::1") and not cfg.password:
        log.warning(
            "listening on %s without PKU_DDL_PASSWORD: anyone who can reach this "
            "port can see your deadlines and change settings",
            cfg.host,
        )
    log.info("data directory: %s", cfg.data_dir)
    log.info("open %s in a browser", page_url(cfg.host, cfg.port))
    if args.open:
        open_when_ready(cfg.host, cfg.port)

    import uvicorn  # only needed to serve, not for --help

    from .web import create_app

    # Never log client addresses.
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, access_log=False,
                proxy_headers=False)


if __name__ == "__main__":
    main()
