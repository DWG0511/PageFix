"""全局配置。所有路径均可用环境变量覆盖，便于 Docker / Windows 两种部署。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

# 是否运行在 PyInstaller 打包环境中
FROZEN = getattr(sys, "frozen", False)

BASE_DIR = Path(__file__).resolve().parent.parent


def _default_data_dir() -> Path:
    """数据目录优先级：环境变量 > 打包后 exe 同级 > 源码目录。"""
    if FROZEN:
        return Path(sys.executable).resolve().parent / "data"
    return BASE_DIR / "data"


# 数据目录：Docker 中挂载到 /data；Windows 便携版在 exe 同级 data
def env(name: str, default: str = "") -> str:
    """读取配置项。

    优先 PAGEFIX_<name>；回退 CLEARSCAN_<name>，兼容品牌更名前部署的实例
    （旧版把数据目录等写在 CLEARSCAN_* 里，升级后不应丢失配置）。
    """
    for prefix in ("PAGEFIX_", "CLEARSCAN_"):
        v = os.environ.get(prefix + name)
        if v not in (None, ""):
            return v
    return default


DATA_DIR = Path(env("DATA", _default_data_dir())).resolve()
DOCS_DIR = DATA_DIR / "docs"
DB_PATH = DATA_DIR / "db.sqlite3"
TMP_DIR = DATA_DIR / "tmp"

# 前端静态资源目录（打包后位于解包目录内）
WEB_DIR = Path(__file__).resolve().parent / "web"

# 字体：用于可搜索 PDF 的文本层与图像水印
FONT_CANDIDATES = [
    env("FONT", ""),
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/PingFang.ttc",
]

MAX_UPLOAD_MB = int(env("MAX_UPLOAD_MB", "40"))
PREVIEW_MAX_SIDE = int(env("PREVIEW_SIDE", "1500"))
FULL_MAX_SIDE = int(env("FULL_SIDE", "4000"))

HOST = env("HOST", "0.0.0.0")
PORT = int(env("PORT", "8765"))

FILTERS = [
    ("original", "原图"),
    ("enhance", "增强"),
    ("bw", "黑白"),
    ("gray", "灰度"),
    ("shadow", "去阴影"),
    ("contract", "合同"),
    ("sharpen", "清晰"),
]


def find_font() -> str | None:
    for p in FONT_CANDIDATES:
        if p and Path(p).exists():
            return p
    return None


def ensure_dirs() -> None:
    for d in (DATA_DIR, DOCS_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
