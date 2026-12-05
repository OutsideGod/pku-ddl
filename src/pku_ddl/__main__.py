import argparse
import dataclasses
import logging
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
    parser.add_argument("--version", action="version", version=f"pku-ddl {__version__}")
    return parser.parse_args(argv)


def config_from(args: argparse.Namespace) -> Config:
    """Environment variables, overridden by command-line options."""
    overrides = {"host": args.host, "port": args.port, "data_dir": args.data_dir}
    return dataclasses.replace(
        Config.from_env(), **{k: v for k, v in overrides.items() if v is not None})


def main(argv: list[str] | None = None) -> None:
    cfg = config_from(parse_args(argv))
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

    import uvicorn  # only needed to serve, not for --help

    from .web import create_app

    # Never log client addresses.
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, access_log=False,
                proxy_headers=False)


if __name__ == "__main__":
    main()
