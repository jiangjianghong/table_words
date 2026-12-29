"""服务启动入口：读取 config.yaml 并启动 Uvicorn。"""

from __future__ import annotations

import logging

import uvicorn

from src.config import load_config
from src.main import create_app


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = load_config()
    app = create_app(cfg)
    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port)


if __name__ == "__main__":
    main()
