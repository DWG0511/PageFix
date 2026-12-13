"""启动入口：python run.py

Windows 与 Linux / Docker 通用。
"""
from __future__ import annotations

import socket
import sys
import threading
import time
import webbrowser

import uvicorn

from app import config


def _local_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main() -> None:
    port = config.PORT
    host = config.HOST
    url = f"http://127.0.0.1:{port}"

    print("=" * 56)
    print("  正页 PageFix  ·  文档扫描工作台")
    print("=" * 56)
    print(f"  本机访问 : {url}")
    print(f"  局域网   : http://{_local_ip()}:{port}")
    print(f"  数据目录 : {config.DATA_DIR}")
    print("=" * 56)

    if "--no-browser" not in sys.argv and sys.platform == "win32":
        def _open() -> None:
            time.sleep(1.2)
            webbrowser.open(url)

        threading.Thread(target=_open, daemon=True).start()

    uvicorn.run("app.main:app", host=host, port=port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
