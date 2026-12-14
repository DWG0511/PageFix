"""正页 PageFix · Windows 桌面入口

双击后：单实例检查 → 启动本地服务 → 打开浏览器 → 托盘常驻。
托盘菜单提供「打开界面」「打开数据目录」「退出」。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

APP_TITLE = "正页 PageFix"
DEFAULT_PORT = 8765


# ---------------------------------------------------------------- 基础环境

def _base_dir() -> Path:
    """exe 所在目录；源码运行时为项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


BASE = _base_dir()


def setup_runtime() -> Path:
    """捆绑模式下重定向标准输出到日志，返回日志路径。"""
    log_dir = BASE / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "app.log"

    if getattr(sys, "frozen", False):
        # windowed 模式没有控制台，stdout/stderr 为 None，uvicorn 写日志会抛异常
        f = open(log_path, "a", encoding="utf-8", buffering=1)
        sys.stdout = f
        sys.stderr = f
        try:
            if log_path.stat().st_size > 4 * 1024 * 1024:
                log_path.write_text("", encoding="utf-8")
        except Exception:
            pass

    os.environ.setdefault("PAGEFIX_DATA", str(BASE / "data"))
    return log_path


def fatal(msg: str) -> None:
    """打包后无控制台，用系统弹窗告知失败原因。"""
    print(f"[FATAL] {msg}", file=sys.stderr)
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, msg, APP_TITLE, 0x10)
    except Exception:
        pass


# ---------------------------------------------------------------- 端口与实例

def port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def is_pagefix(port: int) -> bool:
    """探测该端口上是否已经是本应用在运行。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1.5) as r:
            data = json.loads(r.read())
            return bool(data.get("ok")) and "version" in data
    except Exception:
        return False


def _lan_ip() -> str:
    """取本机局域网 IP（用于提示手机访问地址）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


def pick_port() -> int:
    """选端口：优先 PAGEFIX_PORT 指定的起始端口，最多向后试 20 个。

    返回负数表示该端口上已经有本应用在跑（直接唤起界面即可）。
    """
    start = DEFAULT_PORT
    raw = os.environ.get("PAGEFIX_PORT") or os.environ.get("CLEARSCAN_PORT") or ""
    if raw.strip():
        try:
            start = int(raw.strip())
        except ValueError:
            start = DEFAULT_PORT
    ports = list(range(start, start + 20))

    # 先整体扫一遍“是不是已经有一个自己在跑”，再找空端口。
    # 旧版边扫边判断，旧实例若落在 8766，双击会再起一个 8765 实例，
    # 两个进程共享同一个 data 目录。
    for p in ports:
        if is_pagefix(p):
            return -p
    for p in ports:
        if port_available(p):
            return p
    raise RuntimeError(f"{ports[0]}-{ports[-1]} 端口均被占用，请关闭占用程序后重试")


# ---------------------------------------------------------------- 托盘

def make_tray_image():
    from PIL import Image

    base = Path(getattr(sys, "_MEIPASS", BASE))
    for p in (
        base / "assets" / "icon.png",
        base / "assets" / "icon_256.png",
        BASE / "assets" / "icon.png",
    ):
        if p.exists():
            return Image.open(p).convert("RGBA")
    # 兜底：纯色方块
    return Image.new("RGBA", (64, 64), (47, 107, 255, 255))


def run_tray(port: int, server, icon_path: Path | None = None) -> None:
    """托盘主循环（主线程）。返回即代表用户选择退出。"""
    try:
        import pystray
        from pystray import MenuItem as Item
    except Exception:
        # 无托盘依赖时退化为阻塞等待
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return

    url = f"http://127.0.0.1:{port}"

    def open_ui(icon=None, item=None):
        webbrowser.open(url)

    def open_data(icon=None, item=None):
        os.startfile(str(BASE / "data"))  # noqa: S606

    def quit_app(icon, item):
        icon.stop()

    icon = pystray.Icon(
        "pagefix",
        make_tray_image(),
        APP_TITLE,
        menu=pystray.Menu(
            Item("打开界面", open_ui, default=True),
            Item("打开数据目录", open_data),
            pystray.Menu.SEPARATOR,
            Item("退出", quit_app),
        ),
    )
    icon.run()
    server.should_exit = True


# ---------------------------------------------------------------- 主流程

def main() -> int:
    log_path = setup_runtime()

    port = pick_port()
    if port < 0:
        # 已有实例在运行，直接唤起界面
        webbrowser.open(f"http://127.0.0.1:{-port}")
        return 0

    try:
        import uvicorn

        from app import config

        # 默认只听本机；确实要用手机访问时，设 PAGEFIX_HOST=0.0.0.0 再启动
        host = (os.environ.get("PAGEFIX_HOST") or "127.0.0.1").strip() or "127.0.0.1"
        config.PORT = port
        config.HOST = host
        os.environ["PAGEFIX_PORT"] = str(port)
        os.environ["PAGEFIX_HOST"] = host

        cfg = uvicorn.Config(
            "app.main:app",
            host=host,
            port=port,
            log_level="info",
            access_log=False,
        )
        server = uvicorn.Server(cfg)
    except Exception:
        fatal("启动失败：\n\n" + traceback.format_exc()[-1200:])
        return 1

    def _serve() -> None:
        try:
            server.run()
        except Exception:
            fatal("服务异常退出：\n\n" + traceback.format_exc()[-1200:])

    t = threading.Thread(target=_serve, daemon=True)
    t.start()

    # 等待服务就绪再开浏览器
    ready = False
    for _ in range(60):
        if is_pagefix(port):
            ready = True
            break
        time.sleep(0.25)

    if not ready:
        fatal(f"服务未能启动，请查看日志：\n{log_path}")
        return 1

    webbrowser.open(f"http://127.0.0.1:{port}")
    print(f"{APP_TITLE} 已启动：http://127.0.0.1:{port}（监听 {host}:{port}）")
    if host not in ("127.0.0.1", "localhost"):
        print(f"局域网访问：http://{_lan_ip()}:{port}")

    if os.environ.get("PAGEFIX_NO_TRAY") == "1":
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        server.should_exit = True
        return 0

    run_tray(port, server, None)
    time.sleep(0.8)
    return 0


if __name__ == "__main__":
    sys.exit(main())
