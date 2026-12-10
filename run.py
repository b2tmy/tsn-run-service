"""服务入口：python run.py [--host 127.0.0.1] [--port 8099]"""
from __future__ import annotations

import argparse
import sys

import uvicorn

from app import config


def main() -> None:
    parser = argparse.ArgumentParser(description="体适能校园跑服务")
    parser.add_argument("--host", default=config.HOST)
    parser.add_argument("--port", type=int, default=config.PORT)
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()

    print(f"数据目录: {config.DATA_DIR}")
    print(f"管理台:   http://{args.host}:{args.port}/")
    uvicorn.run("app.main:app", host=args.host, port=args.port, reload=args.reload, log_level="info")


if __name__ == "__main__":
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
    main()
