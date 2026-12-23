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


def _dualstack_socket(port: int) -> socket.socket | None:
    """IPv6 双栈监听（仅当用户显式开启 IPv6 时使用）。

    bind("::") 能否接收 IPv4 取决于内核参数 net.ipv6.bindv6only；显式关闭
    v6only 可让 IPv4 + IPv6 同时进入。默认不启用：公网 IPv6 会让服务直接暴露，
    因此只有 PAGEFIX_IPV6_ENABLED=1（向导中用户主动勾选）时才调用本函数。
    """
    if not socket.has_ipv6:
        return None
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except (AttributeError, OSError):
            pass
        sock.bind(("::", port))
        sock.listen(2048)
        return sock
    except OSError:
        sock.close()
        return None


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

    # 默认 IPv4-only（0.0.0.0）：只监听局域网 IPv4，不监听公网 IPv6。
    # 仅当用户通过向导显式开启 IPv6 时才建立双栈 socket，并在日志中提示风险。
    if config.IPV6_ENABLED and host in ("::", "[::]"):
        dual = _dualstack_socket(port)
        if dual is not None:
            print(f"  [安全提示] 监听地址 : [::]:{port}（IPv4 + IPv6 双栈，IPv6 可能暴露到公网）")
            srv = uvicorn.Server(uvicorn.Config("app.main:app", log_level="info", access_log=False))
            srv.run(sockets=[dual])
            return

    uvicorn.run("app.main:app", host=host, port=port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
