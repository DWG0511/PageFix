"""OCR 封装：优先本地 RapidOCR（PP-OCRv4/v5/v6 ONNX），无网络依赖。

未安装或运行时不可用时优雅降级：API 返回可读错误，不影响扫描主链路。

注意：onnxruntime 在某些 Windows/Python 组合下会在导入阶段直接崩溃（段错误），
无法用 try/except 捕获。因此初始化前先用子进程做探针，避免拖垮整个服务。
"""
from __future__ import annotations

import subprocess
import sys
import threading

import numpy as np

_PROBE_CODE = (
    "import onnxruntime as o, sys; "
    "sys.stdout.write(o.__version__)"
)


def probe_onnxruntime(timeout: int = 40) -> tuple[bool, str]:
    """验证 onnxruntime 能否加载，返回 (可用, 版本或错误)。

    源码运行时用子进程探测：某些 Windows 环境下 onnxruntime 导入即段错误，
    无法被 try/except 捕获，必须隔离进程。
    打包（PyInstaller）后 sys.executable 指向 GUI 程序本身，无法执行 -c 参数，
    此时直接导入 —— 二进制已随包分发，失败通常表现为 ImportError。
    """
    if getattr(sys, "frozen", False):
        try:
            import onnxruntime as ort  # noqa: PLC0415

            return True, str(ort.__version__)
        except Exception as e:  # noqa: BLE001
            return False, f"onnxruntime 不可用（{e}）"

    try:
        r = subprocess.run(
            [sys.executable, "-c", _PROBE_CODE],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, "onnxruntime 初始化超时"
    except Exception as e:  # noqa: BLE001
        return False, f"onnxruntime 探针失败：{e}"

    if r.returncode == 0 and r.stdout.strip():
        return True, r.stdout.decode("utf-8", "ignore").strip()

    err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
    detail = err[-1] if err else f"进程退出码 {r.returncode}"
    return False, f"onnxruntime 不可用（{detail}）"


class OcrUnavailable(RuntimeError):
    pass


class OcrEngine:
    _instance: "OcrEngine | None" = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._engine = None
        self._backend = None
        self._error: str | None = None
        self._init()

    def _init(self) -> None:
        ok, info = probe_onnxruntime()
        if not ok:
            self._error = info
            return
        self._ort_version = info

        try:  # rapidocr >= 2.0
            from rapidocr import RapidOCR  # type: ignore

            self._engine = RapidOCR()
            self._backend = f"rapidocr(onnx {info})"
            return
        except Exception as e1:
            err1 = str(e1)
        try:  # rapidocr_onnxruntime 1.x
            from rapidocr_onnxruntime import RapidOCR  # type: ignore

            self._engine = RapidOCR()
            self._backend = f"rapidocr1(onnx {info})"
            return
        except Exception as e2:
            self._error = f"{err1} | {e2}"

    @classmethod
    def instance(cls) -> "OcrEngine":
        with cls._lock:
            if cls._instance is None:
                cls._instance = OcrEngine()
            return cls._instance

    @property
    def ready(self) -> bool:
        return self._engine is not None

    def run(self, img: np.ndarray) -> list[dict]:
        """返回 [{text, box:[[x,y]x4], score}]，坐标为像素。"""
        if not self.ready:
            raise OcrUnavailable(
                "OCR 引擎未安装或模型缺失，请先安装 rapidocr 与 onnxruntime 并下载中文模型。"
            )
        items: list[dict] = []
        res = self._engine(img)  # type: ignore[misc]

        if hasattr(res, "txts"):  # rapidocr 2.x
            boxes = res.boxes if res.boxes is not None else []
            txts = res.txts or []
            scores = res.scores if res.scores is not None else []
            for b, t, s in zip(boxes, txts, scores):
                if not t:
                    continue
                items.append(
                    {
                        "text": t,
                        "box": [[float(p[0]), float(p[1])] for p in b],
                        "score": float(s) if s is not None else 1.0,
                    }
                )
        else:  # rapidocr 1.x: (result, elapse)
            result = res[0] if isinstance(res, tuple) else res
            for row in result or []:
                b, t, s = row[0], row[1], row[2]
                items.append(
                    {
                        "text": t,
                        "box": [[float(p[0]), float(p[1])] for p in b],
                        "score": float(s),
                    }
                )
        items.sort(key=lambda it: (min(p[1] for p in it["box"]), min(p[0] for p in it["box"])))
        return items

    @property
    def backend(self) -> str:
        return self._backend or "none"

    @property
    def error(self) -> str | None:
        return self._error
