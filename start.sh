#!/usr/bin/env sh
# PageFix 启动脚本（Linux / 飞牛 fnOS 非 Docker 场景）
set -e
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/2] 创建运行环境..."
  python3 -m venv .venv
  echo "[2/2] 安装依赖..."
  .venv/bin/pip install --upgrade pip -q
  .venv/bin/pip install -r requirements.txt
fi

echo "启动 PageFix ..."
exec .venv/bin/python run.py --no-browser
