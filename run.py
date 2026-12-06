#!/usr/bin/env python3
"""启动入口：拉起本地设置面板并自动打开浏览器。

用法:
    python run.py            # 默认 http://127.0.0.1:45348
    python run.py --port 9000 --no-browser
"""
from __future__ import annotations

import argparse
import socket
import threading
import time
import webbrowser

import uvicorn


def _wait_port(host: str, port: int, timeout: float = 15.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.4)
            if sock.connect_ex((host, port)) == 0:
                return True
        time.sleep(0.25)
    return False


def main() -> None:
    parser = argparse.ArgumentParser(description="QQ AI 助手")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=45348)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    url = f"http://{args.host}:{args.port}"
    if not args.no_browser:
        def _open() -> None:
            if _wait_port(args.host, args.port):
                webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()

    print(f"\n  QQ AI 助手\n  设置面板: {url}\n  按 Ctrl+C 停止\n")
    uvicorn.run("app.main:app", host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
