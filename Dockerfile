# 正页 PageFix —— 容器镜像
# 适配飞牛 fnOS / 群晖 / 任意 x86_64 或 arm64 Docker 环境
FROM python:3.11-slim

ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PAGEFIX_DATA=/data \
    TZ=Asia/Shanghai

# libgomp1: onnxruntime 运行时依赖；中文字体: 可搜索 PDF 文本层
RUN apt-get update && apt-get install -y --no-install-recommends \
        libgomp1 \
        fonts-wqy-zenhei \
        fonts-wqy-microhei \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install -i ${PIP_INDEX_URL} -r requirements.txt

COPY app ./app
COPY run.py .

RUN mkdir -p /data

EXPOSE 8765
VOLUME ["/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request,sys; p=os.environ.get('PAGEFIX_PORT','8765'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{p}/api/health', timeout=4).status==200 else 1)"

CMD ["python", "run.py"]
